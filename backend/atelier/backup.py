"""Consistent, encrypted backups of an Atelier data directory."""

import argparse
from contextlib import closing, contextmanager, nullcontext, suppress
import ctypes
from datetime import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

from .purge_registry import RegistryError, read_state, registry_location, registry_lock, validate_snapshot
from .circuit_integrite import AncrageCircuit, FICHIER_INTEGRITE, identites_coffre, sauvegarder_coffre
from .circuit_runtime import charger_module, verrou_espace
from .store import Store, location, now

MAGIC = b"ATELIER-BACKUP-1\n"
MAX_BYTES = 100 * 1024**3
MAX_MANIFEST = 8 * 1024**2
MAX_FILES = 50_000
CHUNK_SIZE = 1024**2
DIGEST = re.compile(r"[0-9a-f]{64}")
RECIPIENT = re.compile(r"age1[02-9ac-hj-np-z]{58}")
DATABASE = "atelier.sqlite3"
CODE_COPIE = r"[A-Za-z0-9_-]{1,16}"
FICHIER_CIRCUIT = re.compile(
    r"(?P<assessment>[1-9][0-9]{0,18})/(?:00_references/(?:bareme_valide|circuit_evaluation|atelier_liaison|dossier_circuit)\.json"
    rf"|01_pages/{CODE_COPIE}/p[0-9]{{2,3}}_vue\.jpg"
    rf"|03_corrections/{CODE_COPIE}/decisions_finales(?:\.json|\.annulee-[1-9][0-9]{{0,18}}\.json\.bak)"
    rf"|04_bilans/{CODE_COPIE}/bilan\.json|prive/(?:correspondance|commentaires_types)\.json|prive/circuit/journal\.jsonl"
    rf"|prive/circuit/(?:saisie|confrontation|arbitrages)/{CODE_COPIE}\.(?:json|bak)"
    rf"|prive/circuit/confrontation/{CODE_COPIE}\.annulee-[1-9][0-9]{{0,18}}\.json\.bak"
    r"|prive/circuit/verifications/[1-9][0-9]{0,18}\.json"
    rf"|prive/circuit/versions_bilan/{CODE_COPIE}/[0-9a-f]{{64}}\.json)"
)


class BackupError(RuntimeError):
    """An actionable, safe backup or restore diagnostic."""


def backups_location():
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return Path(os.environ.get("ATELIER_BACKUPS", base / "atelier-correction-sauvegardes")).expanduser()


def _age_binary():
    binary = shutil.which("age")
    if not binary:
        raise BackupError("Installez age pour chiffrer et restaurer les sauvegardes.")
    return binary


def _new_path(value):
    path = Path(value).expanduser()
    if not path.name:
        raise BackupError("Indiquez un nouveau nom de destination.")
    resolved = path.parent.resolve() / path.name
    if os.path.lexists(resolved):
        raise BackupError("La destination existe déjà. Choisissez un nouveau chemin.")
    return resolved


@contextmanager
def _regular_file(path, *, missing, private=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise BackupError(missing) from None
    except OSError as error:
        raise BackupError("Fichier inaccessible ou lien symbolique.") from error
    with os.fdopen(fd, "rb") as reader:
        info = os.fstat(reader.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise BackupError("Le fichier doit être un fichier ordinaire.")
        if private and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise BackupError("Restreignez la clé privée à son propriétaire avec chmod 600.")
        yield reader, info


def _copy_checked(reader, writer, record, *, label, check_pending=None):
    remaining = record["size"]
    sha = hashlib.sha256()
    while remaining:
        if check_pending is not None:
            check_pending()
        block = reader.read(min(remaining, CHUNK_SIZE))
        if not block:
            raise BackupError(f"Données tronquées ({label}).")
        sha.update(block)
        writer.write(block)
        remaining -= len(block)
    if sha.hexdigest() != record["sha256"]:
        raise BackupError(f"L’empreinte ne correspond pas ({label}).")


def _job_digest(raw):
    try:
        digest = json.loads(raw)["digest"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise BackupError("Un import enregistré ne référence pas son fichier.") from None
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise BackupError("Un import enregistré a une empreinte invalide.")
    return digest


def _references(conn):
    columns = {row[1] for row in conn.execute("PRAGMA table_info(source_file)")}
    queries = ["SELECT digest FROM source_file", "SELECT digest FROM source_page",
               "SELECT thumbnail FROM source_page WHERE thumbnail IS NOT NULL"]
    if "container_digest" in columns:
        queries.append("SELECT container_digest FROM source_file WHERE container_digest IS NOT NULL")
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='image_transform'").fetchone():
        queries.append("SELECT digest FROM image_transform")
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='prepared_origin'").fetchone():
        queries.append("SELECT digest FROM prepared_origin")
    digests = {row[0] for query in queries for row in conn.execute(query)}
    digests.update(_job_digest(row[0]) for row in conn.execute("SELECT payload FROM job WHERE kind='import'"))
    if not all(isinstance(digest, str) and DIGEST.fullmatch(digest) for digest in digests):
        raise BackupError("Une référence de fichier a une empreinte invalide.")
    return digests


def _snapshot_database(store, destination, check_pending=None):
    if not store.db.is_file():
        raise BackupError("La base de l’Atelier est absente. Initialisez l’installation.")
    deadline = time.monotonic() + 120

    def progress(*_):
        if check_pending is not None:
            check_pending()
        if time.monotonic() > deadline:
            raise BackupError("La copie de la base a dépassé le délai de 120 secondes. Réessayez hors des imports.")

    with closing(store.connect()) as source, closing(sqlite3.connect(destination)) as target:
        source.backup(target, pages=256, progress=progress)
        target.execute("PRAGMA journal_mode=DELETE")
    destination.chmod(0o600)


def _read_database(path, *, check=False):
    allowed_version = max(int(item.name.partition("_")[0])
                          for item in Path(__file__).with_name("migrations").glob("[0-9]*.sql"))
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    deadline = time.monotonic() + 60
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA query_only=ON")
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if not 1 <= version <= allowed_version:
            raise BackupError("Version de base inconnue. Installez la version compatible de l’Atelier.")
        if check and (conn.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok"
                      or conn.execute("PRAGMA foreign_key_check").fetchone() is not None):
            raise BackupError("La base restaurée ne passe pas les contrôles d’intégrité SQLite.")
        return version, _references(conn)


def _circuits_lies(database):
    uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        if not conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='circuit_preparation'").fetchone():
            return {}
        return {str(identifiant): lien for identifiant, lien in conn.execute(
            """SELECT p.assessment_id,p.link_id FROM circuit_preparation p
               WHERE EXISTS (SELECT 1 FROM circuit_copy_source c WHERE c.assessment_id=p.assessment_id)""")}


def _controler_liaisons(circuits, attendus, chemins):
    dossiers_archives = {match["assessment"] for chemin in chemins if (match := FICHIER_CIRCUIT.fullmatch(chemin))}
    if dossiers_archives != attendus.keys():
        raise BackupError("Les dossiers du circuit ne correspondent pas aux évaluations de la base.")
    for identifier, lien in attendus.items():
        for nom in ("atelier_liaison", "bareme_valide", "circuit_evaluation"):
            if f"{identifier}/00_references/{nom}.json" not in chemins:
                raise BackupError("Les références indispensables d’un circuit sont absentes de la sauvegarde.")
        fichier = circuits / identifier / "00_references" / "atelier_liaison.json"
        try:
            with _regular_file(fichier, missing="Liaison du circuit introuvable.") as (flux, info):
                if info.st_size > MAX_MANIFEST:
                    raise BackupError("La liaison du circuit dépasse la taille autorisée.")
                record = json.load(flux)
        except (ValueError, RecursionError):
            raise BackupError("La liaison du circuit est illisible.") from None
        if not isinstance(record, dict) or record.get("link_id") != lien or record.get("atelier_assessment_id") != int(identifier):
            raise BackupError("La liaison du circuit ne correspond pas à l’évaluation sauvegardée.")


def _records_circuits(database, circuits):
    attendus = _circuits_lies(database)
    records = []
    if attendus and circuits.is_symlink():
        raise BackupError("Le répertoire des circuits est un lien symbolique.")
    for identifier in attendus:
        dossier = circuits / identifier
        if not dossier.is_dir() or dossier.is_symlink():
            raise BackupError("Le dossier d’une évaluation liée au circuit est absent ou redirigé.")
        for parent, repertoires, fichiers in os.walk(dossier):
            if any((Path(parent) / nom).is_symlink() for nom in repertoires):
                raise BackupError("Un sous-dossier du circuit est un lien symbolique.")
            for nom in fichiers:
                fichier = Path(parent) / nom
                chemin = fichier.relative_to(circuits).as_posix()
                if not FICHIER_CIRCUIT.fullmatch(chemin):
                    continue
                if len(records) >= MAX_FILES:
                    raise BackupError("Le nombre de fichiers des circuits dépasse la limite de sauvegarde.")
                with _regular_file(fichier, missing="Fichier de circuit absent.") as (flux, info):
                    records.append({"path": chemin, "size": info.st_size, "sha256": hashlib.file_digest(flux, "sha256").hexdigest()})
    _controler_liaisons(circuits, attendus, {item["path"] for item in records})
    return sorted(records, key=lambda item: item["path"])


def _controler_journaux_circuits(database, circuits, coffre):
    modele = charger_module("modele")
    attendus = _circuits_lies(database)
    try:
        ancres = identites_coffre(coffre)
        if not {str(identifiant) for identifiant in ancres} <= attendus.keys():
            raise modele.Refus("Une ancre ne correspond à aucune évaluation sauvegardée.")
        for identifier in attendus:
            identite = ancres.get(int(identifier))
            ancre = AncrageCircuit(coffre.parent, int(identifier), identite) if identite else None
            circuit = modele.Circuit(circuits / identifier, ancrage=ancre)
            if identite and (circuit.identite or {}).get("evaluation_id") != identite:
                raise modele.Refus("L’ancre sauvegardée appartient à une autre évaluation.")
            erreurs = circuit.verifier_chaine_journal()
            if erreurs:
                raise modele.Refus("; ".join(erreurs))
    except (modele.Refus, OSError, sqlite3.Error) as erreur:
        raise BackupError(f"Intégrité des journaux du circuit : {erreur}") from None


def _manifest(database, blobs):
    version, digests = _read_database(database)
    with database.open("rb") as reader:
        record = {"sha256": hashlib.file_digest(reader, "sha256").hexdigest(), "size": database.stat().st_size}
    documents = []
    for digest in sorted(digests):
        with _regular_file(blobs / digest, missing=f"Fichier référencé manquant ({digest}).") as (_, info):
            documents.append({"sha256": digest, "size": info.st_size})
    report = {"format": 1, "schema_version": version, "created_at": now(), "database": record, "blobs": documents}
    circuits = _records_circuits(database, blobs.parent / "circuits")
    if circuits:
        report.update(format=2, circuits=circuits)
        coffre = database.with_name(FICHIER_INTEGRITE)
        _controler_journaux_circuits(database, blobs.parent / "circuits", coffre)
        if coffre.is_file():
            with _regular_file(coffre, missing="Coffre d’intégrité absent.", private=True) as (flux, info):
                report.update(format=3, integrite_circuit={
                    "sha256": hashlib.file_digest(flux, "sha256").hexdigest(), "size": info.st_size})
    return report


def _check_record(record):
    return (isinstance(record, dict) and record.keys() == {"sha256", "size"}
            and isinstance(record["sha256"], str) and DIGEST.fullmatch(record["sha256"])
            and type(record["size"]) is int and record["size"] >= 0)


def _check_manifest(report, max_bytes):
    champs = {"format", "schema_version", "created_at", "database", "blobs"}
    extensions = {1: set(), 2: {"circuits"}, 3: {"circuits", "integrite_circuit"}}
    if (not isinstance(report, dict)
            or type(report.get("format")) is not int or report["format"] not in extensions
            or report.keys() != champs | extensions[report["format"]]
            or type(report["schema_version"]) is not int or report["schema_version"] <= 0
            or not isinstance(report["created_at"], str)
            or not _check_record(report["database"]) or report["database"]["size"] < 100
            or not isinstance(report["blobs"], list) or len(report["blobs"]) > MAX_FILES
            or not all(_check_record(item) for item in report["blobs"])):
        raise BackupError("Le manifeste de sauvegarde est invalide ou hors limite.")
    try:
        if datetime.fromisoformat(report["created_at"]).utcoffset() is None:
            raise ValueError
    except ValueError:
        raise BackupError("Date du manifeste de sauvegarde invalide.") from None
    blob_ids = {entry["sha256"] for entry in report["blobs"]}
    if len(blob_ids) != len(report["blobs"]):
        raise BackupError("Le manifeste de sauvegarde contient un doublon.")
    total = report["database"]["size"] + sum(entry["size"] for entry in report["blobs"])
    if report["format"] >= 2:
        circuits = report["circuits"]
        if (not isinstance(circuits, list) or not circuits or len(circuits) + len(report["blobs"]) > MAX_FILES
                or not all(isinstance(item, dict) and item.keys() == {"path", "size", "sha256"}
                           and isinstance(item["path"], str) and FICHIER_CIRCUIT.fullmatch(item["path"])
                           and _check_record({"size": item["size"], "sha256": item["sha256"]}) for item in circuits)
                or len({item["path"] for item in circuits}) != len(circuits)):
            raise BackupError("Le manifeste des circuits est invalide ou hors limite.")
        total += sum(item["size"] for item in circuits)
    if report["format"] == 3:
        coffre = report["integrite_circuit"]
        if not _check_record(coffre) or coffre["size"] < 100:
            raise BackupError("Le manifeste du coffre d’intégrité est invalide.")
        total += coffre["size"]
    if total > max_bytes:
        raise BackupError("L’archive dépasse la limite de volume autorisée.")
    return total


def _write_stream(writer, report, database, blobs, check_pending=None):
    metadata = json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(metadata) > MAX_MANIFEST:
        raise BackupError("Manifeste de sauvegarde trop volumineux.")
    writer.write(MAGIC)
    writer.write(len(metadata).to_bytes(4, "big"))
    writer.write(metadata)
    records = [(database, report["database"], "base SQLite")]
    records.extend((blobs / item["sha256"], item, item["sha256"]) for item in report["blobs"])
    records.extend((blobs.parent / "circuits" / item["path"], item, item["path"]) for item in report.get("circuits", []))
    if "integrite_circuit" in report:
        records.append((database.with_name(FICHIER_INTEGRITE), report["integrite_circuit"], "coffre d’intégrité"))
    for path, record, label in records:
        with _regular_file(path, missing=f"Fichier référencé manquant ({label}).") as (reader, info):
            if record["size"] != info.st_size:
                raise BackupError(f"La taille du fichier a changé ({label}).")
            _copy_checked(reader, writer, record, label=label, check_pending=check_pending)
            if reader.read(1):
                raise BackupError(f"La taille du fichier a changé ({label}).")


def _read_manifest(reader):
    if reader.read(len(MAGIC)) != MAGIC:
        raise BackupError("Impossible d’ouvrir le flux. Vérifiez la clé, l’archive et sa version.")
    length = int.from_bytes(reader.read(4), "big")
    if not 0 < length <= MAX_MANIFEST:
        raise BackupError("Manifeste de sauvegarde hors limite.")
    metadata = reader.read(length)
    if len(metadata) != length:
        raise BackupError("Manifeste de sauvegarde tronqué.")
    try:
        return json.loads(metadata)
    except (ValueError, RecursionError):
        raise BackupError("Manifeste de sauvegarde illisible.") from None


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _extract_stream(reader, stage, max_bytes, check_pending=None):
    report = _read_manifest(reader)
    total = _check_manifest(report, max_bytes)
    if shutil.disk_usage(stage).free < total:
        raise BackupError("Espace insuffisant pour restaurer tous les fichiers.")
    blobs = stage / "fichiers"
    blobs.mkdir(mode=0o700)
    database = stage / DATABASE
    records = [(database, report["database"], "base SQLite")]
    records.extend((blobs / item["sha256"], item, item["sha256"]) for item in report["blobs"])
    circuits = stage / "circuits"
    chemins = {item["path"] for item in report.get("circuits", [])}
    records.extend((circuits / item["path"], item, item["path"]) for item in report.get("circuits", []))
    coffre = stage / "configuration" / FICHIER_INTEGRITE
    if "integrite_circuit" in report:
        records.append((coffre, report["integrite_circuit"], "coffre d’intégrité"))
    for path, record, label in records:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as writer:
            _copy_checked(reader, writer, record, label=label, check_pending=check_pending)
            writer.flush()
            os.fsync(writer.fileno())
    if reader.read(1):
        raise BackupError("Des données inattendues suivent les fichiers du manifeste.")
    version, required = _read_database(database, check=True)
    if version != report["schema_version"] or required != {item["sha256"] for item in report["blobs"]}:
        raise BackupError("Le manifeste ne correspond pas à la base ou à ses fichiers référencés.")
    _controler_liaisons(circuits, _circuits_lies(database), chemins)
    if chemins:
        _controler_journaux_circuits(database, circuits, coffre)
    if coffre.is_file():
        _sync_directory(coffre.parent)
    if chemins:
        for dossier in sorted({parent for chemin in chemins for parent in (circuits / chemin).parents
                               if parent.is_relative_to(circuits)}, key=lambda parent: -len(parent.parts)):
            dossier.chmod(0o700)
            _sync_directory(dossier)
    _sync_directory(blobs)
    _sync_directory(stage)
    return report


@contextmanager
def _age_process(command, **kwargs):
    process = subprocess.Popen(command, stderr=subprocess.DEVNULL, **kwargs)
    try:
        yield process
    finally:
        if process.stdin is not None:
            with suppress(BrokenPipeError):
                process.stdin.close()
        if process.stdout is not None:
            process.stdout.close()
        if process.poll() is None:
            process.kill()
            process.wait()


def _publish(stage, target):
    # With RENAME_NOREPLACE, concurrent creation of the destination leaves it untouched.
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2"):
        raise BackupError("La publication atomique exige renameat2 (Linux).")
    rename = libc.renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    at_fdcwd, rename_noreplace = -100, 1
    failed = rename(at_fdcwd, os.fsencode(stage), at_fdcwd, os.fsencode(target), rename_noreplace)
    if failed:
        code = ctypes.get_errno()
        if code in {errno.EEXIST, errno.ENOTEMPTY}:
            raise BackupError("La destination existe déjà. Choisissez un nouveau chemin.")
        raise BackupError("Impossible de publier le résultat sur ce système de fichiers.") from OSError(
            code, os.strerror(code)
        )


def create_backup(store: Store, recipient: str, output: Path, *, max_bytes=MAX_BYTES, kind="manuelle",
                  check_pending=None, publication_guard=None, staging_prefix=None) -> dict:
    """Stream an online SQLite snapshot and its immutable referenced files through age."""
    from fastapi import HTTPException
    from .circuit_preparation import reprendre_publications

    try:
        with registry_lock(registry_location(store.root)) as records, verrou_espace(store, exclusif=True):
            reprendre_publications(store)
            return _create_backup(store, recipient, output, records, max_bytes, kind,
                                  check_pending, publication_guard, staging_prefix)
    except RegistryError as error:
        raise BackupError(str(error)) from None
    except HTTPException as error:
        raise BackupError(str(error.detail)) from None


def _database_lineage(database):
    uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        return read_state(conn)


def _create_backup(store, recipient, output, registry, max_bytes, kind, check_pending, publication_guard, staging_prefix):
    binary = _age_binary()
    if not RECIPIENT.fullmatch(recipient):
        raise BackupError("Utilisez une clé publique age1… produite par age-keygen.")
    destination = _new_path(output)
    encrypted = None
    try:
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=staging_prefix or "sauvegarde-", dir=store.tmp) as temporary:
            database = Path(temporary) / DATABASE
            _snapshot_database(store, database, check_pending)
            state = _database_lineage(database)
            if state:
                validate_snapshot(state, registry)
            try:
                sauvegarder_coffre(store.config, database.with_name(FICHIER_INTEGRITE))
            except charger_module("modele").Refus as error:
                raise BackupError(str(error)) from None
            report = _manifest(database, store.blobs)
            _check_manifest(report, max_bytes)
            descriptor, encrypted = tempfile.mkstemp(prefix=staging_prefix or ".atelier-", suffix=".age", dir=destination.parent)
            with os.fdopen(descriptor, "wb") as writer:
                with _age_process([binary, "--encrypt", "--recipient", recipient],
                                  stdin=subprocess.PIPE, stdout=writer) as process:
                    _write_stream(process.stdin, report, database, store.blobs, check_pending)
                    process.stdin.close()
                    if process.wait(timeout=20) != 0:
                        raise BackupError("Échec du chiffrement. Vérifiez la clé publique et l’espace de destination.")
                writer.flush()
                os.fsync(writer.fileno())
            guard = publication_guard(Path(encrypted), report, state) if publication_guard else nullcontext()
            with guard:
                _publish(encrypted, destination)
                _sync_directory(destination.parent)
                from .archive_retention import record_archive
                record_archive(store, destination, report, kind, state)
            return report
    except BrokenPipeError:
        raise BackupError("Chiffrement interrompu. Vérifiez la clé publique et l’espace de destination.") from None
    except (OSError, sqlite3.Error, subprocess.TimeoutExpired):
        raise BackupError("Sauvegarde interrompue. Vérifiez l’accès et l’espace des disques.") from None
    finally:
        if encrypted is not None:
            Path(encrypted).unlink(missing_ok=True)


def file_stamp(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def _hold_archived_provider_jobs(database):
    from .jobs import RESTORED_PROVIDER_JOBS, restored_provider_jobs

    with closing(sqlite3.connect(database)) as conn, conn:
        jobs = conn.execute("""SELECT id,fingerprint FROM job WHERE provider IS NOT NULL
            AND state IN ('queued','running','paused','pausing','cancelling')""").fetchall()
        if jobs:
            retained = restored_provider_jobs(conn)
            retained.update((str(identifier), fingerprint) for identifier, fingerprint in jobs)
            conn.execute("""INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                         (RESTORED_PROVIDER_JOBS, json.dumps(retained)))


def restore_backup(archive: Path, identity: Path, target: Path, *, max_bytes=MAX_BYTES, legacy_reviewed=False,
                   registry=None, expected_stamps=None, check_pending=None, publication_guard=None, staging_prefix=None) -> dict:
    """Validate and restore an archive into an entirely new data directory."""
    binary = _age_binary()
    archive = Path(archive).expanduser().absolute()
    identity = Path(identity).expanduser().absolute()
    destination = _new_path(target)
    if not destination.parent.is_dir():
        raise BackupError("Le répertoire parent de la destination est absent.")
    try:
        with (_regular_file(identity, missing="La clé privée est absente.", private=True) as (private_key, key_info),
              _regular_file(archive, missing="L’archive de sauvegarde est absente.", private=expected_stamps is not None) as (encrypted, info)):
            if expected_stamps is not None and expected_stamps != [file_stamp(info), file_stamp(key_info)]:
                raise BackupError("L’archive ou la clé locale a changé depuis la demande. Préparez une nouvelle restauration.")
            if info.st_size > max_bytes + MAX_MANIFEST + max_bytes // 100 + 1024**2:
                raise BackupError("La taille de l’archive chiffrée dépasse la limite autorisée.")
            with tempfile.TemporaryDirectory(prefix=staging_prefix or ".restauration-atelier-", dir=destination.parent) as sandbox:
                stage = Path(sandbox) / "donnees"
                stage.mkdir(mode=0o700)
                identity_fd = private_key.fileno()
                with _age_process([binary, "--decrypt", "--identity", f"/proc/self/fd/{identity_fd}"],
                                  stdin=encrypted, stdout=subprocess.PIPE, pass_fds=(identity_fd,)) as process:
                    report = _extract_stream(process.stdout, stage, max_bytes, check_pending)
                    if process.wait(timeout=20) != 0:
                        raise BackupError("Déchiffrement incomplet. Vérifiez la clé et l’intégrité de l’archive.")
                with registry_lock(registry or registry_location(destination)) as records:
                    state = _database_lineage(stage / DATABASE)
                    validate_snapshot(state, records, legacy_reviewed=legacy_reviewed)
                    _hold_archived_provider_jobs(stage / DATABASE)
                    guard = publication_guard(stage, report, state) if publication_guard else nullcontext()
                    with guard:
                        _publish(stage, destination)
                        _sync_directory(destination.parent)
                return report
    except RegistryError as error:
        raise BackupError(str(error)) from None
    except (OSError, sqlite3.Error, subprocess.TimeoutExpired):
        raise BackupError("Restauration interrompue. Vérifiez l’archive, le disque et les droits.") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sauvegarde chiffrée et restauration de l’Atelier.")
    commands = parser.add_subparsers(dest="action", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--recipient", required=True)
    backup.add_argument("--output", type=Path)
    retention = commands.add_parser("retention")
    selection = retention.add_mutually_exclusive_group()
    selection.add_argument("--confirm", help="empreinte de l’aperçu selon la durée de conservation actuelle")
    selection.add_argument("--index-migration", type=Path, help="archive locale historique à authentifier puis inventorier")
    retention.add_argument("--identity", type=Path, help="clé privée pour une archive historique")
    restore = commands.add_parser("restore")
    restore.add_argument("--identity", type=Path, required=True)
    restore.add_argument("--target", type=Path, required=True)
    restore.add_argument("--registry", type=Path, help="répertoire privé du registre d’origine")
    restore.add_argument("--legacy-reviewed", action="store_true",
                         help="attester la revue des suppressions avant d’ouvrir une archive sans filiation")
    restore.add_argument("archive", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "backup":
            output = args.output or backups_location() / f"atelier-{datetime.now():%Y%m%d-%H%M%S-%f}.age"
            report = create_backup(Store(location()), args.recipient, output)
            print(f"Sauvegarde chiffrée: {output} ({len(report['blobs'])} fichiers vérifiés).")
        elif args.action == "retention":
            from .archive_retention import archive_retention, register_migration_archive
            store = Store(location())
            if not store.db.is_file():
                raise BackupError("Base active absente. Désignez le dossier de l’installation.")
            report = (register_migration_archive(store, args.index_migration, identity=args.identity)
                      if args.index_migration else archive_retention(store, token=args.confirm))
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1 if report["status"] == "aperçu modifié" else 0
        else:
            print("Une archive ancienne peut réintroduire des dossiers supprimés depuis sa création.",
                  file=sys.stderr)
            if args.registry:
                if not args.registry.expanduser().is_dir():
                    raise BackupError("Le répertoire désigné pour le registre n’existe pas.")
                os.environ["ATELIER_PURGE_REGISTRY"] = str(args.registry)
            elif "ATELIER_PURGE_REGISTRY" not in os.environ:
                os.environ["ATELIER_PURGE_REGISTRY"] = str(registry_location(location()))
            report = restore_backup(args.archive, args.identity, args.target,
                                    legacy_reviewed=args.legacy_reviewed)
            print(f"Données restaurées: {args.target} ({len(report['blobs'])} fichiers vérifiés).")
    except (BackupError, RegistryError) as error:
        print(f"Erreur: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
