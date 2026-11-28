"""Publication CAS vérifiable après une interruption du commit métier."""

import fcntl
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .backup import BackupError, _references
from .store import load


INTENT = re.compile(r"\.publication-(?:import-\d+|variant-\d+|reception-\d+|upload-\d+|demo|purge-verify)-[a-z0-9_]{8}")
DIGEST = re.compile(r"[0-9a-f]{64}")
log = logging.getLogger(__name__)


def _open_directory(path):
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _sync_directory(path):
    descriptor = _open_directory(path)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _intent_text(directory):
    return f"atelier-publication-1\n{directory.name}\n"


@contextmanager
def publication(store, operation):
    """Prépare des alias privés non récupérables tant que le producteur est actif."""
    directory, lease = None, None
    try:
        with store.transaction(write=True):
            directory = Path(tempfile.mkdtemp(prefix=f".publication-{operation}-", dir=store.blobs))
            lease = _open_directory(directory)
            fcntl.flock(lease, fcntl.LOCK_EX)
            with (directory / "intent").open("x", encoding="utf-8") as marker:
                marker.write(_intent_text(directory))
                marker.flush()
                os.fsync(marker.fileno())
            (directory / "data").mkdir(mode=0o700)
            _sync_directory(directory)
            _sync_directory(store.blobs)
        yield directory / "data"
    finally:
        if lease is not None:
            try:
                with store.transaction(write=True) as conn:
                    _cleanup(store.blobs, directory, conn)
            except (OSError, BackupError, sqlite3.Error) as error:
                log.warning("Récupération de publication différée (%s, %s)", directory.name, type(error).__name__)
            finally:
                os.close(lease)


def publish(blobs, staged):
    """À appeler dans la transaction d’écriture qui enregistre les références."""
    # Les alias et le marqueur doivent survivre avant même le premier lien public.
    _sync_directory(staged)
    _sync_directory(staged.parent)
    _sync_directory(blobs)
    for source in sorted(staged.iterdir()):
        if not DIGEST.fullmatch(source.name) or not stat.S_ISREG(source.lstat().st_mode):
            raise OSError("Fichier de préparation inattendu.")
        destination = blobs / source.name
        try:
            destination.hardlink_to(source)
        except FileExistsError:
            if not stat.S_ISREG(destination.lstat().st_mode):
                raise OSError("Le stockage contient une entrée non régulière.")
            with destination.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != source.name:
                    raise OSError("L’empreinte du fichier déjà publié a changé.")
    # La base peut maintenant publier des références vers des fichiers complets.
    _sync_directory(blobs)


def _kept_digests(conn):
    digests = _references(conn)
    # Un instantané ou un traitement archivé peut encore nommer une ancienne page.
    for table, column, path in (
        ("copy_revision", "data", "$.pages"),
        ("snapshot", "data", "$.copy.pages"),
        ("snapshot", "data", "$.assessment.reference_sources"),
        ("assessment_revision", "data", "$.reference_sources"),
        ("job", "payload", "$.plan.images"),
    ):
        for record, in conn.execute(f"SELECT item.value FROM {table}, json_each({column}, ?) item WHERE item.type='object'", (path,)):
            page = load(record)
            digests.update(value for key in ("digest", "thumbnail", "original_digest", "container_digest")
                           if isinstance(value := page.get(key), str) and DIGEST.fullmatch(value))
    digests.update(row[0] for row in conn.execute(
        "SELECT json_extract(payload,'$.digest') FROM job WHERE kind='image_variant'"))
    return digests


def _same_file(source, destination):
    try:
        a, b = source.lstat(), destination.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(a.st_mode) and stat.S_ISREG(b.st_mode) and os.path.samestat(a, b)


def _cleanup(blobs, directory, conn):
    marker = directory / "intent"
    if not INTENT.fullmatch(directory.name) or marker.is_symlink() or not marker.is_file():
        return
    with marker.open(encoding="utf-8", errors="replace") as stream:
        if stream.read(256) != _intent_text(directory):
            return
    staged = directory / "data"
    if staged.is_symlink():
        return
    if staged.is_dir():
        owned = {item.name for item in staged.iterdir() if DIGEST.fullmatch(item.name)
                 and _same_file(item, blobs / item.name)}
        if owned:
            for digest in owned - _kept_digests(conn):
                (blobs / digest).unlink(missing_ok=True)
            # Un crash ici laisse les alias intacts pour une seconde récupération.
            _sync_directory(blobs)
        shutil.rmtree(staged)
    marker.unlink()
    directory.rmdir()
    _sync_directory(blobs)


def recover_publications(store):
    """Récupère les opérations abandonnées, avec la même exclusion que les producteurs."""
    for directory in store.blobs.iterdir():
        if not INTENT.fullmatch(directory.name) or directory.is_symlink() or not directory.is_dir():
            continue
        try:
            with store.transaction(write=True) as conn:
                lease = _open_directory(directory)
                try:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    _cleanup(store.blobs, directory, conn)
                finally:
                    os.close(lease)
        except (BlockingIOError, FileNotFoundError):
            continue
        except (OSError, BackupError, sqlite3.Error) as error:
            log.warning("Récupération de publication différée (%s, %s)", directory.name, type(error).__name__)
