"""Private, atomic provider records outside the application data store."""

import fcntl
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

INITIAL_REVISION = "0" * 32


class ProviderError(RuntimeError):
    def __init__(self, code, message, *, retry_after=None, usage=None, consumption_unknown=False,
                 remote_code=None, request_id=None, http_status=None, remote_param=None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after
        self.usage = usage
        self.consumption_unknown = consumption_unknown
        self.remote_code = remote_code
        self.request_id = request_id
        self.http_status = http_status
        self.remote_param = remote_param
        self.details = {}


def require_revision(expected, current):
    if expected is not None and expected != current:
        conflict = ProviderError("conflict", "La connexion a changé. Vérifiez la configuration actuelle avant de poursuivre.")
        conflict.details["current_revision"] = current
        raise conflict


def private_directory(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ProviderError("auth", "Répertoire de configuration sans protection appropriée.")
    if stat.S_IMODE(info.st_mode) != 0o700:
        root.chmod(0o700)


def _open_private(path: Path, flags: int):
    return os.open(path, flags | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)


def load_record(root: Path, name: str) -> dict:
    if not root.exists():
        return {}
    try:
        private_directory(root)
        with os.fdopen(_open_private(root / name, os.O_RDONLY), encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ProviderError("auth", "Le fichier de configuration doit être privé (0600).")
            try:
                record = json.load(stream)
            except ValueError:
                raise ProviderError("auth", "Configuration de connexion illisible.") from None
            if not isinstance(record, dict):
                raise ProviderError("auth", "Configuration de connexion invalide.")
            return record
    except FileNotFoundError:
        return {}
    except OSError:
        raise ProviderError("auth", "Impossible de lire la configuration privée.") from None


def save_record(root: Path, name: str, value: dict):
    private_directory(root)
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=".atelier-", dir=root)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, root / name)
        directory = os.open(root, os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError:
        raise ProviderError("auth", "Impossible de sauvegarder la configuration privée.") from None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


@contextmanager
def record_lock(root: Path, name: str):
    private_directory(root)
    with os.fdopen(_open_private(root / (name + ".lock"), os.O_CREAT | os.O_RDWR)) as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
