"""Revue locale d’une classe et comparaison des copies en lecture seule."""
from flask import abort, current_app, render_template, request, url_for

def _lignes_revue(matrice, noms):
    lignes = []
    for copie, etat in matrice.items():
        cellules = etat["cellules"]
        points = [cellule["points"] for cellule in cellules.values()]
        total = sum(points) if all(valeur is not None for valeur in points) else None
        provisoire = any(cellule["etat"] in {"saisie", "attente"} for cellule in cellules.values())
        lignes.append({"copie": copie, "nom": noms.get(copie), **etat, "total": total, "provisoire": provisoire})
    return lignes


def _fiche_comparaison(base, ligne, question, cibles):
    copie = ligne["copie"]
    dossier = base / "01_pages" / copie
    pages = sorted(f.name for f in dossier.glob("p[0-9][0-9]_vue.jpg") if f.is_file() and not f.is_symlink())
    cellule = ligne["cellules"][question]
    lien = None
    if copie in cibles:
        origine = "arbitrage" if cellule["hausse_acceptee"] else "reexamen"
        lien = url_for("harmonisation", source=copie, question=question, origine=origine, cibles=cibles)
    return {**ligne, "pages": pages, "cellule": cellule, "harmonisation": lien}


def _trier_lignes(lignes, tri, ordre):
    if tri.startswith("q:"):
        question = tri[2:]
        valeurs = [(ligne["cellules"][question]["points"], ligne) for ligne in lignes]
    else:
        valeurs = [(ligne[tri], ligne) for ligne in lignes]
    presentes = sorted((paire for paire in valeurs if paire[0] is not None), key=lambda paire: paire[0], reverse=ordre == "desc")
    return [ligne for _, ligne in presentes] + [ligne for valeur, ligne in valeurs if valeur is None]


def installer_revue(app, circuit, copies, noms):
    @app.get("/revue")
    def revue_classe():
        if current_app.config.get("CIRCUIT_DEMO", False):
            abort(404)
        codes = copies()
        question = request.args.get("question") or next(iter(circuit.questions), "")
        gauche = request.args.get("gauche", "")
        droite = request.args.get("droite", "")
        tri = request.args.get("tri", "copie")
        ordre = request.args.get("ordre", "asc")
        if tri not in {"copie", "total", *(f"q:{q}" for q in circuit.questions)} or ordre not in {"asc", "desc"}:
            abort(400, "Tri inconnu pour la revue de classe.")
        if question and question not in circuit.questions:
            abort(400, "Question absente du barème.")
        selection = request.args.getlist("copies") or [copie for copie in (gauche, droite) if copie]
        if len(selection) > 6 or len(selection) != len(set(selection)):
            abort(400, "Choisissez au plus six copies différentes.")
        if any(copie not in codes for copie in selection):
            abort(404, "Copie absente de cette évaluation.")
        matrice, journal = circuit.instantane_revue(codes)
        lignes = _lignes_revue(matrice, noms())
        comparaison = []
        if question and len(selection) >= 2:
            par_copie = {ligne["copie"]: ligne for ligne in lignes}
            cibles = [copie for copie in selection if par_copie[copie]["cellules"][question]["etat"] == "acquis"]
            comparaison = [_fiche_comparaison(circuit.base, par_copie[copie], question, cibles)
                           for copie in selection]
        return render_template(
            "revue.html", questions=circuit.questions, question=question, lignes=_trier_lignes(lignes, tri, ordre),
            selection=selection, comparaison=comparaison, journal=journal, tri=tri, ordre=ordre,
            maximum=circuit.max_unites,
        )
