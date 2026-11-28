"""Rectifications de points et historique des harmonisations."""

from journal import Refus, empreinte


def motif_decision(valeur):
    if (not isinstance(valeur, str) or sum(c.isprintable() and not c.isspace() for c in valeur) < 8
            or not any(c.isalpha() for c in valeur)):
        raise Refus("Indiquez un motif d’au moins 8 caractères hors espaces, avec une lettre.")
    return valeur.strip()


class HarmonisationCircuit:
    def _historique_rectifications(self, copie, entrees):
        harmonisations = [e for e in entrees
                          if e["evenement"] == "harmonisation" and copie in e["donnees"]["cibles"]]
        identifiants = {e["donnees"]["id"] for e in harmonisations}
        annulations = [e for e in entrees if e["evenement"] == "annulation_harmonisation"
                       and e["donnees"]["id"] in identifiants]
        return harmonisations, annulations

    def _rectifications(self, copie, entrees):
        harmonisations, annulations = self._historique_rectifications(copie, entrees)
        retirees = {e["donnees"]["id"] for e in annulations}
        return [e for e in harmonisations if e["donnees"]["id"] not in retirees]

    def _planchers_rectification(self, copie, entrees):
        planchers = {}
        for e in self._rectifications(copie, entrees):
            q = e["question"]
            cible = e["donnees"]["cibles"][copie]["apres"]
            if q not in self.questions or not 0 <= cible <= self.questions[q]:
                raise Refus(f"{copie}, question {q} : plancher de rectification hors barème")
            planchers[q] = max(cible, planchers.get(q, 0))
        return planchers

    def planchers_rectification(self, copie):
        with self._verrou_lecture():
            return self._planchers_rectification(self._copie(copie), self._journal_verifie(copie))

    def plancher_rectification(self, copie, question):
        return self.planchers_rectification(copie).get(question)

    @staticmethod
    def _score_question(confrontation, decision, plancher):
        professeur = confrontation["professeur"]
        acquis = decision.get("points", confrontation["ia"]) if decision and decision["accepte"] else professeur
        return max(acquis, professeur, plancher)

    def _points_question(self, copie, question, entrees, *, provisoire=None):
        if question not in self.questions:
            raise Refus("question inconnue")
        c = self._confrontation(copie, entrees)
        if c is None:
            if provisoire is not None:
                return provisoire
            raise Refus(f"{copie} : aucune vérification IA")
        v = c["questions"][question]
        decision = self._decisions(copie, entrees).get(question)
        if v["nature"] == "hausse_proposee" and decision is None:
            if provisoire is not None:
                return provisoire
            raise Refus(f"{copie} : hausse à décider pour la question {question}")
        plancher = self._planchers_rectification(copie, entrees).get(question, 0)
        return self._score_question(v, decision, plancher)

    def points_question(self, copie, question):
        with self._verrou_lecture():
            return self._points_question(self._copie(copie), question, self._journal_verifie(copie))

    def _revision_question(self, copie, question, entrees):
        evenements = self._evenements(copie, "verification_ia", "annulation_confrontation", "verification_ia_impossible",
                                      "arbitrage", "annulation_arbitrage", entrees=entrees)
        evenements = [e for e in evenements if e.get("question") in (None, question)]
        harmonisations, annulations = self._historique_rectifications(copie, entrees)
        rectifications = [e for e in harmonisations + annulations if e["question"] == question]
        return [e["sha256"] for e in sorted(evenements + rectifications, key=lambda e: e["n"])]

    def _apercu_harmonisation(self, source, question, cibles, motif, origine, entrees):
        self._copie(source)
        if question not in self.questions:
            raise Refus("question inconnue")
        if not isinstance(cibles, dict) or not cibles:
            raise Refus("sélectionnez au moins une copie à examiner")
        motif = motif_decision(motif)
        if origine == "arbitrage":
            if not self._decisions(source, entrees).get(question, {}).get("accepte"):
                raise Refus("la hausse d'origine n'est plus acceptée ; refaites l'aperçu")
            points_source = self._points_question(source, question, entrees)
            source_revision = self._revision_question(source, question, entrees)
        elif origine == "reexamen":
            verrous = self._evenements(source, "verrouillage", entrees=entrees)
            saisie = self.saisie(source)
            if not verrous or saisie is None:
                raise Refus("la copie réexaminée doit avoir été notée et verrouillée")
            points_source = self._points_question(source, question, entrees, provisoire=saisie["points"][question])
            source_revision = [verrous[-1]["sha256"], *self._revision_question(source, question, entrees)]
        else:
            raise Refus("origine de rectification inconnue")
        lignes, revisions = {}, {}
        for copie, cible in cibles.items():
            self._copie(copie)
            if type(cible) is not int or not 0 <= cible <= self.questions[question]:
                raise Refus(f"{copie} : score cible hors barème")
            acquis = self._points_question(copie, question, entrees)
            resultat = max(acquis, cible)
            lignes[copie] = {"acquis": acquis, "cible": cible, "resultat": resultat, "credit": resultat - acquis,
                            "depasse_source": cible > points_source}
            revisions[copie] = self._revision_question(copie, question, entrees)
        apercu = {"source": source, "origine": origine, "question": question, "motif": motif,
                  "points_source": points_source, "cibles": lignes}
        apercu["revision"] = empreinte({"apercu": apercu, "source": source_revision, "cibles": revisions})
        return apercu

    def apercu_harmonisation(self, copie_source, question, cibles, motif, *, origine="reexamen"):
        with self._verrou_lecture():
            return self._apercu_harmonisation(copie_source, question, cibles, motif, origine, self._journal_verifie())

    def confirmer_harmonisation(self, copie_source, question, cibles, motif, *, origine="reexamen", revision_attendue,
                                depassement_confirme=False):
        with self._verrou():
            entrees = self._journal_verifie()
            apercu = self._apercu_harmonisation(copie_source, question, cibles, motif, origine, entrees)
            if revision_attendue != apercu["revision"]:
                raise Refus("l'aperçu a changé ; refaites l'aperçu avant de confirmer")
            depasse_source = any(ligne["depasse_source"] for ligne in apercu["cibles"].values())
            if depasse_source and depassement_confirme is not True:
                raise Refus("Confirmez que vous souhaitez dépasser le score de la copie de référence.")
            changements = {copie: {"avant": v["acquis"], "apres": v["resultat"]}
                           for copie, v in apercu["cibles"].items() if v["credit"]}
            if changements:
                donnees = {"id": apercu["revision"], "origine": origine, "source": copie_source,
                           "question": question, "motif": apercu["motif"], "cibles": changements}
                if depasse_source:
                    donnees["depassement_confirme"] = True
                if origine == "arbitrage":
                    origine_evt = self._evenements(copie_source, "arbitrage", entrees=entrees)
                    donnees["arbitrage_source"] = next(e["sha256"] for e in reversed(origine_evt) if e["question"] == question)
                self._inscrire("harmonisation", copie_source, donnees, question, conserver=True, atomique=True)
            return apercu

    def harmonisations_source(self, source):
        with self._verrou_lecture():
            actes = self._evenements(self._copie(source), "harmonisation", "annulation_harmonisation",
                                     entrees=self._journal_verifie())
            retirees = {e["donnees"]["id"] for e in actes if e["evenement"] == "annulation_harmonisation"}
            return [e["donnees"] for e in actes if e["evenement"] == "harmonisation" and e["donnees"]["id"] not in retirees]

    def annuler_harmonisation(self, source, identifiant, motif):
        source = self._copie(source)
        motif = motif_decision(motif)
        with self._verrou():
            actes = self._evenements(source, "harmonisation", "annulation_harmonisation", entrees=self._journal_verifie())
            historiquement = [e for e in actes if e["donnees"]["id"] == identifiant]
            if not historiquement:
                raise Refus("Harmonisation introuvable pour cette copie de référence.")
            if historiquement[-1]["evenement"] == "annulation_harmonisation":
                raise Refus("Cette harmonisation a déjà été annulée.")
            return self._inscrire("annulation_harmonisation", source, {"id": identifiant, "motif": motif},
                                  historiquement[-1]["question"], conserver=True, atomique=True)
