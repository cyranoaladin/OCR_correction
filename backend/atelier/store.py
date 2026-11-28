import fcntl
import json
import os
import sqlite3
import stat
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def dump(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def load(data):
    return json.loads(data)


def location():
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return Path(os.environ.get("ATELIER_DATA", base / "atelier-correction")).expanduser().resolve()


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.blobs = self.root / "fichiers"
        self.config = self.root / "configuration"
        self.tmp = self.root / "temporaires"
        self.db = self.root / "atelier.sqlite3"
        self.preflight_fingerprints: dict[str, str] = {}
        for directory in (self.root, self.blobs, self.config, self.tmp):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            directory.chmod(0o700)

    def connect(self):
        conn = sqlite3.connect(self.db, isolation_level=None, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def init(self):
        migrations = sorted((Path(__file__).parent / "migrations").glob("*.sql"))
        with (self.root / "migrations.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            conn = self.connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                initial = conn.execute("PRAGMA user_version").fetchone()[0]
                pending = [(int(path.name.split("_")[0]), path) for path in migrations
                           if int(path.name.split("_")[0]) > initial]
                if initial and pending:
                    self.backup_before_migration(initial, pending[-1][0])
                for version, migration in pending:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        statement = ""
                        for part in migration.read_text().split(";"):
                            if not part and not statement:
                                continue
                            statement += part + ";"
                            if sqlite3.complete_statement(statement):
                                conn.execute(statement)
                                statement = ""
                        if statement.strip():
                            raise sqlite3.OperationalError("Instruction SQL incomplète dans la migration.")
                        conn.execute(f"PRAGMA user_version={version}")
                        conn.commit()
                    except BaseException:
                        conn.rollback()
                        raise
            finally:
                conn.close()
            self.db.chmod(0o600)
            from .purge_registry import ensure_instance
            ensure_instance(self)

    def backup_before_migration(self, version, target):
        from .backup import BackupError, create_backup

        recipient = os.environ.get("ATELIER_BACKUP_RECIPIENT")
        if not recipient:
            identity = self.config / "cle-migrations.age"
            if not identity.exists():
                subprocess.run(["age-keygen", "-o", str(identity)], check=True, timeout=10,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            info = identity.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise BackupError("La clé des migrations doit être un fichier privé appartenant à l’utilisateur.")
            identity.chmod(0o600)
            recipient = subprocess.run(["age-keygen", "-y", str(identity)], check=True, timeout=10,
                                       capture_output=True, text=True).stdout.strip()
        backups = Path(os.environ.get("ATELIER_BACKUPS", self.root / "avant-migrations")).expanduser()
        backups.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        create_backup(self, recipient, backups / f"migration-{version}-vers-{target}-{stamp}.age",
                      kind="avant-migration")

    @contextmanager
    def transaction(self, write=False, *, secure_delete=False):
        conn = self.connect()
        try:
            if secure_delete:
                conn.execute("PRAGMA secure_delete=ON")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


def all_rows(conn, sql, params=()):
    return [dict(row) for row in conn.execute(sql, params)]


def one(conn, sql, params=(), message="Élément introuvable."):
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise HTTPException(404, message)
    return dict(row)


def require_version(row, version):
    if row["version"] != version:
        raise HTTPException(409, {"message": "Une version plus récente existe. Rechargez avant d’enregistrer.",
                                  "current_version": row["version"]})


def audit(conn, kind, entity, data):
    conn.execute("INSERT INTO audit(kind,entity,date,data) VALUES (?,?,?,?)", (kind, entity, now(), dump(data)))
