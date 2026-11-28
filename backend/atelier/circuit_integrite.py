"""Coffre local et ancrage durable des journaux du poste enseignant."""

from contextlib import closing, contextmanager
import os
import sqlite3
import stat
from tempfile import NamedTemporaryFile

from .circuit_runtime import charger_module
from .store import now

FICHIER_INTEGRITE = "circuit-integrite.sqlite3"
ZERO = "0" * 64
SCHEMA = """
CREATE TABLE secret (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    cle BLOB NOT NULL CHECK(length(cle) = 32)
);
CREATE TABLE ancre (
    assessment_id INTEGER PRIMARY KEY CHECK(assessment_id > 0),
    evaluation_id TEXT NOT NULL UNIQUE,
    n INTEGER NOT NULL CHECK(n >= 0),
    empreinte TEXT NOT NULL CHECK(length(empreinte) = 64),
    anciennes INTEGER NOT NULL CHECK(anciennes >= 0 AND anciennes <= n),
    intention TEXT CHECK(intention IS NULL OR length(intention) = 64),
    date TEXT NOT NULL
);
PRAGMA user_version=1;
"""


def refus(message):
    return charger_module("modele").Refus(message)


def sync_dossier(dossier):
    fd = os.open(dossier, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ouvrir(fichier):
    try:
        info = fichier.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise refus("Le coffre d’intégrité du journal doit être un fichier privé.")
    conn = sqlite3.connect(fichier.resolve().as_uri() + "?mode=rw", uri=True, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA synchronous=FULL")
        if conn.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise refus("La version du coffre d’intégrité du journal est inconnue.")
        return conn
    except BaseException:
        conn.close()
        raise


def creer(fichier):
    if fichier.exists() or fichier.is_symlink():
        return
    with NamedTemporaryFile(prefix=".integrite-circuit-", dir=fichier.parent) as temporaire:
        with closing(sqlite3.connect(temporaire.name)) as conn, conn:
            conn.executescript(SCHEMA)
            conn.execute("INSERT INTO secret VALUES (1,?)", (os.urandom(32),))
        os.fsync(temporaire.fileno())
        try:
            os.link(temporaire.name, fichier)
        except FileExistsError:
            pass
        sync_dossier(fichier.parent)


def cle_locale(conn):
    ligne = conn.execute("SELECT cle FROM secret WHERE id=1").fetchone()
    if ligne is None or not isinstance(ligne["cle"], bytes) or len(ligne["cle"]) != 32:
        raise refus("La clé d’intégrité du journal est indisponible.")
    return ligne["cle"]


def sommet(entrees):
    return len(entrees), entrees[-1]["sha256"] if entrees else ZERO


class AncrageCircuit:
    def __init__(self, configuration, assessment_id, evaluation_id):
        self.fichier = configuration / FICHIER_INTEGRITE
        self.assessment_id = assessment_id
        self.evaluation_id = evaluation_id

    @contextmanager
    def _transaction(self, *, write=False, initialiser=False):
        try:
            if initialiser:
                creer(self.fichier)
            conn = ouvrir(self.fichier)
            if conn is None:
                if write:
                    raise refus("Le coffre d’intégrité du journal est indisponible.")
                yield None
                return
            with closing(conn), conn:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn
        except (OSError, sqlite3.Error) as erreur:
            raise refus("Le coffre d’intégrité du journal est illisible ou indisponible.") from erreur

    def _etat(self, conn):
        ligne = conn.execute("SELECT * FROM ancre WHERE assessment_id=?", (self.assessment_id,)).fetchone()
        if ligne is None:
            return None
        if ligne["evaluation_id"] != self.evaluation_id:
            raise refus("L’ancre du journal appartient à une autre évaluation.")
        return dict(ligne)

    def lire(self):
        with self._transaction() as conn:
            if conn is None:
                return None
            etat = self._etat(conn)
            return {**etat, "cle": cle_locale(conn)} if etat is not None else None

    def initialiser(self, entrees):
        n, digest = sommet(entrees)
        with self._transaction(write=True, initialiser=True) as conn:
            cle_locale(conn)
            if self._etat(conn) is None:
                conn.execute("INSERT INTO ancre VALUES (?,?,?,?,?,NULL,?)",
                             (self.assessment_id, self.evaluation_id, n, digest, n, now()))

    def preparer(self, entrees, entree):
        n, digest = sommet(entrees)
        with self._transaction(write=True) as conn:
            etat = self._etat(conn)
            if etat is None or ((n, digest) != (etat["n"], etat["empreinte"])
                                and (n, digest) != (etat["n"] + 1, etat["intention"])):
                raise refus("Le journal a changé avant l’enregistrement de son ancre.")
            conn.execute("UPDATE ancre SET n=?,empreinte=?,intention=?,date=? WHERE assessment_id=?",
                         (n, digest, entree["sha256"], now(), self.assessment_id))

    def confirmer(self, entree):
        with self._transaction(write=True) as conn:
            etat = self._etat(conn)
            if etat is None or etat["n"] != entree["n"] or etat["intention"] != entree["sha256"]:
                raise refus("L’intention d’ancrage ne correspond plus au journal.")
            conn.execute("UPDATE ancre SET n=?,empreinte=?,intention=NULL,date=? WHERE assessment_id=?",
                         (entree["n"] + 1, entree["sha256"], now(), self.assessment_id))


def sauvegarder_coffre(configuration, destination):
    source = ouvrir(configuration / FICHIER_INTEGRITE)
    if source is None:
        return False
    with closing(source), closing(sqlite3.connect(destination)) as cible:
        cle_locale(source)
        source.backup(cible)
    destination.chmod(0o600)
    return True


def identites_coffre(fichier):
    source = ouvrir(fichier)
    if source is None:
        return {}
    with closing(source):
        if source.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise refus("Le coffre d’intégrité du journal est endommagé.")
        cle_locale(source)
        return {row["assessment_id"]: row["evaluation_id"]
                for row in source.execute("SELECT assessment_id,evaluation_id FROM ancre")}
