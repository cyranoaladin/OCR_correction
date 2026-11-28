"""Prépare les exports privés de courte durée pour le téléchargement local."""

from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile

from fastapi import HTTPException

from .copies import current, final_snapshot, get_assessment, get_copy
from .documents import DocumentError, PreparationInterrupted
from .exports import snapshot_csv, snapshot_pdf, write_snapshot_pdf
from .jobs import enqueue, job_public, transition
from .purge_registry import RegistryError, _root_signature, read_state, registry_location, registry_lock, validate_snapshot
from .store import all_rows, dump, load, one, require_version

KIND = 'assessment_zip'
KIND_COPY = 'copy_pdf'
EXTENSIONS = {KIND: 'zip', KIND_COPY: 'pdf'}
LIFETIME = timedelta(minutes=30)
CACHE_NAME = re.compile(r'(?:(\d+)\.(zip|pdf)|\.(\d+)-[a-z0-9_]{8}\.part)')
GONE = 'Cet export a été retiré. Demandez une nouvelle préparation.'


def snapshot_rows(conn, identifier):
    return all_rows(conn, """SELECT p.id,p.data FROM snapshot p JOIN submission s ON s.final_id=p.id
        WHERE s.assessment_id=? AND s.attempt=(SELECT max(t.attempt) FROM submission t
            WHERE t.assessment_id=s.assessment_id AND t.student_id=s.student_id AND t.final_id IS NOT NULL)
        ORDER BY s.student_id,s.attempt,s.id""", (identifier,))


def fingerprint(assessment, rows):
    signature = hashlib.sha256(dump([assessment['id'], assessment['version']]).encode())
    for row in rows:
        signature.update(dump([row['id'], row['data']]).encode())
    return signature.hexdigest()


def copy_document(conn, identifier, snapshot, provisional):
    if not provisional or snapshot is not None:
        return final_snapshot(conn, identifier, snapshot)
    latest = current(conn, identifier, history=False)
    return {**latest, 'id': f"brouillon-{latest['copy']['version']}", 'status': 'provisoire',
            'score': latest['copy']['score'], 'copy': {**latest['copy'], 'pages': latest['pages']},
            'student': latest['student'] or {}}


def write_zip(target, snapshots, blobs, separator, decimal, *, check_pending=None, report=None):
    with zipfile.ZipFile(target, mode='w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo('releve.csv'), snapshot_csv(snapshots, separator, decimal),
                         compress_type=zipfile.ZIP_DEFLATED)
        for position, snapshot in enumerate(snapshots, start=1):
            if check_pending is not None:
                check_pending()
            name = f"copie-{snapshot['copy']['id']}-{snapshot['id']}.pdf"
            archive.writestr(zipfile.ZipInfo(name), snapshot_pdf(snapshot, blobs), compress_type=zipfile.ZIP_DEFLATED)
            if report is not None:
                report(position, len(snapshots))
    target.seek(0)
    digest = hashlib.file_digest(target, 'sha256').hexdigest()
    target.seek(0)
    return digest


def cache_directory(store, *, create=False):
    directory = store.tmp / '.evaluation-zips'
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    if os.path.lexists(directory):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise RegistryError('Le cache des exports doit être un dossier privé appartenant à la session locale.')
    return directory


def artifact_path(store, identifier, kind=KIND):
    return cache_directory(store) / f'{identifier}.{EXTENSIONS[kind]}'


def stamp(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def expired(result):
    return datetime.fromisoformat(result['expires_at']) <= datetime.now(timezone.utc)


def mark_gone(conn, identifier):
    transition(conn, identifier, 'failed', error=GONE, result={'gone': True, 'available': False})


def cache_members(store):
    directory = cache_directory(store)
    if directory.exists():
        for item in directory.iterdir():
            match = CACHE_NAME.fullmatch(item.name)
            if match:
                yield item, int(match[1] or match[3]), match[2]


def sync_cache(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def invalidate_assessment_zips(store, conn):
    """Appelé sous les verrous du registre et de la transaction de purge."""
    try:
        for path, _, _ in cache_members(store):
            path.unlink(missing_ok=True)
        directory = cache_directory(store)
        if directory.exists():
            sync_cache(directory)
    except OSError as error:
        raise RegistryError('Les exports temporaires doivent être retirés avant de poursuivre la purge.') from error
    jobs = all_rows(conn, """SELECT id FROM job WHERE kind IN (?,?) AND state IN
                    ('queued','running','pausing','paused','cancelling','succeeded')""", tuple(EXTENSIONS))
    for job in jobs:
        mark_gone(conn, job['id'])


def _open_ready(store, row):
    if row['state'] != 'succeeded':
        result = load(row['result']) if row['result'] else {}
        if result.get('gone') or row['error'] == GONE:
            raise HTTPException(410, GONE)
        raise HTTPException(409, 'Cet export n’est pas prêt au téléchargement.')
    result = load(row['result'])
    if expired(result) or load(row['payload'])['installation'] != _root_signature(store):
        raise HTTPException(410, GONE)
    try:
        fd = os.open(artifact_path(store, row['id'], row['kind']), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise HTTPException(410, GONE) from None
    file = os.fdopen(fd, 'rb')
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600
            or result['stamp'] != stamp(info)):
        file.close()
        raise HTTPException(410, GONE)
    return file, info, result


def _open_current(store, conn, job, records):
    if job['state'] == 'succeeded':
        validate_snapshot(read_state(conn), records)
        matches_inputs(store, conn, job['kind'], job['target'], load(job['payload']))
    return _open_ready(store, job)


def public_export(store, conn, job, records):
    public = job_public(job)
    if job['state'] == 'succeeded':
        result = {key: value for key, value in public['result'].items() if key != 'stamp'}
        try:
            file, _, _ = _open_current(store, conn, job, records)
            file.close()
        except (HTTPException, RegistryError, OSError):
            result['available'] = False
        else:
            result['available'] = True
        public['result'] = result
    return public


def export_inputs(conn, kind, identifier, entry, *, new=False):
    if kind == KIND:
        assessment = get_assessment(conn, identifier)
        if new:
            require_version(assessment, entry['version'])
        rows = snapshot_rows(conn, identifier)
        if new and not rows:
            raise HTTPException(409, 'Validez au moins une copie avant de demander le ZIP.')
        return rows, fingerprint(assessment, rows)
    if new:
        require_version(get_copy(conn, identifier), entry['version'])
    document = copy_document(conn, identifier, entry['snapshot'], entry['provisional'])
    return document, hashlib.sha256(dump(document).encode()).hexdigest()


def matches_inputs(store, conn, kind, identifier, entry):
    if read_state(conn) != entry['lineage'] or entry['installation'] != _root_signature(store):
        raise HTTPException(410, GONE)
    try:
        content, current = export_inputs(conn, kind, identifier, entry)
    except HTTPException as error:
        raise HTTPException(410, GONE) from error
    if current != entry['inputs']:
        raise HTTPException(410, GONE)
    return content


def request_export(store, kind, identifier, plain, mutation):
    try:
        with registry_lock(registry_location(store.root)) as records, store.transaction(write=True) as conn:
            previous = mutation.replay(conn)
            if previous is not None:
                return public_export(store, conn, one(conn, 'SELECT * FROM job WHERE id=?', (previous,)), records)
            _, signature = export_inputs(conn, kind, identifier, plain, new=True)
            lineage = read_state(conn)
            validate_snapshot(lineage, records)
            job = enqueue(conn, kind, identifier, {**plain, 'inputs': signature, 'lineage': lineage,
                                                   'installation': _root_signature(store), 'request': mutation.key})
            mutation.record(conn, job['id'])
            return job
    except RegistryError as error:
        raise HTTPException(409, str(error)) from None


def export_status(store, kind, identifier, job_id=None):
    try:
        with registry_lock(registry_location(store.root)) as records, store.transaction() as conn:
            row = conn.execute('''SELECT * FROM job WHERE kind=? AND target=? AND (? IS NULL OR id=?)
                               ORDER BY id DESC LIMIT 1''', (kind, identifier, job_id, job_id)).fetchone()
            if row is None:
                if kind == KIND:
                    get_assessment(conn, identifier)
                else:
                    get_copy(conn, identifier)
                return None
            return public_export(store, conn, dict(row), records)
    except RegistryError as error:
        raise HTTPException(409, str(error)) from None


def open_export(store, kind, target, identifier):
    try:
        with registry_lock(registry_location(store.root)) as records, store.transaction() as conn:
            job = one(conn, 'SELECT * FROM job WHERE id=? AND kind=? AND target=?', (identifier, kind, target))
            return _open_current(store, conn, job, records)
    except (RegistryError, OSError) as error:
        raise HTTPException(410, GONE) from error


def maintain_assessment_zips(store, startup=False):
    """Ne retire que les fichiers produits par ce cache et rend leur état observable."""
    try:
        with registry_lock(registry_location(store.root)) as records, store.transaction(write=True) as conn:
            for path, identifier, extension in cache_members(store):
                job = conn.execute('SELECT * FROM job WHERE id=? AND kind IN (?,?)', (identifier, *EXTENSIONS)).fetchone()
                if extension is None:
                    if startup or job is None or job['state'] not in {'running','pausing','cancelling'}:
                        path.unlink(missing_ok=True)
                elif job is None or job['state'] != 'succeeded' or EXTENSIONS[job['kind']] != extension:
                    path.unlink(missing_ok=True)
                else:
                    try:
                        file, _, _ = _open_current(store, conn, job, records)
                        file.close()
                    except (HTTPException, OSError):
                        path.unlink(missing_ok=True)
                        mark_gone(conn, identifier)
    except (RegistryError, OSError):
        # A damaged cache cannot be opened or published. The other local jobs stay available.
        return


def process_export(store, job, entry, check_pending):
    identifier, target = job['id'], job['target']
    kind = job['kind']
    unit = 'copies' if kind == KIND else 'pages'

    def report(done, total):
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE job SET result=? WHERE id=? AND state='running'",
                         (dump({'preparation': {unit: done, 'total': total}}), identifier))

    temporary = None
    archive = None
    created = False
    committed = False
    try:
        registry = registry_location(store.root)
        with registry_lock(registry) as records, store.transaction() as conn:
            if one(conn, 'SELECT state FROM job WHERE id=?', (identifier,))['state'] != 'running':
                raise PreparationInterrupted()
            validate_snapshot(read_state(conn), records)
            inputs = matches_inputs(store, conn, kind, target, entry)
            directory = cache_directory(store, create=True)
            destination = artifact_path(store, identifier, kind)
            fd, temporary = tempfile.mkstemp(prefix=f'.{identifier}-', suffix='.part', dir=directory)
            archive = os.fdopen(fd, 'w+b')
        with archive:
            check_pending()
            if kind == KIND:
                snapshots = [load(row['data']) for row in inputs]
                report(0, len(snapshots))
                digest = write_zip(archive, snapshots, store.blobs, entry['separator'], entry['decimal'],
                                   check_pending=check_pending, report=report)
                result = {'copies': len(snapshots)}
            else:
                pages = len(inputs['copy']['pages'])
                report(0, pages)
                write_snapshot_pdf(archive, inputs, store.blobs, entry['mode'], check_pending=check_pending, report=report)
                archive.seek(0)
                digest = hashlib.file_digest(archive, 'sha256').hexdigest()
                result = {'pages': pages, 'mode': entry['mode'], 'snapshot': inputs['id'],
                          'filename': f"copie-{target}-{inputs['id']}.pdf"}
            os.fsync(archive.fileno())
            with registry_lock(registry) as records, store.transaction(write=True) as conn:
                if one(conn, 'SELECT state FROM job WHERE id=?', (identifier,))['state'] != 'running':
                    raise PreparationInterrupted()
                validate_snapshot(read_state(conn), records)
                matches_inputs(store, conn, kind, target, entry)
                os.link(temporary, destination, follow_symlinks=False)
                created = True
                sync_cache(directory)
                info = os.fstat(archive.fileno())
                transition(conn, identifier, 'succeeded', result={
                    **result, 'sha256': digest, 'bytes': info.st_size, 'stamp': stamp(info),
                    'expires_at': (datetime.now(timezone.utc) + LIFETIME).isoformat(),
                })
            committed = True
    except RegistryError as error:
        raise DocumentError(str(error)) from None
    finally:
        if archive is not None and not archive.closed:
            archive.close()
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
        if created and not committed:
            destination.unlink(missing_ok=True)
