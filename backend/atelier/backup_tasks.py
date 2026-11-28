"""Tâches locales persistantes de sauvegarde et restauration isolée."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import time
from uuid import uuid4

from .archive_retention import _installation, _private_stamp, record_archive
from .backup import (DATABASE, BackupError, _database_lineage, _regular_file, _sync_directory,
                     backups_location, create_backup, file_stamp, restore_backup)
from .documents import PreparationInterrupted
from .jobs import enqueue, transition
from .provider_storage import load_record, record_lock, save_record
from .purge_registry import RegistryError, registry_location, registry_lock, validate_snapshot
from .store import all_rows, dump, load, one

BACKUP_TASKS = {'backup_create', 'backup_restore'}
NAME_PATTERN = r'^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$'
ARCHIVE_PATTERN = r'^[A-Za-z0-9][A-Za-z0-9._-]{0,115}\.age$'
KEY_PATTERN = r'^[A-Za-z0-9._-]{8,128}$'
BACKUP_POLICY = 'backup-policy.json'
LAST_SLOT = 'backup.schedule.slot'
SCHEDULE_ERROR = 'backup.schedule.error'


def _separate(first, second):
    return not (first.is_relative_to(second) or second.is_relative_to(first))


def _private_root(path, *, create):
    if path != path.resolve():
        raise BackupError('Les racines des archives ne doivent pas traverser de lien symbolique.')
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise BackupError('La racine configurée doit être un dossier privé appartenant à votre session (chmod 700).')
    for ancestor in path.parents:
        mode = ancestor.stat().st_mode
        if mode & 0o022 and not mode & stat.S_ISVTX:
            raise BackupError('Un parent des dossiers d’archive est accessible en écriture à d’autres utilisateurs.')
    return hashlib.sha256(os.fsencode(path) + f':{info.st_dev}:{info.st_ino}'.encode()).hexdigest()


def backup_policy(store):
    return {**{'version': 1, 'selected_directory': '', 'cadence_days': None, 'recipient': '', 'starts': None},
            **load_record(store.config, BACKUP_POLICY)}


def _destination_directory(policy):
    return Path(policy['selected_directory']).absolute() if policy['selected_directory'] else backups_location().absolute()


def configured_paths(store, kind, *, create=False, policy=None):
    policy = backup_policy(store) if policy is None else policy
    directory = _destination_directory(policy)
    default_parent = backups_location().absolute().parent
    identities = Path(os.environ.get('ATELIER_BACKUP_IDENTITIES', default_parent / 'atelier-cles-restauration')).expanduser().absolute()
    targets = Path(os.environ.get('ATELIER_RESTORE_ROOT', default_parent / 'atelier-restaurations')).expanduser().absolute()
    configured = {'archive': directory}
    if kind == 'backup_restore':
        configured.update(identity=identities, target=targets)
    protections = [store.root.resolve(), registry_location(store.root).resolve()]
    for path in configured.values():
        if not all(_separate(path.resolve(), protected) for protected in protections):
            raise BackupError('Les archives, clés et restaurations exigent des dossiers distincts des données actives et du registre.')
        protections.append(path.resolve())
    fingerprints = {role: _private_root(path, create=create and role != 'identity'
                     and (role != 'archive' or not policy['selected_directory'])) for role, path in configured.items()}
    if policy.get('directory_stamp') and policy['directory_stamp'] != fingerprints['archive']:
        raise BackupError('Le support de sauvegarde a changé. Identifiez puis enregistrez de nouveau sa destination.')
    return configured, fingerprints


def next_backup_due(conn, policy):
    if not policy['cadence_days'] or policy['starts'] is None:
        return None
    interval = policy['cadence_days'] * 86400
    row = conn.execute('SELECT value FROM settings WHERE key=?', (LAST_SLOT,)).fetchone()
    slot = load(row[0]) if row else {}
    return (slot['due'] + interval if slot.get('version') == policy['version'] else policy['starts'] + interval)


def backup_policy_status(store, conn):
    policy = backup_policy(store)
    path = _destination_directory(policy)
    error = conn.execute('SELECT value FROM settings WHERE key=?', (SCHEDULE_ERROR,)).fetchone()
    same_device = None
    try:
        same_device = path.stat().st_dev == store.root.stat().st_dev if path.is_dir() else None
    except OSError:
        pass
    return {**{key: policy[key] for key in ('version', 'selected_directory', 'cadence_days', 'recipient')},
            'destination': str(path), 'same_device': same_device,
            'next_due_epoch': next_backup_due(conn, policy), 'error': error[0] if error else None}


def save_backup_policy(store, values, expected):
    from .backup import RECIPIENT

    chosen = values['selected_directory'].strip()
    if chosen:
        path = Path(chosen).expanduser()
        if not path.is_absolute():
            raise BackupError('Sélectionnez un dossier de sauvegarde existant par son chemin absolu.')
        if not _separate(path.resolve(), Path(__file__).resolve().parents[2]):
            raise BackupError('Choisissez un dossier en dehors du programme de l’Atelier.')
        chosen = str(path)
    if values['cadence_days'] and (not chosen or not RECIPIENT.fullmatch(values['recipient'])):
        raise BackupError('La cadence demande une destination choisie et une clé publique de sauvegarde.')
    with record_lock(store.config, BACKUP_POLICY):
        existing = backup_policy(store)
        if existing['version'] != expected:
            raise BackupError('La configuration de sauvegarde a changé. Rechargez-la avant d’enregistrer.')
        candidate = {**values, 'selected_directory': chosen, 'version': expected + 1, 'starts': time.time()}
        if chosen:
            _, roots = configured_paths(store, 'backup_create', policy=candidate)
            candidate['directory_stamp'] = roots['archive']
        save_record(store.config, BACKUP_POLICY, candidate)


def schedule_backup(store, conn, now_epoch):
    policy = backup_policy(store)
    due = next_backup_due(conn, policy)
    if due is None or now_epoch < due:
        return
    if conn.execute("""SELECT 1 FROM job WHERE kind='backup_create'
        AND state IN ('queued','running','paused','pausing','cancelling') LIMIT 1""").fetchone():
        return
    try:
        _, stamps = configured_paths(store, 'backup_create', policy=policy)
    except (BackupError, OSError):
        conn.execute("""INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                     (SCHEDULE_ERROR, 'La destination de la sauvegarde planifiée est indisponible.'))
        return
    operation = uuid4().hex
    enqueue(conn, 'backup_create', None, {'operation': operation, 'roots': stamps,
            'installation': _installation(store), 'recipient': policy['recipient'],
            'archive': f'atelier-{operation}.age', 'schedule_version': policy['version']})
    interval = policy['cadence_days'] * 86400
    current_slot = due + int((now_epoch - due) // interval) * interval
    conn.execute("""INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                 (LAST_SLOT, dump({'version': policy['version'], 'due': current_slot})))
    conn.execute('DELETE FROM settings WHERE key=?', (SCHEDULE_ERROR,))


def restore_stamps(paths, entry):
    with (_regular_file(paths['archive'] / entry['archive'], missing='L’archive de sauvegarde est absente.', private=True) as (_, archive),
          _regular_file(paths['identity'] / entry['identity'], missing='La clé privée est absente.', private=True) as (_, key)):
        return [file_stamp(archive), file_stamp(key)]


def _destination(paths, entry, kind):
    names = {'archive': ARCHIVE_PATTERN}
    if kind == 'backup_restore':
        names.update(identity=NAME_PATTERN, target=NAME_PATTERN)
    if any(not isinstance(entry.get(field), str) or not re.fullmatch(pattern, entry[field])
           for field, pattern in names.items()):
        raise BackupError('Nom d’archive, de clé ou de destination invalide dans la tâche.')
    return (paths['archive'] / entry['archive'] if kind == 'backup_create' else paths['target'] / entry['target'])


def _artifact_stamp(path, kind):
    if kind == 'backup_create':
        return _private_stamp(path)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise BackupError('La restauration publiée n’est plus un dossier privé.')
    with _regular_file(path / DATABASE, missing='La base restaurée est absente.', private=True) as (_, database):
        return [file_stamp(info), file_stamp(database)]


def _staging_prefix(entry):
    nonce = entry.get('operation')
    if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
        raise BackupError('Identifiant de préparation de sauvegarde invalide.')
    return f'.atelier-tache-{nonce}-'


def _clear_staging(store, paths, prefix):
    for parent in {store.tmp, *paths.values()} - {paths.get('identity')}:
        for item in parent.glob(prefix + '*'):
            info = item.lstat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                continue
            if stat.S_ISDIR(info.st_mode):
                shutil.rmtree(item)
            elif stat.S_ISREG(info.st_mode):
                item.unlink()


def _result(kind, entry, report):
    result = {'archive': entry['archive'], 'schema_version': report['schema_version'],
              'created_at': report['created_at'], 'files': len(report['blobs'])}
    if kind == 'backup_restore':
        result.update(restoration=entry['target'], isolated=True)
    return result


def _recover_publication(store, job, destination, registry):
    if not os.path.lexists(destination):
        return False
    with registry_lock(registry) as records, store.transaction(write=True) as conn:
        saved = conn.execute('SELECT * FROM backup_publication WHERE job_id=?', (job['id'],)).fetchone()
        if saved is None or _artifact_stamp(destination, job['kind']) != load(saved['stamp']):
            raise BackupError('La destination existe déjà ou a changé. Le résultat existant est conservé.')
        result = load(saved['result'])
        if job['kind'] == 'backup_create':
            record_archive(store, destination, result, 'manuelle', load(saved['lineage']))
        else:
            validate_snapshot(_database_lineage(destination / DATABASE), records)
        _sync_directory(destination.parent)
        transition(conn, job['id'], 'succeeded', result=result)
    return True


def recover_backup_tasks(store):
    with store.transaction() as conn:
        interrupted = all_rows(conn, """SELECT * FROM job WHERE kind IN ('backup_create','backup_restore')
                               AND state IN ('running','pausing','cancelling')""")
    for job in interrupted:
        entry = load(job['payload'])
        if entry.get('installation') != _installation(store):
            continue
        try:
            paths, fingerprints = configured_paths(store, job['kind'])
            if fingerprints != entry['roots']:
                continue
            _clear_staging(store, paths, _staging_prefix(entry))
            _recover_publication(store, job, _destination(paths, entry, job['kind']), registry_location(store.root))
        except (BackupError, RegistryError, OSError):
            # The usual worker recovery requeues this job to surface its specific error.
            continue


def process_backup(store, job, entry):
    identifier, kind = job['id'], job['kind']
    if entry.get('installation') != _installation(store):
        raise BackupError('Cette tâche est historique et appartient à une autre installation.')
    registry = registry_location(store.root)
    policy = backup_policy(store)
    if entry.get('schedule_version', policy['version']) != policy['version']:
        raise BackupError('La cadence a changé depuis la mise en file. Cette sauvegarde planifiée est arrêtée.')
    paths, fingerprints = configured_paths(store, kind, policy=policy)
    if fingerprints != entry['roots']:
        raise BackupError('Les dossiers configurés ont changé depuis la demande. Préparez une nouvelle opération.')
    destination = _destination(paths, entry, kind)
    prefix = _staging_prefix(entry)
    _clear_staging(store, paths, prefix)
    try:
        if _recover_publication(store, job, destination, registry):
            return
    except RegistryError as error:
        raise BackupError(str(error)) from None
    last_check = 0.0

    def ensure_running(conn):
        if one(conn, 'SELECT state FROM job WHERE id=?', (identifier,))['state'] != 'running':
            raise PreparationInterrupted()

    def check_pending():
        nonlocal last_check
        stamp = time.monotonic()
        if stamp - last_check >= .25:
            with store.transaction() as conn:
                ensure_running(conn)
            last_check = stamp

    @contextmanager
    def publication_guard(staged, report, lineage):
        result = _result(kind, entry, report)
        stamp = _artifact_stamp(staged, kind)
        with store.transaction(write=True) as conn:
            ensure_running(conn)
            conn.execute('''INSERT INTO backup_publication(job_id,stamp,lineage,result) VALUES (?,?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET stamp=excluded.stamp,lineage=excluded.lineage,result=excluded.result''',
                         (identifier, dump(stamp), dump(lineage), dump(result)))
        with store.transaction(write=True) as conn:
            ensure_running(conn)
            yield
            transition(conn, identifier, 'succeeded', result=result)

    options = {'check_pending': check_pending, 'publication_guard': publication_guard, 'staging_prefix': prefix}
    if kind == 'backup_create':
        create_backup(store, entry['recipient'], destination, **options)
    else:
        restore_backup(paths['archive'] / entry['archive'], paths['identity'] / entry['identity'], destination,
                       registry=registry, expected_stamps=entry['inputs'], **options)
