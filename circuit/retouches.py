"""Mise en forme des champs de texte transmis à la retouche du bilan."""

from modele import Refus


def texte_plan(item):
    if isinstance(item, dict):
        for cle in ("texte", "conseil"):
            if isinstance(item.get(cle), str) and item[cle]:
                return item[cle]
        return " · ".join(valeur for valeur in item.values() if isinstance(valeur, str))
    return item if isinstance(item, str) else str(item)


def texte_editable(valeur):
    return valeur.replace("\r\n", "\n").replace("\r", "\n") if isinstance(valeur, str) else ""


def _retoucher_plan(initial, textes):
    resultat = []
    for i, texte in enumerate(textes):
        item = initial[i] if i < len(initial) else None
        if i < len(initial) and texte == texte_plan(item):
            resultat.append(item)
        elif isinstance(item, dict):
            cle = "conseil" if not item.get("texte") and "conseil" in item else "texte"
            resultat.append({**item, cle: texte})
        else:
            resultat.append(texte)
    return resultat


def _liste_de_textes(valeurs):
    return isinstance(valeurs, list) and all(isinstance(texte, str) for texte in valeurs)


def _retoucher(bilan, champs, questions):
    if not isinstance(champs, dict) or set(champs) != {"appreciation", "retours", "annotations", "plan_de_travail"}:
        raise Refus("champs du bilan inattendus")
    appreciation, retours = champs["appreciation"], champs["retours"]
    annotations, plan = champs["annotations"], champs["plan_de_travail"]
    if not isinstance(appreciation, str) or not isinstance(retours, dict) or set(retours) - questions.keys():
        raise Refus("appréciation ou question du bilan invalide")
    if any(not isinstance(texte, str) for texte in retours.values()) or not _liste_de_textes(plan):
        raise Refus("retour ou plan de travail invalide")
    if not _liste_de_textes(annotations) or len(annotations) != len(bilan.get("annotations", [])):
        raise Refus("la liste des annotations ne correspond plus au bilan")

    resultat = bilan.copy()
    if texte_editable(appreciation) != texte_editable(bilan.get("appreciation")):
        resultat["appreciation"] = appreciation
    lignes = bilan.get("questions", [])
    existantes = {ligne["id"] for ligne in lignes}
    if retours:
        questions_retouchees = [
            {**ligne, "retour": retours[ligne["id"]]}
            if ligne["id"] in retours and texte_editable(retours[ligne["id"]]) != texte_editable(ligne.get("retour")) else ligne
            for ligne in lignes
        ]
        questions_retouchees.extend({"id": q, "retour": retours[q]}
                                    for q in questions if q not in existantes and retours.get(q))
        if questions_retouchees or "questions" in bilan:
            resultat["questions"] = questions_retouchees
    if "annotations" in bilan:
        resultat["annotations"] = [
            {**annotation, "texte": texte} if texte_editable(texte) != texte_editable(annotation.get("texte")) else annotation
            for annotation, texte in zip(bilan["annotations"], annotations)
        ]
    if plan or "plan_de_travail" in bilan:
        resultat["plan_de_travail"] = _retoucher_plan(bilan.get("plan_de_travail", []), plan)
    return resultat


def lecture_retours(circuit, copie, *, avec_points=False):
    return circuit.lecture_retours(copie, avec_points=avec_points)


def enregistrer_retours(circuit, copie, champs, *, empreinte_attendue, revision_attendue):
    def construire(bilan):
        return _retoucher(bilan, champs, circuit.questions)

    return circuit.modifier_bilan(copie, construire, empreinte_attendue=empreinte_attendue,
                                 revision_attendue=revision_attendue)
