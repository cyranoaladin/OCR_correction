"""Données d'une copie pour l'espace élève, quand elle a suivi le circuit « enseignant d'abord » en entier."""
from modele import Circuit, Refus


def bloc_portail(base, copie, circuit=None):
    """Note finale, points par question et traçabilité ; refus si une étape manque ou si l'ordre n'est pas respecté."""
    c = circuit or Circuit(base)
    lecture = c.lecture_bilan(copie)
    t = lecture["trace"]
    if t is None or not t["complet"]:
        raise Refus(f"{copie} : circuit incomplet, rien à publier")
    n = lecture["note"]
    return {"note": n["note_sur_20"], "points_par_question": n["points"], "circuit": t}
