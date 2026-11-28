"""Verrous, chaîne et écritures durables du circuit enseignant."""

import fcntl
import hashlib
import hmac
import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

ZERO = "0" * 64
SANS_VERSION = object()


class Refus(Exception):
    """Étape refusée : l'ordre du circuit, le format ou l'intégrité n'est pas respecté."""


class Alteration(Refus):
    """Les données ne correspondent plus à une trace d’intégrité attendue."""


class EcriturePerimee(Refus):
    """Le fichier ne correspond plus à la version relue avant l’écriture."""

def canon(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def octets_canoniques(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")

def empreinte(obj):
    return hashlib.sha256(canon(obj).encode("utf-8")).hexdigest()

def empreinte_fichier(chemin):
    return hashlib.sha256(Path(chemin).read_bytes()).hexdigest()

def synchroniser_dossier(chemin):
    descripteur = os.open(chemin, os.O_DIRECTORY)
    try:
        os.fsync(descripteur)
    finally:
        os.close(descripteur)


def ecriture_atomique(chemin, octets, *, version_attendue=SANS_VERSION, synchroniser=True):
    """Écrire dans le même dossier, avec création exclusive ou comparaison facultative."""
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporaire = None
    try:
        with NamedTemporaryFile(dir=chemin.parent, delete=False) as flux:
            temporaire = Path(flux.name)
            flux.write(octets)
            flux.flush()
            os.fsync(flux.fileno())
        if version_attendue is None:
            os.link(temporaire, chemin)
        else:
            if version_attendue is not SANS_VERSION:
                try:
                    actuel = chemin.read_bytes()
                except FileNotFoundError:
                    actuel = None
                if actuel != version_attendue:
                    raise EcriturePerimee("Le fichier a été modifié depuis sa lecture.")
            os.replace(temporaire, chemin)
        if synchroniser:
            synchroniser_dossier(chemin.parent)
    finally:
        if temporaire is not None:
            temporaire.unlink(missing_ok=True)


def lire_fichier_prive(chemin, maximum):
    try:
        if chemin != chemin.resolve():
            raise Refus("Le dossier de vérification contient un lien symbolique.")
        descripteur = os.open(chemin, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descripteur, "rb") as flux:
            avant = os.fstat(flux.fileno())
            if not stat.S_ISREG(avant.st_mode) or avant.st_size > maximum:
                raise ValueError
            octets = flux.read(maximum + 1)
            apres = os.fstat(flux.fileno())
        if len(octets) != avant.st_size or avant.st_mtime_ns != apres.st_mtime_ns:
            raise ValueError
        return octets
    except (OSError, ValueError, RuntimeError):
        raise Refus("Une pièce du dossier de vérification manque, est illisible ou dépasse sa taille autorisée.") from None


class JournalCircuit:
    ecriture_atomique = staticmethod(ecriture_atomique)

    @contextmanager
    def _verrou(self):
        self.dossier.mkdir(parents=True, exist_ok=True)
        with open(self.dossier / ".verrou", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self._etat_verrou.detenu = True
            try:
                yield
            finally:
                self._etat_verrou.detenu = False
                fcntl.flock(f, fcntl.LOCK_UN)

    @contextmanager
    def _verrou_lecture(self):
        """Les lecteurs partagent le verrou existant sans créer de fichier."""
        if getattr(self._etat_verrou, "detenu", False):
            yield
            return
        try:
            f = (self.dossier / ".verrou").open("rb")
        except FileNotFoundError:
            yield
            return
        with f:
            fcntl.flock(f, fcntl.LOCK_SH)
            self._etat_verrou.detenu = True
            try:
                yield
            finally:
                self._etat_verrou.detenu = False

    def _lire_journal(self):
        try:
            if self.journal.is_symlink():
                raise Alteration("journal du circuit altéré : fichier redirigé")
            brut = self.journal.read_bytes()
        except FileNotFoundError:
            return [], b""
        except OSError as erreur:
            raise Refus("journal du circuit altéré : lecture impossible") from erreur
        complet = brut[:brut.rfind(b"\n") + 1]
        try:
            entrees = []
            for numero, ligne in enumerate(complet.decode("utf-8").split("\n"), 1):
                if not ligne.strip():
                    continue
                entree = json.loads(ligne)
                if not isinstance(entree, dict):
                    raise Alteration(f"journal du circuit altéré : entrée illisible à la ligne {numero}")
                entrees.append(entree)
            return entrees, complet
        except (ValueError, RecursionError) as e:
            raise Alteration("journal du circuit altéré : contenu illisible") from e

    def _entrees(self):
        with self._verrou_lecture():
            entrees, _ = self._lire_journal()
            if self.ancrage is not None or any("signature" in e for e in entrees):
                erreurs = self._verifier_protection(entrees)
                if erreurs:
                    raise Alteration("journal du circuit altéré : " + "; ".join(erreurs))
            return entrees

    def initialiser_ancre(self):
        """Figer l’historique antérieur lors du premier accès par le poste Atelier."""
        if self.ancrage is None or self.ancrage.lire() is not None:
            return
        with self._verrou():
            if self.ancrage.lire() is None:
                entrees, _ = self._lire_journal()
                erreurs = self._verifier_entrees(entrees, None)
                if erreurs:
                    raise Alteration("journal du circuit altéré : " + "; ".join(erreurs))
                self.ancrage.initialiser(entrees)

    def lecture_coherente(self):
        """Conserver un même état des décisions pendant une lecture de plusieurs copies."""
        return self._verrou_lecture()

    def exiger_journal_valide(self):
        """Refuser l’opération si la chaîne ou son ancre a changé."""
        self._journal_verifie()

    def _signature_journal(self, donnees, cle):
        domaine = ["circuit-journal-v1", self.identite["evaluation_id"], donnees]
        return hmac.digest(cle, canon(domaine).encode("utf-8"), "sha256").hex()

    def _inscrire(self, evenement, copie, donnees, question=None, *, conserver=False, atomique=False):
        """À appeler sous le verrou."""
        entrees, complet = self._lire_journal()
        etat = self.ancrage.lire() if self.ancrage is not None else None
        erreurs = self._verifier_entrees(entrees, etat)
        if self.ancrage is not None and etat is None:
            erreurs.append("ancre du journal absente")
        if erreurs:
            raise Alteration("journal du circuit altéré : " + "; ".join(erreurs))
        entree = {"n": len(entrees), "horodatage": self.horloge().isoformat(timespec="microseconds"), "evenement": evenement,
                  "copie": copie, "empreinte": empreinte(donnees), "precedent": entrees[-1]["sha256"] if entrees else ZERO}
        if question is not None:
            entree["question"] = question
        if conserver:
            entree["donnees"] = donnees
        if etat is None:
            entree["sha256"] = empreinte(entree)
        else:
            entree["signature"] = 1
            entree["sha256"] = self._signature_journal(entree, etat["cle"])
            self.ancrage.preparer(entrees, entree)
        ligne = (canon(entree) + "\n").encode("utf-8")
        if atomique:
            ecriture_atomique(self.journal, complet + ligne)
        else:
            with self.journal.open("ab") as f:
                f.truncate(len(complet))
                f.write(ligne)
                f.flush()
                os.fsync(f.fileno())
            synchroniser_dossier(self.journal.parent)
        if self.ancrage is not None:
            self.ancrage.confirmer(entree)
        return entree

    def verifier_chaine_journal(self, entrees=None):
        try:
            with self._verrou_lecture():
                if entrees is None:
                    entrees, _ = self._lire_journal()
                return self._verifier_protection(entrees)
        except Refus as e:
            return [str(e)]

    def _verifier_protection(self, entrees):
        etat = self.ancrage.lire() if self.ancrage is not None else None
        if self.ancrage is not None and etat is None:
            return ["ancre du journal absente"]
        return self._verifier_entrees(entrees, etat)

    def _verifier_entrees(self, entrees, etat):
        erreurs, precedent = [], ZERO
        for i, e in enumerate(entrees):
            contenu = {k: v for k, v in e.items() if k != "sha256"}
            protegee = etat is not None and i >= etat["anciennes"]
            if protegee:
                attendu = self._signature_journal(contenu, etat["cle"])
                version_valide = type(e.get("signature")) is int and e["signature"] == 1
            else:
                attendu = empreinte(contenu)
                version_valide = "signature" not in e
            digest = e.get("sha256")
            signee = isinstance(digest, str) and digest.isascii() and hmac.compare_digest(digest, attendu)
            if e.get("n") != i or e.get("precedent") != precedent or not version_valide or not signee:
                erreurs.append(f"ligne {i + 1} : chaîne rompue")
            precedent = e.get("sha256")
        if etat is not None:
            n = etat["n"]
            if len(entrees) < n:
                erreurs.append("journal tronqué par rapport à l’ancre")
            elif (entrees[n - 1].get("sha256") if n else ZERO) != etat["empreinte"]:
                erreurs.append("le journal diffère de son ancre")
            elif len(entrees) > n and (len(entrees) != n + 1 or entrees[-1].get("sha256") != etat["intention"]):
                erreurs.append("le journal contient une suite sans ancre")
        return erreurs

    def preuve_journal(self):
        with self._verrou_lecture():
            return self._preuve_journal(self._journal_verifie())

    def _preuve_journal(self, entrees):
        if self.ancrage is None or not entrees:
            return None
        return {"n": len(entrees), "empreinte": entrees[-1]["sha256"][:8]}

    def _fichiers_sans_trace(self, entrees, copie=None):
        erreurs = []
        attestations = {(e["copie"], e["evenement"]) for e in entrees
                        if isinstance(e.get("copie"), str) and isinstance(e.get("evenement"), str)}
        for sous, evt in (("confrontation", "verification_ia"), ("arbitrages", "arbitrage")):
            d = self.dossier / sous
            fichiers = [self._fichier(sous, copie)] if copie is not None else sorted(d.glob("*.json"))
            for f in fichiers:
                if (f.exists() or f.is_symlink()) and (f.stem, evt) not in attestations:
                    erreurs.append(f"{sous}/{f.name} sans trace au journal")
        return erreurs

    def verifier_journal(self, entrees=None, *, copie=None):
        with self._verrou_lecture():
            try:
                if entrees is None:
                    entrees, _ = self._lire_journal()
                erreurs = self._verifier_protection(entrees)
            except Refus as erreur:
                return [str(erreur)]
            return erreurs or self._fichiers_sans_trace(entrees, copie)

    def _journal_verifie(self, copie=None, *, reparer=False):
        with self._verrou_lecture():
            entrees, _ = self._lire_journal()
            erreurs = self._verifier_protection(entrees)
        if erreurs:
            raise Alteration("journal du circuit altéré : " + "; ".join(erreurs))
        if copie is not None and (orphelins := self._fichiers_sans_trace(entrees, copie)):
            raise Alteration("; ".join(orphelins))
        if reparer:
            self._reconcilier(copie, entrees)
        return entrees

    def _evenements(self, copie, *evenements, entrees=None):
        if entrees is None:
            entrees = self._entrees()
        return [e for e in entrees if e.get("copie") == copie and e.get("evenement") in evenements]
