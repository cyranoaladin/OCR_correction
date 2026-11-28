"""Circuit de correction « enseignant d'abord ».

1. Le professeur saisit les points de chaque question, puis verrouille la copie.
2. L'IA corrige la copie de son côté. Les points du professeur ne lui sont pas transmis : ils sont rangés dans
   `prive/`, que les agents ne lisent pas. Une correction IA dont le fichier est antérieur au verrouillage, ou qui
   porte sur une autre copie, est refusée.
3. La confrontation compare les deux, question par question. Quand l'IA trouve plus, une hausse est proposée
   au professeur, qui l'accepte ou la refuse. Quand l'IA trouve moins, c'est seulement signalé : les points
   du professeur restent.
4. La note finale vaut les points du professeur plus les hausses acceptées. Elle n'est jamais inférieure à la
   note du professeur.
5. Le professeur valide le bilan rédigé à partir de cette note.

Chaque étape est inscrite dans `prive/circuit/journal.jsonl`, chaîné par empreintes SHA-256. La saisie, la
confrontation, les arbitrages et le bilan sont relus contre leur empreinte au journal : un fichier retouché est
refusé. Le poste Atelier ancre le journal et signe ses nouvelles entrées avec une clé locale. Les anciens
journaux et les dossiers autonomes utilisent leur chaîne SHA-256.
"""
import hashlib
import hmac
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from threading import local

from bilan import BilanCircuit
from harmonisation import HarmonisationCircuit, motif_decision
from journal import (Alteration, JournalCircuit, Refus, ZERO, canon, ecriture_atomique, empreinte, empreinte_fichier,
                     lire_fichier_prive, octets_canoniques, synchroniser_dossier)


COPIE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
DOSSIER_RECEPTIONS_IA = "verifications"
LIMITE_RECEPTION_IA = 2_000_000


class BrouillonPerime(Refus):
    """La version du brouillon a changé depuis l’ouverture du formulaire."""


def lire_json(chemin):
    try:
        return json.loads(Path(chemin).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Refus(f"fichier illisible ou altéré : {Path(chemin).name}")


def ecrire_json(chemin, obj):
    """Écriture atomique : un arrêt en cours d'écriture ne laisse jamais un fichier tronqué."""
    ecriture_atomique(chemin, json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8"))


class Circuit(JournalCircuit, HarmonisationCircuit, BilanCircuit):
    def __init__(self, base, horloge=None, *, ancrage=None):
        from initialiser import lire_identite

        self.base = Path(base)
        self.identite = lire_identite(self.base)
        self.bareme = lire_json(self.base / "00_references" / "bareme_valide.json")
        self.dossier = self.base / "prive" / "circuit"   # jamais lu par les agents IA
        self.journal = self.dossier / "journal.jsonl"
        self.horloge = horloge or (lambda: datetime.now(timezone.utc))
        self.ancrage = ancrage
        self._etat_verrou = local()
        self.questions = {q["id"]: q["max_unites"] for q in self.bareme["questions"]}
        self.criteres = {c["id"]: (c["max_unites"], q["id"]) for q in self.bareme["questions"] for c in q["criteres"]}
        self.credits_criteres = {c["id"]: c["valeurs_unites"] for q in self.bareme["questions"]
                                 for c in q["criteres"] if "valeurs_unites" in c}
        self.max_unites = sum(self.questions.values())


    # --- 1. Saisie du professeur ---
    def _copie(self, copie):
        if not isinstance(copie, str) or not COPIE.fullmatch(copie):
            raise Refus("identifiant de copie invalide")
        return copie

    def _fichier(self, sous, copie):
        return self.dossier / sous / f"{self._copie(copie)}.json"

    def est_verrouillee(self, copie):
        return bool(self._evenements(self._copie(copie), "verrouillage"))

    def _controler_points_saisie(self, points):
        if not isinstance(points, dict) or set(points) - set(self.questions):
            raise Refus("question inconnue")
        for q, u in points.items():
            if not isinstance(u, int) or isinstance(u, bool) or not 0 <= u <= self.questions[q]:
                raise Refus(f"{q} : points hors barème")

    def _controler_champs_a_corriger(self, champs):
        if (not isinstance(champs, dict) or set(champs) - self.questions.keys()
                or any(not isinstance(brut, str) for brut in champs.values())):
            raise Refus("Champs de notation à corriger invalides.")

    def enregistrer_saisie(self, copie, points, commentaires, *, revision_attendue=None, a_corriger=None):
        self._copie(copie)
        self._controler_points_saisie(points)
        a_corriger = {} if a_corriger is None else a_corriger
        self._controler_champs_a_corriger(a_corriger)
        commentaires = {q: str(t).strip() for q, t in (commentaires or {}).items() if q in self.questions and str(t).strip()}
        with self._verrou():
            self._journal_verifie(copie)
            if self.est_verrouillee(copie):
                raise Refus("saisie verrouillée")
            courant = self.saisie(copie)
            if revision_attendue is not None and revision_attendue != empreinte(courant):
                raise BrouillonPerime("Le brouillon a changé dans un autre onglet. Relisez la version enregistrée avant de reprendre.")
            retenus = {q: u for q, u in (courant or {}).get("points", {}).items() if q in a_corriger}
            d = {"copie": copie, "points": points, "commentaires": commentaires,
                 "enregistree_le": self.horloge().isoformat(timespec="microseconds")}
            if a_corriger:
                d["points"] = {**retenus, **points}
                d["a_corriger"] = a_corriger
            ecrire_json(self._fichier("saisie", copie), d)
        return d

    def saisie(self, copie):
        f = self._fichier("saisie", copie)
        if not f.exists():
            if self.est_verrouillee(copie):
                raise Refus("saisie verrouillée introuvable")
            return None
        d = lire_json(f)
        if not isinstance(d, dict) or d.get("copie") != copie or not isinstance(d.get("commentaires"), dict):
            raise Refus("saisie illisible ou associée à une autre copie")
        verrous = self._evenements(copie, "verrouillage")
        if verrous and verrous[-1]["empreinte"] != empreinte({"points": d.get("points"), "commentaires": d.get("commentaires")}):
            raise Alteration("saisie modifiée après son verrouillage")
        self._controler_points_saisie(d.get("points"))
        self._controler_champs_a_corriger(d.get("a_corriger", {}))
        return d

    def revision_saisie(self, copie):
        saisie = self.saisie(copie)
        return empreinte(saisie) if saisie is not None else None

    def verrouiller(self, copie, revision_attendue=None):
        with self._verrou():
            entrees = self._journal_verifie(copie)
            d = self.saisie(copie)
            if revision_attendue is not None and revision_attendue != empreinte(d):
                raise Refus("La saisie a été modifiée depuis la relecture. Vérifiez le dernier brouillon.")
            if d is None or d.get("a_corriger") or set(d["points"]) != set(self.questions):
                raise Refus("saisie incomplète : chaque question doit avoir ses points")
            verrous = self._evenements(copie, "verrouillage", entrees=entrees)
            if verrous:
                return verrous[-1]
            return self._inscrire("verrouillage", copie, {"points": d["points"], "commentaires": d["commentaires"]})

    # --- 2 et 3. Vérification par l'IA et confrontation ---
    def _fiche_pour_verrou(self, copie, verrou, *, entrees=None):
        evaluation_id = self.identite["evaluation_id"]
        portee = {"evaluation_id": evaluation_id, "copie": copie, "verrouillage": verrou["sha256"],
                  "bareme": empreinte(self.bareme)}
        mises_a_l_ecart = self._evenements(copie, "annulation_confrontation", entrees=entrees)
        if mises_a_l_ecart:
            portee["annulation"] = mises_a_l_ecart[-1]["sha256"]
        reference = empreinte(portee)
        return {"evaluation_id": evaluation_id, "copie": copie, "reference_verification": reference}

    def fiche_verification(self, copie):
        """Les seules références à transmettre pour la vérification à l’aveugle."""
        copie = self._copie(copie)
        if self.identite is None:
            raise Refus("l’évaluation n’a pas d’identité de circuit")
        with self._verrou_lecture():
            entrees = self._journal_verifie(copie)
            if self.verification_abandonnee(copie, entrees=entrees):
                raise Refus("Cette copie a été terminée sans vérification IA.")
            verrous = self._evenements(copie, "verrouillage", entrees=entrees)
            if not verrous:
                raise Refus("verrouillez les points avant de préparer la fiche de vérification")
            self.saisie(copie)
            return self._fiche_pour_verrou(copie, verrous[-1], entrees=entrees)

    def _fichier_ia(self, copie):
        return self.base / "03_corrections" / self._copie(copie) / "decisions_finales.json"

    @staticmethod
    def chemin_reception_ia(base, job_id):
        return base / "prive" / "circuit" / DOSSIER_RECEPTIONS_IA / f"{job_id}.json"

    def _fiche_pour_depot(self, copie):
        entrees = self._journal_verifie()
        if self.verification_abandonnee(copie, entrees=entrees):
            raise Refus("Cette copie a été terminée sans vérification IA.")
        verrous = self._evenements(copie, "verrouillage", entrees=entrees)
        if not verrous or self.saisie(copie) is None:
            raise Refus("Le verrouillage de cette copie a changé.")
        return self._fiche_pour_verrou(copie, verrous[-1], entrees=entrees)

    def lire_reception_ia(self, copie, job_id, portee, *, limite):
        """Relire une réponse authentifiée sans modifier le journal."""
        with self._verrou_lecture():
            reponse, _ = self._lire_reception_ia(self._copie(copie), job_id, portee, limite)
            return reponse

    def _enveloppe_reception_ia(self, copie, job_id, portee, reponse, *, reference=None):
        enveloppe = {"job_id": job_id, "scope": portee, "response": reponse}
        etat = self.ancrage.lire() if self.ancrage is not None else None
        if etat is not None:
            if reference is not None:
                enveloppe.update(copie=copie, reference_verification=reference)
            domaine = ["circuit-reception-ia-v1", self.identite["evaluation_id"], copie, enveloppe]
            enveloppe["hmac_v1"] = hmac.digest(etat["cle"], octets_canoniques(domaine), "sha256").hex()
        return enveloppe

    def _reception_ia_authentifiee(self, copie, sauvegarde, brut):
        attendue = self._enveloppe_reception_ia(
            copie, sauvegarde["job_id"], sauvegarde["scope"], sauvegarde["response"],
            reference=sauvegarde.get("reference_verification"),
        )
        return "hmac_v1" in attendue and hmac.compare_digest(brut, octets_canoniques(attendue))

    def _lire_reception_ia(self, copie, job_id, portee, limite):
        brut = lire_fichier_prive(self.chemin_reception_ia(self.base, job_id), limite)
        try:
            entrees = self._journal_verifie()
        except Refus:
            raise Refus("Le journal du circuit est incohérent.") from None
        attestation = {"job_id": job_id, "empreinte_reponse": hashlib.sha256(brut).hexdigest()}
        receptions = self._evenements(copie, "reception_verification_ia", entrees=entrees)
        preuves_du_job = [preuve for acte in receptions if isinstance(preuve := acte.get("donnees"), dict)
                          and preuve.get("job_id") == job_id]
        if preuves_du_job and attestation not in preuves_du_job:
            raise Refus("L’empreinte de la réponse conservée ne correspond pas au journal.")
        try:
            sauvegarde = json.loads(brut)
            if (sauvegarde["job_id"] != job_id or sauvegarde["scope"] != portee
                    or not isinstance(sauvegarde["response"], dict)):
                raise ValueError
            reponse = sauvegarde["response"]
            if preuves_du_job:
                return reponse, None
            # Une panne peut laisser l’enveloppe durable sans son événement. Seule
            # la clé locale peut certifier les octets avant leur inscription.
            if not self._reception_ia_authentifiee(copie, sauvegarde, brut):
                raise Refus("L’empreinte de la réponse conservée ne peut pas être vérifiée.")
            return reponse, attestation
        except (KeyError, TypeError, ValueError, RecursionError):
            raise Refus("La réponse conservée ne correspond plus à cette vérification.") from None

    def deposer_resultat_ia(self, copie, preparer, *, limite):
        """Valider la portée et publier la réponse sous le même verrou.

        La préparation reçoit la fiche verrouillée. Elle renvoie les octets à publier,
        la réponse conservée et les métadonnées du dépôt. Elle n’appelle pas le fournisseur.
        """
        copie = self._copie(copie)
        with self._verrou():
            fiche = self._fiche_pour_depot(copie)
            brut, reponse, metadonnees = preparer(fiche)
            job_id, portee = metadonnees["job_id"], metadonnees["portee"]
            reception = self.chemin_reception_ia(self.base, job_id)
            if not reception.exists():
                conserve = octets_canoniques(self._enveloppe_reception_ia(
                    copie, job_id, portee, reponse, reference=fiche["reference_verification"],
                ))
                if reception != reception.resolve():
                    raise Refus("Le répertoire de dépôt de la réponse est incohérent.")
                self.ecriture_atomique(reception, conserve)
                attestation = {"job_id": job_id, "empreinte_reponse": hashlib.sha256(conserve).hexdigest()}
            else:
                conservee, attestation = self._lire_reception_ia(copie, job_id, portee, limite)
                if conservee != reponse:
                    raise Refus("L’empreinte de la réponse ne correspond plus à la version conservée.")
            if attestation is not None:
                self._inscrire("reception_verification_ia", copie, attestation, conserver=True, atomique=True)
            cible = self._fichier_ia(copie)
            if cible != cible.resolve() or cible.exists() and lire_fichier_prive(cible, limite) != brut:
                raise Refus("Un autre résultat est déjà déposé pour cette copie.")
            if not cible.exists():
                self.ecriture_atomique(cible, brut, version_attendue=None)
            depots = self._evenements(copie, "depot_verification_ia")
            if not any(acte.get("donnees") == metadonnees for acte in depots):
                self._inscrire("depot_verification_ia", copie, metadonnees, conserver=True, atomique=True)
            return {"deposited": True, "result_sha256": metadonnees["empreinte_resultat"]}

    def resultat_ia_a_preserver(self, copie):
        """Indiquer si le fichier actif doit rester en place lors d’un prévol."""
        copie = self._copie(copie)
        with self._verrou_lecture():
            fichier = self._fichier_ia(copie)
            if not (fichier.exists() or fichier.is_symlink()):
                return False
            actes = self._evenements(copie, "verification_ia", "annulation_confrontation",
                                     entrees=self._journal_verifie(copie))
            if actes and actes[-1]["evenement"] == "annulation_confrontation":
                return not self._confrontation_annulee(self._fichier("confrontation", copie), actes, reparer=False)
            return True

    def _instantane_ia(self, copie, *, verrou=None, empreinte_confrontee=None):
        fichier = self._fichier_ia(copie)
        try:
            with fichier.open("rb") as flux:
                avant = os.fstat(flux.fileno())
                contenu = flux.read()
                apres = os.fstat(flux.fileno())
        except FileNotFoundError:
            raise Refus("correction IA absente")
        except OSError as exc:
            raise Refus("fichier de correction IA illisible") from exc
        if (avant.st_mtime_ns, avant.st_size) != (apres.st_mtime_ns, apres.st_size):
            raise Refus("Le fichier de correction IA a changé pendant la lecture.")
        empreinte_source = hashlib.sha256(contenu).hexdigest()
        try:
            d = json.loads(contenu)
        except (ValueError, RecursionError) as exc:
            raise Refus("fichier de correction IA illisible") from exc
        if not isinstance(d, dict) or d.get("copie") != copie:
            raise Refus("la correction IA porte sur une autre copie")
        if self.identite is not None:
            if d.get("evaluation_id") != self.identite["evaluation_id"]:
                raise Refus("la correction IA doit porter l’identifiant de cette évaluation")
            if verrou is None:
                verrous = self._evenements(copie, "verrouillage")
                if not verrous:
                    raise Refus("verrouillez les points avant de vérifier cette copie")
                verrou = verrous[-1]
            reference = self._fiche_pour_verrou(copie, verrou)["reference_verification"]
            if d.get("reference_verification") != reference:
                # Les preuves déjà confrontées avant l’ajout de la référence d’annulation restent consultables.
                ancienne = self._fiche_pour_verrou(copie, verrou, entrees=[])["reference_verification"]
                if empreinte_source != empreinte_confrontee or d.get("reference_verification") != ancienne:
                    raise Refus("la référence de vérification ne correspond pas au verrouillage ou au barème courant")
        criteres = d.get("criteres")
        if (
            not isinstance(criteres, list)
            or len(criteres) != len(self.criteres)
            or any(not isinstance(critere, dict) or not isinstance(critere.get("id"), str) for critere in criteres)
            or {critere["id"] for critere in criteres} != self.criteres.keys()
        ):
            raise Refus("correction IA incomplète ou hors barème : les critères doivent être exactement ceux du barème")
        par_q = dict.fromkeys(self.questions, 0)
        for c in criteres:
            u = c.get("unites")
            if u is None:
                raise Refus("correction IA incomplète : un critère reste à vérifier")
            if not isinstance(u, int) or isinstance(u, bool) or not 0 <= u <= self.criteres[c["id"]][0]:
                raise Refus(f"{c['id']} : points IA hors barème")
            if c["id"] in self.credits_criteres and u not in self.credits_criteres[c["id"]]:
                raise Refus(f"{c['id']} : crédit IA non autorisé par le barème")
            par_q[self.criteres[c["id"]][1]] += u
        for question, total in par_q.items():
            if total > self.questions[question]:
                raise Refus(f"question {question} : total des points IA hors barème")
        return {"points": par_q, "criteres": criteres, "date": avant.st_mtime,
                "empreinte": empreinte_source}

    def points_ia(self, copie):
        return self._instantane_ia(copie)["points"], self._fichier_ia(copie)

    def _date(self, evenement):
        return datetime.fromisoformat(evenement["horodatage"])

    def _verification_posterieure(self, copie, verrou):
        correction = self._instantane_ia(copie, verrou=verrou)
        if correction["date"] <= self._date(verrou).timestamp():
            raise Refus("la correction IA est antérieure au verrouillage de la saisie du professeur")
        return correction

    def _revision_verification(self, copie, verrou, correction, entrees):
        annulations = self._evenements(copie, "annulation_confrontation", entrees=entrees)
        return empreinte({"verrouillage": verrou["sha256"], "correction": correction["empreinte"],
                          "annulation": annulations[-1]["sha256"] if annulations else None})

    def etat_verification(self, copie):
        copie = self._copie(copie)
        with self._verrou_lecture():
            entrees = self._journal_verifie(copie)
            if self.verification_abandonnee(copie, entrees=entrees):
                return {"code": "renoncee", "cause": "Copie terminée sans vérification IA."}
            verrous = self._evenements(copie, "verrouillage", entrees=entrees)
            if not verrous:
                return {"code": "refusee", "cause": "Le professeur doit verrouiller sa notation."}
            if not self._fichier_ia(copie).exists():
                return {"code": "attente", "cause": None}
            try:
                correction = self._verification_posterieure(copie, verrous[-1])
            except Refus as exc:
                return {"code": "refusee", "cause": str(exc)}
            return {"code": "disponible", "cause": None,
                    "revision": self._revision_verification(copie, verrous[-1], correction, entrees)}

    def verification_abandonnee(self, copie, *, entrees=None):
        return bool(self._evenements(self._copie(copie), "verification_ia_impossible", entrees=entrees))

    def motif_renoncement(self, copie):
        """Renvoyer le motif journalisé pour l’affichage du professeur."""
        copie = self._copie(copie)
        with self._verrou_lecture():
            actes = self._evenements(copie, "verification_ia_impossible", entrees=self._journal_verifie(copie))
            if not actes:
                return None
            donnees = self._donnees_rejeu(actes[-1]) or {}
            return motif_decision(donnees.get("motif"))

    def _reception_ia_en_attente(self, copie, entrees):
        if self.ancrage is None:
            return False
        dossier = self.dossier / DOSSIER_RECEPTIONS_IA
        if not dossier.is_dir():
            return False
        verrou = self._evenements(copie, "verrouillage", entrees=entrees)[-1]
        reference = self._fiche_pour_verrou(copie, verrou, entrees=entrees)["reference_verification"]
        attestes = {str(donnees["job_id"]) for acte in entrees if acte.get("evenement") == "reception_verification_ia"
                    and isinstance(donnees := acte.get("donnees"), dict) and "job_id" in donnees}
        for fichier in dossier.glob("*.json"):
            if fichier.stem in attestes or not re.fullmatch(r"[1-9][0-9]{0,18}", fichier.stem):
                continue
            try:
                brut = lire_fichier_prive(fichier, LIMITE_RECEPTION_IA)
                sauvegarde = json.loads(brut)
                if (isinstance(sauvegarde, dict) and sauvegarde.get("copie") == copie
                        and sauvegarde.get("reference_verification") == reference
                        and type(sauvegarde.get("job_id")) is int and str(sauvegarde["job_id"]) == fichier.stem
                        and isinstance(sauvegarde.get("scope"), str) and isinstance(sauvegarde.get("response"), dict)
                        and self._reception_ia_authentifiee(copie, sauvegarde, brut)):
                    return True
            except (Refus, ValueError, RecursionError):
                continue
        return False

    def _blocage_renoncement(self, copie, entrees):
        confrontation = self._evenements(copie, "verification_ia", "annulation_confrontation", entrees=entrees)
        if confrontation and confrontation[-1]["evenement"] == "verification_ia":
            return "Cette copie a déjà fait l’objet d’une confrontation."
        receptions = self._evenements(copie, "reception_verification_ia", entrees=entrees)
        if ((receptions and (not confrontation or receptions[-1]["n"] > confrontation[-1]["n"]))
                or self._reception_ia_en_attente(copie, entrees)):
            return "Un résultat de vérification exploitable a déjà été reçu pour cette copie."
        return None

    def peut_renoncer_verification(self, copie):
        copie = self._copie(copie)
        with self._verrou_lecture():
            entrees = self._journal_verifie(copie)
            return (bool(self._evenements(copie, "verrouillage", entrees=entrees))
                    and not self.verification_abandonnee(copie, entrees=entrees)
                    and self._blocage_renoncement(copie, entrees) is None)

    def renoncer_verification(self, copie, motif):
        copie = self._copie(copie)
        motif = motif_decision(motif)
        with self._verrou():
            entrees = self._journal_verifie(copie)
            if not self._evenements(copie, "verrouillage", entrees=entrees):
                raise Refus("Verrouillez les points avant de terminer la copie.")
            if blocage := self._blocage_renoncement(copie, entrees):
                raise Refus(blocage)
            precedente = self._evenements(copie, "verification_ia_impossible", entrees=entrees)
            if precedente:
                if precedente[-1]["donnees"]["motif"] == motif:
                    return precedente[-1]
                raise Refus("Cette copie a déjà été terminée sans vérification IA.")
            self.saisie(copie)
            self._reconcilier(copie, entrees)
            return self._inscrire("verification_ia_impossible", copie, {"motif": motif}, conserver=True)

    def confronter(self, copie, *, revision_attendue=None):
        copie = self._copie(copie)
        with self._verrou():
            entrees = self._journal_verifie(copie, reparer=True)
            if self.verification_abandonnee(copie, entrees=entrees):
                raise Refus("Cette copie a été terminée sans vérification IA.")
            verrous = self._evenements(copie, "verrouillage", entrees=entrees)
            if not verrous:
                raise Refus("la copie doit être notée et verrouillée par le professeur avant toute vérification")
            correction = self._verification_posterieure(copie, verrous[-1])
            revision = self._revision_verification(copie, verrous[-1], correction, entrees)
            if revision_attendue is not None and revision_attendue != revision:
                raise Refus("La vérification a changé depuis la lecture. Relisez le dossier avant de confronter.")
            courante = self._confrontation(copie, entrees)
            if courante is not None:
                if courante["empreinte_correction_ia"] != correction["empreinte"]:
                    raise Refus("Le fichier de correction IA a changé depuis la confrontation.")
                return courante
            prof = self.saisie(copie)["points"]
            questions = {q: self._question(prof[q], correction["points"][q]) for q in self.questions}
            c = {"copie": copie, "questions": questions, "empreinte_correction_ia": correction["empreinte"]}
            self._inscrire("verification_ia", copie, c, conserver=True)
            ecrire_json(self._fichier("confrontation", copie), c)
            return c

    def _source_confrontee(self, copie, confrontation):
        try:
            correction = self._instantane_ia(copie, empreinte_confrontee=confrontation["empreinte_correction_ia"])
        except Refus as exc:
            raise Refus("Le fichier de correction IA a changé ou est indisponible depuis la confrontation.") from exc
        if correction["empreinte"] != confrontation["empreinte_correction_ia"]:
            raise Refus("Le fichier de correction IA a changé depuis la confrontation.")
        return correction

    def preuves_confrontees(self, copie, confrontation=None):
        if confrontation is None:
            confrontation = self.confrontation(copie)
        if confrontation is None:
            raise Refus("aucune vérification IA pour cette copie")
        preuves = {question: [] for question in self.questions}
        if confrontation["empreinte_correction_ia"] is None and self.verification_abandonnee(copie):
            return preuves
        correction = self._source_confrontee(copie, confrontation)
        for critere in correction["criteres"]:
            question = self.criteres[critere["id"]][1]
            preuves[question].append(critere)
        return preuves

    @staticmethod
    def _question(prof, ia):
        ecart = ia - prof
        nature = "accord" if ecart == 0 else ("hausse_proposee" if ecart > 0 else "baisse_signalee")
        return {"professeur": prof, "ia": ia, "ecart": ecart, "nature": nature}

    @staticmethod
    def _donnees_rejeu(entree):
        if "donnees" not in entree:
            return None
        donnees = entree["donnees"]
        if not isinstance(donnees, dict) or empreinte(donnees) != entree["empreinte"]:
            raise Alteration("les données de reprise du journal sont altérées")
        return donnees

    def reconcilier(self, copie):
        """Réinstaller les projections reconstruisibles de cette copie sous le verrou d'écriture."""
        with self._verrou():
            self._journal_verifie(copie, reparer=True)

    def _reconcilier(self, copie, entrees):
        self._confrontation(copie, entrees, reparer=True)
        self._decisions(copie, entrees, reparer=True)

    def confrontation(self, copie):
        with self._verrou_lecture():
            return self._confrontation(self._copie(copie), self._journal_verifie(copie))

    def _confrontation(self, copie, entrees, *, reparer=False):
        if self.verification_abandonnee(copie, entrees=entrees):
            prof = self.saisie(copie)["points"]
            return {"copie": copie, "questions": {q: self._question(prof[q], prof[q]) for q in self.questions},
                    "empreinte_correction_ia": None}
        f = self._fichier("confrontation", copie)
        evts = self._evenements(copie, "verification_ia", "annulation_confrontation", entrees=entrees)
        if f.is_symlink():
            raise Alteration("confrontation modifiée hors de l'outil")
        presente = f.exists()
        if not evts:
            if presente:
                raise Alteration("confrontation sans trace au journal")
            return None
        dernier = evts[-1]
        if dernier["evenement"] == "annulation_confrontation":
            self._confrontation_annulee(f, evts, reparer=reparer)
            return None
        c = lire_json(f) if presente else self._donnees_rejeu(dernier)
        if c is None and not presente:
            raise Refus("confrontation journalisée introuvable")
        if empreinte(c) != dernier["empreinte"]:
            raise Alteration("confrontation modifiée hors de l'outil")
        prof = self.saisie(copie)["points"]
        questions = c.get("questions") if isinstance(c, dict) else None
        if not isinstance(questions, dict) or c.get("copie") != copie or set(questions) != self.questions.keys():
            raise Refus("confrontation incohérente avec le barème")
        for q, v in questions.items():
            if not isinstance(v, dict) or type(v.get("ia")) is not int or v != self._question(prof[q], v["ia"]):
                raise Refus("confrontation incohérente avec la saisie verrouillée")
        if reparer and not presente:
            ecrire_json(f, c)
        return c

    def _confrontation_annulee(self, fichier, evts, *, reparer):
        resultat = self._donnees_rejeu(evts[-1])
        numero = sum(e["evenement"] == "annulation_confrontation" for e in evts)
        if resultat is None:
            if fichier.exists():
                raise Alteration("confrontation modifiée hors de l'outil")
            archive = fichier.with_name(f"{fichier.stem}.annulee-{numero}.json.bak")
            if len(evts) >= 2 and evts[-2]["evenement"] == "verification_ia" and archive.is_file() and not archive.is_symlink():
                attendue = lire_json(archive)
                if empreinte(attendue) != evts[-2]["empreinte"]:
                    raise Alteration("l’archive de la confrontation contient une autre version")
                return self._archiver_correction_ecartee(fichier.stem, numero, attendue["empreinte_correction_ia"], reparer=reparer)
            return False
        attendue = resultat.get("confrontation")
        if (len(evts) < 2 or evts[-2]["evenement"] != "verification_ia"
                or not isinstance(attendue, dict) or empreinte(attendue) != evts[-2]["empreinte"]):
            raise Alteration("la confrontation à archiver diffère de celle journalisée")
        archive = self._archive_confrontation(fichier, numero, attendue)
        presente = fichier.exists()
        if presente and empreinte(lire_json(fichier)) != empreinte(attendue):
            raise Alteration("confrontation modifiée hors de l'outil")
        if reparer:
            if not archive.exists():
                if presente:
                    os.link(fichier, archive)
                    synchroniser_dossier(archive.parent)
                else:
                    ecrire_json(archive, attendue)
            if presente:
                fichier.unlink()
                synchroniser_dossier(fichier.parent)
        correction = resultat.get("correction_ecartee", attendue["empreinte_correction_ia"])
        return self._archiver_correction_ecartee(fichier.stem, numero, correction, reparer=reparer,
                                               controle_capture="correction_ecartee" in resultat)

    @staticmethod
    def _empreinte_reponse_lisible(fichier, message):
        try:
            if fichier.is_symlink() or fichier.exists() and not fichier.is_file():
                raise Refus(message)
            return empreinte_fichier(fichier) if fichier.exists() else None
        except OSError as erreur:
            raise Refus(message) from erreur

    def _archiver_correction_ecartee(self, copie, numero, attendue, *, reparer, controle_capture=False):
        fichier = self._fichier_ia(copie)
        archive = fichier.with_name(f"decisions_finales.annulee-{numero}.json.bak")
        empreinte_archive = self._empreinte_reponse_lisible(archive, "L’archive de la correction IA est illisible.")
        if empreinte_archive is not None and empreinte_archive != attendue:
            raise Refus("l’archive de la correction IA contient une autre version")
        active = self._empreinte_reponse_lisible(fichier, "La réponse à écarter est illisible.")
        if controle_capture and attendue is not None and active != attendue and empreinte_archive is None:
            raise Refus("Les octets de la réponse écartée sont introuvables. Rétablissez le fichier avant de poursuivre.")
        a_archiver = active is not None and active == attendue
        if reparer and a_archiver:
            if empreinte_archive is None:
                os.link(fichier, archive)
                synchroniser_dossier(archive.parent)
            fichier.unlink()
            synchroniser_dossier(fichier.parent)
        return a_archiver

    @staticmethod
    def _archive_confrontation(fichier, numero, attendue):
        archive = fichier.with_name(f"{fichier.stem}.annulee-{numero}.json.bak")
        if archive.is_symlink() or (archive.exists() and empreinte(lire_json(archive)) != empreinte(attendue)):
            raise Refus("l’archive de la confrontation contient une autre version")
        return archive

    def _revision_confrontation(self, copie, entrees=None):
        return self._evenements(copie, "verification_ia", "verification_ia_impossible", entrees=entrees)[-1]["sha256"]

    def _controler_revision_confrontation(self, copie, revision_attendue):
        if revision_attendue is not None and revision_attendue != self._revision_confrontation(copie):
            raise Refus("La confrontation a changé depuis la lecture. Vérifiez les nouvelles preuves.")

    def _revisions_arbitrages(self, copie, entrees):
        return {e["question"]: e["sha256"] for e in self._evenements(copie, "arbitrage", entrees=entrees)}

    def _revisions_decisions_a_prendre(self, copie, entrees):
        revisions = dict.fromkeys(self.questions, ZERO)
        annulations = self._evenements(copie, "annulation_arbitrage", entrees=entrees)
        revisions.update({e["question"]: e["sha256"] for e in annulations})
        return revisions

    def lecture_arbitrage(self, copie):
        """Lire la confrontation, les décisions et leurs versions sous le même verrou."""
        copie = self._copie(copie)
        with self._verrou_lecture():
            entrees = self._journal_verifie(copie)
            confrontation = self._confrontation(copie, entrees)
            if confrontation is None:
                return None
            decisions = self._decisions(copie, entrees)
            revisions = self._revisions_arbitrages(copie, entrees)
            return {
                "confrontation": confrontation,
                "revision": self._revision_confrontation(copie, entrees),
                "decisions": decisions,
                "revisions_decisions": {q: revisions[q] for q in decisions},
                "revisions_decisions_a_prendre": self._revisions_decisions_a_prendre(copie, entrees),
                "planchers": self._planchers_rectification(copie, entrees),
                "bilan_deja_valide": bool(self._evenements(copie, "validation_bilan", entrees=entrees)),
                "visa_courant_valide": self._visa_courant_valide(copie, entrees),
                "saisie": self.saisie(copie),
            }

    def annuler_confrontation(self, copie, motif, *, revision_attendue=None):
        """Écarter une vérification IA lancée à tort, tant qu'aucune hausse n'est décidée ; l'annulation est journalisée."""
        copie = self._copie(copie)
        with self._verrou():
            entrees = self._journal_verifie(copie, reparer=True)
            if self.verification_abandonnee(copie, entrees=entrees):
                raise Refus("Cette copie a été terminée sans vérification IA.")
            c = self._confrontation(copie, entrees)
            if c is None:
                raise Refus("aucune confrontation à annuler")
            self._controler_revision_confrontation(copie, revision_attendue)
            if self._decisions(copie, entrees) or self._visa_courant_valide(copie, entrees):
                raise Refus("des décisions sont déjà prises sur cette confrontation")
            motif = motif_decision(motif)
            f = self._fichier("confrontation", copie)
            actes = self._evenements(copie, "verification_ia", "annulation_confrontation", entrees=entrees)
            numero = 1 + sum(e["evenement"] == "annulation_confrontation" for e in actes)
            self._archive_confrontation(f, numero, c)
            correction = self._empreinte_reponse_lisible(self._fichier_ia(copie), "La réponse à écarter est illisible.")
            self._archiver_correction_ecartee(copie, numero, correction, reparer=False, controle_capture=True)
            annulation = self._inscrire("annulation_confrontation", copie,
                                        {"confrontation": c, "motif": motif, "correction_ecartee": correction}, conserver=True)
            self._confrontation_annulee(f, [*actes, annulation], reparer=True)

    # --- Arbitrages du professeur ---
    def _decisions_attendues(self, evenements):
        actives = {}
        for event in evenements:
            question = event.get("question")
            if not isinstance(question, str) or question not in self.questions:
                raise Refus("décision sur une question inconnue")
            if event["evenement"] == "arbitrage":
                actives[question] = event
            else:
                actives.pop(question, None)
        return actives

    @staticmethod
    def _decisions_correspondent(decisions, attendues):
        return decisions.keys() == attendues.keys() and all(
            empreinte({"question": q, **decision}) == attendues[q]["empreinte"] for q, decision in decisions.items())

    def _decision_journalisee(self, acte, question):
        donnees = self._donnees_rejeu(acte)
        if donnees is None:
            raise Refus(f"{question} : décision journalisée introuvable")
        if donnees.get("question") != question:
            raise Refus("question incohérente dans la décision journalisée")
        return {cle: valeur for cle, valeur in donnees.items() if cle != "question"}

    def _decisions(self, copie, entrees=None, *, reparer=False):
        """Accepter la projection courante ou le prédécesseur immédiat d'une écriture engagée."""
        if entrees is None:
            entrees = self._journal_verifie(copie)
        f = self._fichier("arbitrages", copie)
        if f.is_symlink():
            raise Alteration("fichier d’arbitrages redirigé")
        present = f.exists()
        decisions = lire_json(f) if present else {}
        if not isinstance(decisions, dict) or any(not isinstance(decision, dict) or "question" in decision
                                                  for decision in decisions.values()):
            raise Refus("fichier d’arbitrages illisible ou altéré")
        if set(decisions) - set(self.questions):
            raise Refus("décision sur une question inconnue")
        evts = self._evenements(copie, "arbitrage", "annulation_arbitrage", entrees=entrees)
        if present and not any(e["evenement"] == "arbitrage" for e in evts):
            raise Alteration("fichier d’arbitrages sans trace au journal")
        attendues = self._decisions_attendues(evts)
        if self._decisions_correspondent(decisions, attendues):
            return decisions
        if not present:
            decisions = {q: self._decision_journalisee(e, q) for q, e in attendues.items()}
        elif evts and self._decisions_correspondent(decisions, self._decisions_attendues(evts[:-1])):
            dernier = evts[-1]
            q = dernier["question"]
            if dernier["evenement"] == "arbitrage":
                decisions[q] = self._decision_journalisee(dernier, q)
            else:
                donnees = self._donnees_rejeu(dernier)
                if donnees is None or donnees.get("question") != q:
                    raise Alteration(f"{q} : décision modifiée hors de l'outil")
                decisions.pop(q, None)
        else:
            raise Alteration("fichier d’arbitrages modifié ou altéré hors de l'outil")
        if reparer:
            ecrire_json(f, decisions)
        return decisions

    def arbitrages(self, copie):
        with self._verrou_lecture():
            return self._decisions(self._copie(copie))

    def arbitrer(self, copie, question, accepte, motif, *, points=None, revision_attendue=None, revision_question_attendue=None):
        copie = self._copie(copie)
        if type(accepte) is not bool:
            raise Refus("L’acceptation d’une hausse exige un choix booléen.")
        with self._verrou():
            entrees = self._journal_verifie(copie, reparer=True)
            c = self._confrontation(copie, entrees)
            if c is None:
                raise Refus("aucune vérification IA pour cette copie")
            self._controler_revision_confrontation(copie, revision_attendue)
            proposition = c["questions"].get(question, {})
            if proposition.get("nature") != "hausse_proposee":
                raise Refus("seule une hausse proposée s'arbitre ; les points du professeur ne baissent jamais")
            revision_question = self._revisions_decisions_a_prendre(copie, entrees)[question]
            if revision_question_attendue is not None and revision_question_attendue != revision_question:
                raise Refus("L’arbitrage de cette question a changé. Relisez la hausse avant de décider.")
            motif = motif_decision(motif)
            if accepte:
                points = proposition["ia"] if points is None else points
                if type(points) is not int or not proposition["professeur"] < points <= proposition["ia"]:
                    raise Refus("Retenez des points strictement supérieurs à ceux du professeur, au plus à hauteur de la proposition IA.")
            elif points is not None:
                raise Refus("Les points retenus s’appliquent à une hausse acceptée.")
            decisions = self._decisions(copie, entrees)
            self._source_confrontee(copie, c)
            if question in decisions:
                precedente = decisions[question]
                memes_points = not accepte or precedente.get("points", proposition["ia"]) == points
                if precedente["accepte"] is accepte and precedente["motif"] == motif and memes_points:
                    return precedente
                raise Refus("hausse déjà décidée")
            if self._visa_courant_valide(copie, entrees):
                raise Refus("bilan déjà validé")
            decisions[question] = {"accepte": accepte, "motif": motif, "le": self.horloge().isoformat(timespec="seconds")}
            if accepte:
                decisions[question]["points"] = points
            self._inscrire("arbitrage", copie, {"question": question, **decisions[question]}, question=question, conserver=True)
            ecrire_json(self._fichier("arbitrages", copie), decisions)
            return decisions[question]

    def annuler_arbitrage(self, copie, question, motif, *, revision_confrontation_attendue=None, empreinte_attendue=None):
        """Revenir sur une décision prise par erreur, tant que le bilan n'est pas validé ; l'annulation est journalisée."""
        copie = self._copie(copie)
        with self._verrou():
            entrees = self._journal_verifie(copie, reparer=True)
            decisions = self._decisions(copie, entrees)
            if question not in decisions:
                raise Refus("aucune décision à annuler")
            if self._confrontation(copie, entrees) is None:
                raise Refus("aucune confrontation pour la décision à annuler")
            self._controler_revision_confrontation(copie, revision_confrontation_attendue)
            if empreinte_attendue is not None and empreinte_attendue != self._revisions_arbitrages(copie, entrees)[question]:
                raise Refus("La décision a changé depuis la lecture. Vérifiez la décision courante.")
            if self._visa_courant_valide(copie, entrees):
                raise Refus("bilan déjà validé")
            motif = motif_decision(motif)
            del decisions[question]
            self._inscrire("annulation_arbitrage", copie, {"question": question, "motif": motif},
                           question=question, conserver=True)
            ecrire_json(self._fichier("arbitrages", copie), decisions)

    def _cellules_revue(self, copie, entrees):
        if orphelins := self._fichiers_sans_trace(entrees, copie):
            raise Refus("; ".join(orphelins))
        saisie = self.saisie(copie)
        verrouillee = self.est_verrouillee(copie)
        confrontation = self._confrontation(copie, entrees) if verrouillee else None
        if confrontation is None:
            points = saisie["points"] if saisie else {}
            cellules = {q: {"etat": "saisie" if q in points else "absent", "points": points.get(q), "verrouillee": verrouillee}
                        for q in self.questions}
            for question in (saisie or {}).get("a_corriger", {}):
                cellules[question] = {"etat": "a_corriger", "points": None}
            return cellules
        arbitrages = self._decisions(copie, entrees)
        planchers = self._planchers_rectification(copie, entrees)
        cellules = {}
        for q, examen in confrontation["questions"].items():
            decision = arbitrages.get(q)
            points = self._score_question(examen, decision, planchers.get(q, 0))
            if examen["nature"] == "hausse_proposee" and decision is None:
                cellules[q] = {"etat": "attente", "points": points, "hausse": examen["ecart"]}
            else:
                cellules[q] = {"etat": "acquis", "points": points, "hausse_acceptee": bool(decision and decision["accepte"])}
        return cellules


    def cellules_revue(self, copie):
        """Lire les points et l’état des questions d’une copie."""
        with self._verrou_lecture():
            return self._cellules_revue(self._copie(copie), self._journal_verifie())

    def instantane_revue(self, copies):
        """Lire une seule chaîne pour la matrice tout en isolant les copies altérées."""
        with self._verrou_lecture():
            try:
                entrees = self._entrees()
            except Refus as erreur:
                entrees, journal = [], [str(erreur)]
            else:
                journal = self.verifier_chaine_journal(entrees)
            matrice = {}
            for code in copies:
                copie = self._copie(code)
                anomalie = "Journal du circuit altéré." if journal else None
                if anomalie is None:
                    try:
                        cellules = self._cellules_revue(copie, entrees)
                    except Refus as erreur:
                        anomalie = str(erreur)
                if anomalie is not None:
                    cellules = {question: {"etat": "alteree", "points": None} for question in self.questions}
                matrice[copie] = {"cellules": cellules, "anomalie": anomalie}
            return matrice, journal
