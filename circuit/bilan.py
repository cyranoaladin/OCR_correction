"""Note finale, visa du bilan et traçabilité du circuit enseignant."""

import hashlib
import json
from datetime import datetime
from fractions import Fraction

from journal import EcriturePerimee, Refus, SANS_VERSION, ecriture_atomique, empreinte


def _ecrire_octets(fichier, brut, *, version_attendue=SANS_VERSION):
    try:
        ecriture_atomique(fichier, brut, version_attendue=version_attendue, synchroniser=False)
    except FileExistsError as erreur:
        raise Refus("le bilan a été créé pendant la sauvegarde") from erreur
    except EcriturePerimee as erreur:
        raise Refus("le bilan a été modifié pendant la sauvegarde") from erreur


def _octets(objet):
    try:
        return json.dumps(objet, ensure_ascii=False, indent=1).encode("utf-8")
    except (ValueError, RecursionError) as e:
        raise Refus("bilan JSON illisible") from e


class BilanCircuit:
    def _sur_20(self, unites):
        x = Fraction(20 * unites, self.max_unites)
        return float(Fraction(int(x * 4 + Fraction(1, 2)), 4))

    def note_finale(self, copie):
        with self._verrou_lecture():
            return self._note_finale(self._copie(copie), self._journal_verifie(copie))

    def _note_finale(self, copie, entrees):
        c = self._confrontation(copie, entrees)
        if c is None:
            raise Refus("aucune vérification IA pour cette copie")
        decisions = self._decisions(copie, entrees)
        attente = [q for q, v in c["questions"].items() if v["nature"] == "hausse_proposee" and q not in decisions]
        if attente:
            raise Refus(f"hausses à décider : {', '.join(attente)}")
        planchers = self._planchers_rectification(copie, entrees)
        points = {q: self._score_question(v, decisions.get(q), planchers.get(q, 0))
                  for q, v in c["questions"].items()}
        n = sum(p > c["questions"][q]["professeur"] for q, p in points.items())
        prof = sum(v["professeur"] for v in c["questions"].values())
        note, note_prof = self._sur_20(sum(points.values())), self._sur_20(prof)
        return {"copie": copie, "points": points, "note_sur_20": note, "note_professeur_sur_20": note_prof,
                "hausses_acceptees": n, "points_ajoutes_sur_20": note - note_prof}

    def _octets_bilan(self, copie):
        fichier = self.base / "04_bilans" / copie / "bilan.json"
        try:
            return fichier.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as e:
            raise Refus("bilan illisible") from e

    def _controle_bilan(self, brut, copie, note, *, visa_historique=False):
        try:
            bilan = json.loads(brut)
        except ValueError as e:
            raise Refus("bilan JSON illisible") from e
        if self.identite is None and visa_historique and bilan == {}:
            return bilan
        rubriques = ("appreciation", "questions", "annotations", "reussites", "priorites", "plan_de_travail")
        if not isinstance(bilan, dict) or not any(bilan.get(cle) for cle in rubriques):
            raise Refus("bilan vide ou invalide")
        if self.identite is not None and bilan.get("evaluation_id") != self.identite["evaluation_id"]:
            raise Refus("le bilan doit porter l’identifiant de cette évaluation")
        if "copie" in bilan and bilan["copie"] != copie:
            raise Refus("le bilan porte sur une autre copie")
        if self.identite is not None and "copie" not in bilan:
            raise Refus("le bilan doit porter l’identifiant de cette copie")
        if "appreciation" in bilan and not isinstance(bilan["appreciation"], str):
            raise Refus("appréciation invalide")
        for cle in ("questions", "annotations", "reussites", "priorites", "plan_de_travail"):
            if cle in bilan and not isinstance(bilan[cle], list):
                raise Refus(f"rubrique du bilan invalide : {cle}")
        questions = set()
        for q in bilan.get("questions", []):
            identifiant = q.get("id") if isinstance(q, dict) else None
            if not isinstance(identifiant, str) or identifiant not in self.questions:
                raise Refus("question inconnue dans le bilan")
            if identifiant in questions:
                raise Refus("question en double dans le bilan")
            questions.add(identifiant)
        for annotation in bilan.get("annotations", []):
            if not isinstance(annotation, dict):
                raise Refus("annotation invalide dans le bilan")
            if "critere" in annotation:
                critere = annotation["critere"]
                if not isinstance(critere, str) or critere not in self.criteres:
                    raise Refus("critère inconnu dans une annotation")
        if "points_par_question" in bilan:
            points = bilan["points_par_question"]
            if not isinstance(points, dict) or any(type(v) is not int for v in points.values()) or points != note["points"]:
                raise Refus("les points du bilan ne concordent pas avec les points définitifs")
        if "note_sur_20" in bilan:
            score = bilan["note_sur_20"]
            if type(score) not in (int, float) or score != note["note_sur_20"]:
                raise Refus("la note du bilan ne concorde pas avec la note définitive")
        return bilan

    def _evenements_notation(self, copie, entrees):
        evenements = self._evenements(copie, "verrouillage", "verification_ia", "annulation_confrontation",
                                      "verification_ia_impossible", "arbitrage", "annulation_arbitrage", entrees=entrees)
        harmonisations, annulations = self._historique_rectifications(copie, entrees)
        return evenements + harmonisations + annulations

    def _revision_note(self, copie, note, entrees):
        return empreinte({"points": note["points"], "bareme": self.bareme,
                          "evenements": [e["sha256"] for e in self._evenements_notation(copie, entrees)]})

    def _donnees_validation(self, note, empreinte_bilan, revision):
        return {"version": 2, "bilan": empreinte_bilan, "points": note["points"],
                "bareme": empreinte(self.bareme), "revision_note": revision}

    def valider_bilan(self, copie, *, empreinte_attendue=None, revision_attendue=None):
        copie = self._copie(copie)
        with self._verrou():
            entrees = self._journal_verifie(copie)
            note = self._note_finale(copie, entrees)
            brut = self._octets_bilan(copie)
            if brut is None:
                raise Refus("bilan absent")
            h = hashlib.sha256(brut).hexdigest()
            revision = self._revision_note(copie, note, entrees)
            if empreinte_attendue is not None and empreinte_attendue != h:
                raise Refus("le bilan a été modifié depuis sa lecture")
            if revision_attendue is not None and revision_attendue != revision:
                raise Refus("la notation a été modifiée depuis la lecture du bilan")
            self._controle_bilan(brut, copie, note)
            donnees = self._donnees_validation(note, h, revision)
            dernier = next(reversed(self._evenements(copie, "validation_bilan", entrees=entrees)), None)
            if dernier and dernier.get("donnees") == donnees and dernier["empreinte"] == empreinte(donnees):
                return dernier
            return self._inscrire("validation_bilan", copie, donnees, conserver=True)

    def bilan_deja_valide(self, copie):
        with self._verrou_lecture():
            entrees = self._journal_verifie(copie)
            return bool(self._evenements(self._copie(copie), "validation_bilan", entrees=entrees))

    def _visa_courant_valide(self, copie, entrees):
        """Contrôler le visa des points et du bilan courants sous le verrou détenu."""
        if not self._evenements(copie, "validation_bilan", entrees=entrees):
            return False
        confrontation = self._confrontation(copie, entrees)
        if confrontation is None:
            return False
        decisions = self._decisions(copie, entrees)
        if any(v["nature"] == "hausse_proposee" and q not in decisions for q, v in confrontation["questions"].items()):
            return False
        note = self._note_finale(copie, entrees)
        return self._lecture_bilan(copie, entrees, note)["trace"]["validation_bilan"] is not None

    def lecture_bilan(self, copie):
        """Lire une seule version du bilan et de sa notation pour l'écran de validation."""
        copie = self._copie(copie)
        with self._verrou_lecture():
            entrees = self._journal_verifie(copie)
            note = self._note_finale(copie, entrees)
            return self._lecture_bilan(copie, entrees, note)

    def _lecture_bilan(self, copie, entrees, note):
        revision = self._revision_note(copie, note, entrees) if note is not None else None
        brut = self._octets_bilan(copie) if note is not None else None
        h = hashlib.sha256(brut).hexdigest() if brut is not None else None
        dernier = next(reversed(self._evenements(copie, "validation_bilan", entrees=entrees)), None)
        visa_historique = bool(
            dernier and "donnees" not in dernier and h is not None
            and dernier["empreinte"] == empreinte({"bilan": h})
            and not any(e["n"] > dernier["n"] for e in self._evenements_notation(copie, entrees))
        )
        bilan, erreur, date_validation = None, None, None
        if brut is not None:
            try:
                bilan = self._controle_bilan(brut, copie, note, visa_historique=visa_historique)
            except Refus as e:
                erreur = str(e)
            else:
                donnees = self._donnees_validation(note, h, revision)
                if visa_historique or (dernier and dernier["empreinte"] == empreinte(donnees)):
                    date_validation = dernier["horodatage"]
        return {"note": note, "bilan": bilan, "empreinte_bilan": h, "revision_note": revision,
                "trace": self._tracabilite(copie, entrees, note, date_validation),
                "empreinte_journal": self._preuve_journal(entrees),
                "deja_valide": dernier is not None, "erreur_bilan": erreur}

    def tracabilite(self, copie):
        """Dates d'étape et validation courante, même si la note n'est pas encore calculable."""
        copie = self._copie(copie)
        with self._verrou_lecture():
            entrees = self._journal_verifie(copie)
            try:
                note = self._note_finale(copie, entrees)
            except Refus:
                note = None
            return self._lecture_bilan(copie, entrees, note)["trace"]

    def _tracabilite(self, copie, entrees, note, date_validation):
        verrous = self._evenements(copie, "verrouillage", entrees=entrees)
        if not verrous:
            return None
        verifications = self._evenements(copie, "verification_ia", "verification_ia_impossible", "annulation_confrontation", entrees=entrees)
        verification = verifications[-1] if verifications and verifications[-1]["evenement"] != "annulation_confrontation" else None
        t = {"saisie_professeur": verrous[-1]["horodatage"],
             "verification_ia": verification["horodatage"] if verification else None,
             "validation_bilan": date_validation,
             "hausses_acceptees": note["hausses_acceptees"] if note else None,
             "points_ajoutes_sur_20": note["points_ajoutes_sur_20"] if note else None}
        if verification and verification["evenement"] == "verification_ia_impossible":
            t["verification_ia_realisee"] = False
        dates = [datetime.fromisoformat(x) for x in (t["saisie_professeur"], t["verification_ia"], t["validation_bilan"]) if x]
        t["complet"] = note is not None and len(dates) == 3 and dates[0] < dates[1] < dates[2]
        return t

    def _bilan_relu(self, copie, brut, signature, note, entrees):
        if brut is None:
            rattachement = {"evaluation_id": self.identite["evaluation_id"], "copie": copie} if self.identite else {}
            return rattachement, {}
        try:
            original = json.loads(brut)
        except (ValueError, RecursionError) as e:
            raise Refus("bilan JSON illisible") from e
        if not isinstance(original, dict):
            raise Refus("bilan invalide")

        bilan = original.copy()
        if any(self._historique_rectifications(copie, entrees)):
            points = bilan.get("points_par_question")
            if isinstance(points, dict) and points.keys() == note["points"].keys():
                if all(type(v) is int for v in points.values()):
                    bilan["points_par_question"] = note["points"]
            if "note_sur_20" in bilan and type(bilan["note_sur_20"]) in (int, float):
                bilan["note_sur_20"] = note["note_sur_20"]
        dernier_visa = next(reversed(self._evenements(copie, "validation_bilan", entrees=entrees)), None)
        visa_historique = bool(dernier_visa and "donnees" not in dernier_visa
                                and dernier_visa["empreinte"] == empreinte({"bilan": signature}))
        bilan = self._controle_bilan(_octets(bilan) if bilan != original else brut,
                                        copie, note, visa_historique=visa_historique)
        return bilan, original

    def _lecture_retouche(self, copie):
        entrees = self._journal_verifie()
        note = self._note_finale(copie, entrees)
        revision = self._revision_note(copie, note, entrees)
        brut = self._octets_bilan(copie)
        signature = "absent" if brut is None else hashlib.sha256(brut).hexdigest()
        return entrees, note, revision, brut, signature

    def lecture_retours(self, copie, *, avec_points=False):
        """Lire le bilan éditable et les révisions associées sous un même verrou."""
        copie = self._copie(copie)
        with self._verrou_lecture():
            entrees, note, revision, brut, signature = self._lecture_retouche(copie)
            bilan, _ = self._bilan_relu(copie, brut, signature, note, entrees)
            lecture = {"bilan": bilan, "empreinte_bilan": signature, "revision_note": revision}
            if avec_points:
                lecture["points"] = note["points"]
            return lecture

    def modifier_bilan(self, copie, construire, *, empreinte_attendue, revision_attendue):
        """Appliquer et vérifier une modification sur la version relue du bilan."""
        copie = self._copie(copie)
        with self._verrou():
            entrees, note, revision, brut, signature = self._lecture_retouche(copie)
            if empreinte_attendue != signature:
                raise Refus("le bilan a été modifié depuis son ouverture")
            if revision_attendue != revision:
                raise Refus("la notation a été modifiée depuis l’ouverture du bilan")
            bilan, original = self._bilan_relu(copie, brut, signature, note, entrees)
            nouveau = construire(bilan)
            if nouveau != original:
                octets = _octets(nouveau)
                self._controle_bilan(octets, copie, note)
                try:
                    if brut is not None:
                        archive = self.dossier / "versions_bilan" / copie / f"{signature}.json"
                        if not archive.exists():
                            _ecrire_octets(archive, brut)
                        elif archive.read_bytes() != brut:
                            raise Refus("la version antérieure du bilan est altérée")
                    _ecrire_octets(self.base / "04_bilans" / copie / "bilan.json", octets, version_attendue=brut)
                except OSError as e:
                    raise Refus("impossible d’enregistrer la retouche du bilan") from e
                signature = hashlib.sha256(octets).hexdigest()
            return {"bilan": nouveau, "empreinte_bilan": signature, "revision_note": revision}
