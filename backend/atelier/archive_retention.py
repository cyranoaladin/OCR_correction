"""Retention of backups actually published by this installation."""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile

from .provider_storage import ProviderError, load_record, record_lock, save_record
from .purge_registry import RegistryError, read_state, registry_location
from .store import dump

INVENTORY = "archives.json"
AGE_HEADER = b"age-encryption.org/v1\n"
ZIP_HEADER = b"PK\x03\x04"
MIGRATION_NAME = re.compile(r"migration-(\d+)-vers-(\d+)-\d{8}-\d{6}-\d{6}\.age")
LEGACY_EXPORT = re.compile(r"tmp[a-z0-9_]{8}\.zip")


def _private_stamp(path, header=AGE_HEADER):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as archive:
        info = os.fstat(archive.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or archive.read(len(header)) != header):
            raise RegistryError("Fichier non privé, non ordinaire ou sans en-tête attendu.")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def _installation(store):
    return hashlib.sha256(os.fsencode(store.root.resolve())).hexdigest()


def record_archive(store, destination, report, kind, state):
    registry = registry_location(store.root)
    target = destination.absolute()
    try:
        stamp = _private_stamp(target)
        with record_lock(registry, INVENTORY):
            inventory = load_record(registry, INVENTORY)
            inventory[str(target)] = {
                "installation": _installation(store), "lineage": state["lineage"] if state else None,
                "kind": kind, "created_at": report["created_at"], "stat": stamp,
            }
            save_record(registry, INVENTORY, inventory)
    except (RegistryError, OSError, ProviderError):
        raise RegistryError("L’archive chiffrée a été créée. Son ajout au suivi de conservation a échoué.") from None


def _matches(path, saved, header=AGE_HEADER):
    try:
        parent = path.parent.stat()
        return (parent.st_uid == os.getuid() and not parent.st_mode & 0o022
                and path.parent.resolve() == path.parent
                and _private_stamp(path, header) == saved)
    except (RegistryError, OSError):
        return False


def archive_catalog(store, *, include_path=False):
    registry = registry_location(store.root)
    installation = _installation(store)
    try:
        index = load_record(registry, INVENTORY)
        entries = []
        for path, entry in index.items():
            if not isinstance(entry, dict) or entry.get("installation") != installation:
                continue
            saved = entry.get("stat")
            if not isinstance(saved, list) or len(saved) != 4 or not all(type(value) is int for value in saved):
                raise RegistryError("L’inventaire des sauvegardes contient une empreinte de fichier invalide.")
            source = Path(path)
            entries.append({"name": source.name, "kind": entry["kind"], "created_at": entry["created_at"],
                            "bytes": saved[2], "available": _matches(source, saved)})
            if include_path:
                entries[-1]["directory"] = str(source.parent)
        return sorted(entries, key=lambda entry: (entry["created_at"], entry["name"]), reverse=True)
    except (ProviderError, OSError, KeyError) as error:
        raise RegistryError("L’inventaire local des sauvegardes est illisible.") from error


def register_migration_archive(store, archive, *, identity=None):
    from .backup import (_age_binary, _age_process, _database_lineage, _extract_stream,
                         _regular_file, BackupError, DATABASE, MAX_BYTES, MAX_MANIFEST)
    import subprocess

    folder = (store.root / "avant-migrations").resolve()
    source = Path(archive).expanduser().absolute()
    versions = MIGRATION_NAME.fullmatch(source.name)
    if source.parent.resolve() != folder or not versions or int(versions[1]) >= int(versions[2]):
        raise BackupError("Sélectionnez une archive de migration dans le dossier local avant-migrations.")
    source = folder / source.name
    key = Path(identity).expanduser().absolute() if identity else store.config / "cle-migrations.age"
    try:
        stamp = _private_stamp(source)
        with _regular_file(key, missing="Clé des migrations absente.", private=True), _regular_file(
                source, missing="Archive de migration absente.", private=True) as (ciphertext, info):
            if info.st_size > MAX_BYTES + MAX_MANIFEST + MAX_BYTES // 100 + 1024**2:
                raise BackupError("Archive de migration hors limite.")
            with tempfile.TemporaryDirectory(prefix="verification-migration-", dir=store.tmp) as staging:
                with _age_process([_age_binary(), "--decrypt", "--identity", str(key)],
                                  stdin=ciphertext, stdout=subprocess.PIPE) as process:
                    directory = Path(staging)
                    report = _extract_stream(process.stdout, directory, MAX_BYTES)
                    if process.wait(timeout=20) != 0:
                        raise BackupError("Authentification de l’archive de migration impossible.")
                state = _database_lineage(directory / DATABASE)
        with store.transaction() as conn:
            active = read_state(conn)
        if (report["schema_version"] != int(versions[1]) or _private_stamp(source) != stamp
                or (state and active and state["lineage"] != active["lineage"])):
            raise BackupError("Archive différente de la migration ou de l’installation indiquée.")
        record_archive(store, source, report, "avant-migration", state)
        return {"status": "archive vérifiée et indexée", "path": str(source), "created_at": report["created_at"]}
    except (OSError, subprocess.TimeoutExpired):
        raise BackupError("Archive de migration illisible ou droits insuffisants.") from None


def _old_named_exports(store, cutoff):
    matches = []
    for path in sorted(store.tmp.iterdir()):
        if not LEGACY_EXPORT.fullmatch(path.name):
            continue
        try:
            stamp = _private_stamp(path, ZIP_HEADER)
            created = datetime.fromtimestamp(stamp[-1] / 1_000_000_000, timezone.utc)
            if created <= cutoff:
                with zipfile.ZipFile(path) as archive:
                    contents = archive.namelist()
                    if not contents or contents[0] != "releve.csv":
                        continue
                matches.append(({"path": str(path), "kind": "export temporaire hérité",
                                 "created_at": created.isoformat()}, stamp))
        except (RegistryError, OSError, ValueError, zipfile.BadZipFile):
            continue
    return matches


def _remove(path):
    path.unlink()
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

def archive_retention(store, *, token=None, now=None):
    from .privacy import settings_for

    current = now or datetime.now(timezone.utc)
    registry = registry_location(store.root)
    installation = _installation(store)
    with store.transaction() as conn:
        policy = settings_for(conn).retention
        state = read_state(conn)
    if policy.backups_days is None and policy.exports_days is None:
        return {"status": "durées non configurées", "eligible": [], "temporary_exports": [], "token": None, "skipped": []}
    cutoff = current - timedelta(days=policy.backups_days) if policy.backups_days else None
    try:
        with record_lock(registry, INVENTORY):
            records = load_record(registry, INVENTORY)
            eligible, skipped = [], []
            for name, row in sorted(records.items()):
                if row["installation"] != installation and (not state or row["lineage"] != state["lineage"]):
                    continue
                created = datetime.fromisoformat(row["created_at"])
                if cutoff is None or created > cutoff:
                    continue
                if not _matches(Path(name), row["stat"]):
                    skipped.append(name)
                    continue
                eligible.append({"path": name, "kind": row["kind"], "created_at": row["created_at"]})
            exports = _old_named_exports(store, current - timedelta(days=policy.exports_days)) if policy.exports_days else []
            tracked = [(item, records[item["path"]]["stat"]) for item in eligible]
            fingerprint = hashlib.sha256(dump([policy.backups_days, policy.exports_days, tracked, exports]).encode()).hexdigest()
            report = {"status": "aperçu", "eligible": eligible, "token": fingerprint, "skipped": skipped,
                      "temporary_exports": [item for item, _ in exports]}
            if token is None:
                return report
            if not hmac.compare_digest(token, fingerprint):
                return {**report, "status": "aperçu modifié"}
            deleted = []
            for item, stamp in [*tracked, *exports]:
                name = item["path"]
                path = Path(name)
                header = ZIP_HEADER if item["kind"] == "export temporaire hérité" else AGE_HEADER
                if not _matches(path, stamp, header):
                    skipped.append(name)
                    continue
                try:
                    _remove(path)
                except OSError:
                    skipped.append(name)
                    continue
                records.pop(name, None)
                deleted.append(name)
            if deleted:
                save_record(registry, INVENTORY, records)
            return {**report, "status": "traité", "deleted": deleted}
    except (ProviderError, ValueError, TypeError, KeyError, AttributeError):
        raise RegistryError("Le suivi des archives est inaccessible ou illisible. Aucune archive inconnue ne sera retirée.") from None
