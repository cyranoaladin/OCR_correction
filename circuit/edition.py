"""Formulaire local de rédaction et de révision des retours."""

import re

from flask import abort, flash, jsonify, redirect, render_template, request, url_for

from commentaires_types import TEXTE_MAX, lire_commentaires, modifier_commentaires
from modele import Refus
from retouches import enregistrer_retours, lecture_retours, texte_editable, texte_plan


CHAMP_ANNOTATION = re.compile(r"annotation_(0|[1-9][0-9]{0,5})")


def _lecture_formulaire(questions):
    donnees = request.form
    annotations = {}
    for nom in donnees:
        repere = CHAMP_ANNOTATION.fullmatch(nom)
        if repere:
            annotations[int(repere[1])] = texte_editable(donnees[nom])
    return {
        "appreciation": texte_editable(donnees.get("appreciation")),
        "retours": {question: texte_editable(donnees.get(f"retour_{question}")) for question in questions},
        "annotations": annotations,
        "plan_de_travail": donnees.get("plan_de_travail", ""),
    }


def installer_edition(app, circuit, copie_ou_404, identification):
    def ecran(copie, valeurs, annotations, empreinte, revision, points, erreur=None):
        erreur_commentaires = None
        revision_commentaires = None
        try:
            commentaires, revision_commentaires = lire_commentaires(circuit)
        except Refus as diagnostic:
            commentaires = []
            erreur_commentaires = str(diagnostic)
        return render_template(
            "editer_retours.html", **identification(copie), questions=circuit.questions,
            valeurs=valeurs, annotations=annotations, empreinte_bilan=empreinte,
            revision_notation=revision, points=points, erreur=erreur,
            commentaires_types=commentaires, erreur_commentaires=erreur_commentaires,
            revision_commentaires=revision_commentaires,
        ), 409 if erreur else 200

    @app.route("/copie/<copie>/retours", methods=["GET", "POST"])
    def modifier_retours(copie):
        if app.config["CIRCUIT_DEMO"]:
            abort(404)
        copie_ou_404(copie)
        if request.method != "POST":
            lecture = lecture_retours(circuit, copie, avec_points=True)
            bilan = lecture["bilan"]
            annotations = bilan.get("annotations", [])
            valeurs = {
                "appreciation": bilan.get("appreciation", ""),
                "retours": {question["id"]: texte_editable(question.get("retour")) for question in bilan.get("questions", [])},
                "annotations": {indice: texte_editable(annotation.get("texte")) for indice, annotation in enumerate(annotations)},
                "plan_de_travail": "\n".join(texte_plan(item) for item in bilan.get("plan_de_travail", [])),
            }
            return ecran(copie, valeurs, dict(enumerate(annotations)), lecture["empreinte_bilan"],
                         lecture["revision_note"], lecture["points"])

        valeurs = _lecture_formulaire(circuit.questions)
        empreinte = request.form.get("empreinte_bilan", "")
        revision = request.form.get("revision_notation", "")
        indices = sorted(valeurs["annotations"])
        try:
            if not empreinte or not revision:
                raise Refus("Relisez la version actuelle des retours avant de les enregistrer.")
            if indices != list(range(len(indices))):
                raise Refus("Le formulaire des annotations est incomplet.")
            champs = {
                **valeurs,
                "annotations": [valeurs["annotations"][indice] for indice in indices],
                "plan_de_travail": [ligne for ligne in valeurs["plan_de_travail"].splitlines() if ligne.strip()],
            }
            enregistrer_retours(circuit, copie, champs, empreinte_attendue=empreinte, revision_attendue=revision)
        except Refus as erreur:
            diagnostic = str(erreur)
            annotations = {}
            points = {}
            try:
                lecture = lecture_retours(circuit, copie, avec_points=True)
            except Refus as lecture_impossible:
                if str(lecture_impossible) != diagnostic:
                    diagnostic = f"{diagnostic} — {lecture_impossible}"
            else:
                if lecture["empreinte_bilan"] == empreinte:
                    annotations = dict(enumerate(lecture["bilan"].get("annotations", [])))
                if lecture["revision_note"] == revision:
                    points = lecture["points"]
            return ecran(copie, valeurs, annotations, empreinte, revision, points, erreur=diagnostic)
        flash("Retours enregistrés. Relisez le bilan avant de le valider.")
        return redirect(url_for("bilan", copie=copie), code=303)

    @app.route("/copie/<copie>/commentaires-types", methods=["GET", "POST"])
    def commentaires_types(copie):
        if app.config["CIRCUIT_DEMO"]:
            abort(404)
        if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
            abort(403)
        copie_ou_404(copie)
        erreur = None
        ajouts = {"texte": "", "questions": []}
        if request.method == "POST":
            action = request.form.get("action")
            texte = request.form.get("texte", "")
            questions = request.form.getlist("questions")
            if action == "ajouter":
                ajouts = {"texte": texte, "questions": questions}
            try:
                modifier_commentaires(circuit, revision=request.form.get("revision"), action=action,
                                      identifiant=request.form.get("identifiant"), texte=texte, questions=questions)
            except Refus as diagnostic:
                erreur = str(diagnostic)
            else:
                flash("Bibliothèque de commentaires mise à jour.")
                return redirect(url_for("commentaires_types", copie=copie, actualisee="oui"), code=303)
        commentaires, revision = [], None
        try:
            commentaires, revision = lire_commentaires(circuit)
        except Refus as diagnostic:
            erreur = str(diagnostic)
        if request.method == "GET" and request.args.get("format") == "json":
            return jsonify(commentaires=commentaires, revision=revision, erreur=erreur), 409 if erreur else 200
        return render_template("commentaires_types.html", **identification(copie), questions=circuit.questions,
                               commentaires=commentaires, revision=revision, limite=TEXTE_MAX,
                               erreur=erreur, ajouts=ajouts, actualisee=request.args.get("actualisee") == "oui"), 409 if erreur else 200
