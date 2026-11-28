"""Aperçu local des informations destinées à l'élève."""

from flask import abort, render_template

from modele import Refus


def installer_restitution(app, circuit, copie_ou_404, pages_copie):
    @app.get("/copie/<copie>/restitution")
    def apercu_eleve(copie):
        if app.config["CIRCUIT_DEMO"]:
            abort(404)
        copie_ou_404(copie)
        try:
            lecture = circuit.lecture_bilan(copie)
        except Refus as erreur:
            return render_template("restitution.html", copie=copie, blocage=str(erreur)), 409
        bilan, note, trace = lecture["bilan"], lecture["note"], lecture["trace"]
        retours = {question["id"]: question.get("retour") for question in (bilan or {}).get("questions", [])}
        questions = [
            {"id": q, "points": note["points"][q], "maximum": maximum, "retour": retours.get(q)}
            for q, maximum in circuit.questions.items()
        ]
        if trace["complet"]:
            statut = "Bilan validé"
        elif lecture["deja_valide"]:
            statut = "Validation à renouveler"
        elif bilan is not None:
            statut = "Bilan à valider"
        else:
            statut = "Bilan à préparer"
        return render_template(
            "restitution.html", copie=copie, pages=pages_copie(copie), note=note, bilan=bilan, trace=trace,
            statut=statut, questions=questions, erreur_bilan=lecture["erreur_bilan"],
        ), 409 if lecture["erreur_bilan"] else 200
