"""Statistiques locales du groupe sur les bilans dont le visa est courant."""

import csv
from decimal import Decimal, ROUND_HALF_UP
from io import StringIO
from statistics import mean, median

from flask import Response, abort, current_app, render_template

from modele import Refus


INDICATEURS = {"moyenne": "Moyenne", "mediane": "Médiane", "minimum": "Minimum", "maximum": "Maximum"}
ECARTS = {"acceptees": "Hausses acceptées", "refusees": "Hausses refusées", "baisses": "Baisses signalées"}


def relever_statistiques(circuit, copies):
    notes, anomalies = [], []
    ecarts = dict.fromkeys(ECARTS, 0)
    with circuit.lecture_coherente():
        journal = circuit.verifier_chaine_journal()
        if journal:
            return None, journal
        for copie in copies:
            try:
                arbitrage = circuit.lecture_arbitrage(copie)
                if arbitrage is None:
                    continue
                lecture = circuit.lecture_bilan(copie) if all(
                    v["nature"] != "hausse_proposee" or q in arbitrage["decisions"]
                    for q, v in arbitrage["confrontation"]["questions"].items()) else None
            except Refus as erreur:
                anomalies.append(f"{copie} · {erreur}")
                continue
            for decision in arbitrage["decisions"].values():
                ecarts["acceptees" if decision["accepte"] else "refusees"] += 1
            ecarts["baisses"] += sum(v["nature"] == "baisse_signalee" for v in arbitrage["confrontation"]["questions"].values())
            if lecture and lecture["trace"]["complet"]:
                notes.append(lecture["note"])

    sur_20 = [note["note_sur_20"] for note in notes]
    histogramme = [{"debut": n, "fin": n + 2, "effectif": 0} for n in range(0, 20, 2)]
    for valeur in sur_20:
        histogramme[min(9, int(valeur) // 2)]["effectif"] += 1
    return {
        "effectif": len(copies), "traitees": len(notes), "ecarts": ecarts, "histogramme": histogramme,
        "questions": {q: (100 * sum(note["points"][q] for note in notes) / (maximum * len(notes)) if notes and maximum else None)
                      for q, maximum in circuit.questions.items()},
        "moyenne": mean(sur_20) if sur_20 else None, "mediane": median(sur_20) if sur_20 else None,
        "minimum": min(sur_20, default=None), "maximum": max(sur_20, default=None), "anomalies": anomalies,
    }, []


def formater_stat(valeur):
    if valeur is None:
        return ""
    if isinstance(valeur, int):
        return str(valeur)
    return f"{Decimal(str(valeur)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}".replace(".", ",")


def libelle_tranche(tranche):
    debut, fin = tranche["debut"], tranche["fin"]
    return f"{debut} à moins de {fin}" if fin < 20 else f"{debut} à {fin} inclus"


def csv_statistiques(statistiques):
    flux = StringIO(newline="")
    lignes = csv.writer(flux, delimiter=";", lineterminator="\r\n")
    lignes.writerow(("Section", "Indicateur", "Valeur"))
    lignes.writerow(("Effectif", "Copies de l’évaluation", statistiques["effectif"]))
    lignes.writerow(("Effectif", "Bilans validés", statistiques["traitees"]))
    for cle, libelle in INDICATEURS.items():
        lignes.writerow(("Notes", f"{libelle} sur 20", formater_stat(statistiques[cle])))
    for tranche in statistiques["histogramme"]:
        lignes.writerow(("Distribution", libelle_tranche(tranche), tranche["effectif"]))
    for question, valeur in statistiques["questions"].items():
        cellule = "'" + question if question.startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else question
        lignes.writerow(("Réussite par question", cellule, formater_stat(valeur)))
    for cle, libelle in ECARTS.items():
        lignes.writerow(("Vérification", libelle, statistiques["ecarts"][cle]))
    return flux.getvalue().encode("utf-8-sig")


def installer_statistiques(app, circuit, copies):
    app.add_template_filter(formater_stat)
    app.add_template_filter(libelle_tranche)

    @app.get("/statistiques")
    def statistiques_classe():
        if current_app.config["CIRCUIT_DEMO"]:
            abort(404)
        statistiques, journal = relever_statistiques(circuit, copies())
        return render_template("statistiques.html", statistiques=statistiques, journal=journal,
                               indicateurs=INDICATEURS, ecarts=ECARTS)

    @app.get("/statistiques.csv")
    def statistiques_csv():
        if current_app.config["CIRCUIT_DEMO"]:
            abort(404)
        statistiques, journal = relever_statistiques(circuit, copies())
        if journal:
            raise Refus("Vérifiez le journal avant d’exporter les statistiques.")
        return Response(csv_statistiques(statistiques), content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="statistiques_classe.csv"'})
