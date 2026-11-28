"""Durable suppression watermark kept outside the data archive."""

from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import uuid

from .provider_storage import ProviderError, load_record, record_lock, save_record
from .store import dump

STORE_KEY = "privacy.lineage"
RECORD_NAME = "suppressions.json"
LINEAGE_ID = re.compile(r"[0-9a-f]{32}")
BLOB_ID = re.compile(r"[0-9a-f]{64}")


class RegistryError(RuntimeError):
    """A local registry cannot safely validate publication of a data set."""


def registry_location(root):
    return Path(os.environ.get("ATELIER_PURGE_REGISTRY", Path(root).resolve().parent / ".atelier-registre-purge")).expanduser()


@contextmanager
def registry_lock(path):
    try:
        with record_lock(path, RECORD_NAME):
            data = load_record(path, RECORD_NAME)
            if any(not LINEAGE_ID.fullmatch(key) or not _valid_record(record)
                   for key, record in data.items()):
                raise RegistryError("Le registre des suppressions est illisible. Restaurez sa copie protégée.")
            yield data
    except ProviderError:
        raise RegistryError("Le registre des suppressions est inaccessible ou sans protection appropriée.") from None


def _valid_record(record):
    if not isinstance(record, dict) or type(record.get("epoch")) is not int or record["epoch"] < 0:
        return False
    pending = record.get("pending")
    if pending is None:
        return True
    return (isinstance(pending, dict) and type(pending.get("epoch")) is int
            and pending["epoch"] == record["epoch"] + 1
            and isinstance(pending.get("root"), str) and BLOB_ID.fullmatch(pending["root"])
            and isinstance(pending.get("blobs"), list)
            and all(isinstance(blob, str) and BLOB_ID.fullmatch(blob) for blob in pending["blobs"]))


def _save(path, data):
    try:
        save_record(path, RECORD_NAME, data)
    except ProviderError:
        raise RegistryError("Impossible d’enregistrer durablement le registre des suppressions.") from None


def read_state(conn):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (STORE_KEY,)).fetchone()
    if row is None:
        return None
    from .store import load
    try:
        state = load(row[0])
        if (not isinstance(state, dict) or not isinstance(state.get("lineage"), str)
                or not LINEAGE_ID.fullmatch(state["lineage"])
                or type(state.get("epoch")) is not int or state["epoch"] < 0):
            raise ValueError
    except (ValueError, RecursionError):
        raise RegistryError("La référence au registre des suppressions est illisible.") from None
    return state


def _write_state(conn, state):
    conn.execute("""INSERT INTO settings(key,value) VALUES (?,?)
          ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (STORE_KEY, dump(state)))


def _root_signature(store):
    info = store.db.stat()
    return hashlib.sha256(f"{store.root.resolve()}:{info.st_dev}:{info.st_ino}".encode()).hexdigest()


def validate_snapshot(state, records, *, legacy_reviewed=False):
    if state is None:
        if any(item["epoch"] or item.get("pending") for item in records.values()):
            raise RegistryError("Archive sans référence au registre. Une suppression enregistrée empêche cette restauration.")
        if not legacy_reviewed:
            raise RegistryError("Archive antérieure au registre. Examinez le registre et confirmez avec --legacy-reviewed.")
        return
    item = records.get(state["lineage"])
    if item is None:
        raise RegistryError("Le registre d’origine est absent. Fournissez sa copie protégée via ATELIER_PURGE_REGISTRY.")
    expected = item["pending"]["epoch"] if item.get("pending") else item["epoch"]
    if state["epoch"] < expected:
        raise RegistryError("Cette archive précède une suppression enregistrée et ne peut pas être remise en service.")
    if state["epoch"] > expected:
        raise RegistryError("Le registre des suppressions est plus ancien que la base. Récupérez sa version actuelle.")


def ensure_instance(store):
    path = registry_location(store.root)
    if path.resolve().is_relative_to(store.root.resolve()):
        raise RegistryError("Placez le registre des suppressions hors du dossier de données actif.")
    with registry_lock(path) as records:
        with store.transaction(write=True) as conn:
            state = read_state(conn)
            if not state:
                lineage = uuid.uuid4().hex
                state = {"lineage": lineage, "epoch": 0}
                records[lineage] = {"epoch": 0}
                _save(path, records)
                _write_state(conn, state)
                return
        item = records.get(state["lineage"], {})
        pending = item.get("pending")
        if pending and pending["root"] == _root_signature(store):
            if state["epoch"] == pending["epoch"]:
                finish_cleanup(store, path, records, state)
                return
            if state["epoch"] == item["epoch"]:
                item.pop("pending")
                _save(path, records)
        validate_snapshot(state, records)


def stage_purge(store, conn, path, records, blobs):
    state = read_state(conn)
    validate_snapshot(state, records)
    if not state or records[state["lineage"]].get("pending"):
        raise RegistryError("Terminez le nettoyage précédent en redémarrant l’Atelier.")
    from .assessment_zip import invalidate_assessment_zips
    invalidate_assessment_zips(store, conn)
    target = {**state, "epoch": state["epoch"] + 1}
    records[state["lineage"]]["pending"] = {
        "epoch": target["epoch"], "root": _root_signature(store), "blobs": sorted(blobs),
    }
    # Restore must fail closed if power is lost between these two writes.
    _save(path, records)
    _write_state(conn, target)
    return target


def finish_cleanup(store, path, records, state):
    from .backup import BackupError, _references, _sync_directory

    pending = records[state["lineage"]]["pending"]
    try:
        with store.transaction(write=True) as conn:
            referenced = _references(conn)
            if conn.execute("""SELECT 1 FROM job WHERE kind IN ('import','image_variant')
                           AND state IN ('running','pausing','cancelling') LIMIT 1""").fetchone():
                return False
            for digest in set(pending["blobs"]) - referenced:
                (store.blobs / digest).unlink(missing_ok=True)
            _sync_directory(store.blobs)
        with closing(store.connect()) as conn:
            busy, *_ = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy:
            return False
        records[state["lineage"]] = {"epoch": state["epoch"]}
        _save(path, records)
        return True
    except (OSError, sqlite3.Error, BackupError, RegistryError):
        return False
