"""Parcours HTTP de rédaction et de retouche du bilan."""

import json

from test_app import champ_cache, demo, env, evaluer  # noqa: F401 - fixtures partagées


def bilan_initial(env):
    base, client = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "Justification relue.")
    dossier = base / "04_bilans" / "C01"
    dossier.mkdir(parents=True)
    return circuit, client, dossier / "bilan.json"


def donnees_edition(client, **retouches):
    page = client.get("/copie/C01/retours")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'data-editer-retours' in html
    assert 'name="retour_1.1"' in html and 'name="retour_1.2"' in html
    assert 'name="points_par_question"' not in html and 'name="note_sur_20"' not in html
    jetons = {champ: champ_cache(page, champ) for champ in ("csrf", "empreinte_bilan", "revision_notation")}
    return {**jetons, "appreciation": "Bon travail.", "retour_1.1": "Prolonge la justification.",
            "retour_1.2": "", "plan_de_travail": "Reprendre la preuve.\n\nRédiger la conclusion.", **retouches}


def test_edition_cree_un_bilan_depuis_les_points_definitifs(env):
    circuit, client, fichier = bilan_initial(env)
    assert not fichier.exists()
    note_initiale = circuit.note_finale("C01")
    page = client.get("/copie/C01/bilan")
    assert 'data-modifier-retours' in page.get_data(as_text=True)
    donnees = donnees_edition(client, note_sur_20="20")
    assert donnees["empreinte_bilan"] == "absent"

    reponse = client.post("/copie/C01/retours", data=donnees)
    assert reponse.status_code == 303 and reponse.location == "/copie/C01/bilan"
    bilan = json.loads(fichier.read_text())
    assert bilan["appreciation"] == "Bon travail."
    assert "note_sur_20" not in bilan and circuit.note_finale("C01") == note_initiale
    assert bilan["plan_de_travail"] == ["Reprendre la preuve.", "Rédiger la conclusion."]
    assert circuit.tracabilite("C01")["validation_bilan"] is None


def test_bilan_guide_la_redaction_puis_la_relecture_et_l_apercu(env):
    circuit, client, fichier = bilan_initial(env)
    html = client.get("/copie/C01/bilan").get_data(as_text=True)
    assert 'data-action-bilan="rediger"' in html

    fichier.write_text(json.dumps({"appreciation": "Bilan rédigé."}), encoding="utf-8")
    html = client.get("/copie/C01/bilan").get_data(as_text=True)
    assert 'href="#validation-bilan" data-action-bilan="relire"' in html
    assert 'id="validation-bilan"' in html

    circuit.valider_bilan("C01")
    html = client.get("/copie/C01/bilan").get_data(as_text=True)
    assert 'data-action-bilan="apercu"' in html
    assert 'data-action-bilan="relire"' not in html


def test_editeur_affiche_les_points_sans_champ_de_note_et_indique_les_sections(env):
    circuit, client, _ = bilan_initial(env)
    html = client.get("/copie/C01/retours").get_data(as_text=True)
    assert 'aria-label="Sections des retours"' in html
    assert 'href="#editer-questions"' in html
    assert 'href="#editer-plan"' in html
    points = circuit.note_finale("C01")["points"]["1.1"]
    pts = client.application.jinja_env.filters["pts"]
    assert f'data-points-retenus="1.1">{pts(points)} / {pts(circuit.questions["1.1"])}' in html
    assert 'name="points_1.1"' not in html
    assert 'data-retours-etat' in html


def test_edition_preserve_les_anciens_retours_structures_sans_les_publier(env):
    circuit, client, fichier = bilan_initial(env)
    ancien_retour = {"interne": "Témoin interne de question."}
    ancienne_annotation = {"texte": {"interne": "Témoin interne d’annotation."}, "page": 1}
    bilan = {"appreciation": "Travail à poursuivre.", "questions": [{"id": "1.1", "retour": ancien_retour}],
             "annotations": [ancienne_annotation]}
    fichier.write_text(json.dumps(bilan), encoding="utf-8")
    circuit.valider_bilan("C01")
    html = client.get("/copie/C01/retours").get_data(as_text=True)
    assert "Témoin interne" not in html
    donnees = donnees_edition(client, appreciation=bilan["appreciation"], retour_1_2="", annotation_0="",
                             plan_de_travail="")
    donnees["retour_1.1"] = ""
    octets = fichier.read_bytes()
    assert client.post("/copie/C01/retours", data=donnees).status_code == 303
    assert fichier.read_bytes() == octets
    assert "Témoin interne" not in client.get("/copie/C01/restitution").get_data(as_text=True)

    donnees["retour_1.1"] = "Nouvelle explication."
    donnees["annotation_0"] = "Nouveau conseil."
    assert client.post("/copie/C01/retours", data=donnees).status_code == 303
    retouche = json.loads(fichier.read_text(encoding="utf-8"))
    assert retouche["questions"][0]["retour"] == "Nouvelle explication."
    assert retouche["annotations"][0] == {"texte": "Nouveau conseil.", "page": 1}


def test_bilan_illisible_oriente_vers_le_fichier_sans_proposer_un_editeur_bloque(env):
    _, client, fichier = bilan_initial(env)
    fichier.write_text('{"appreciation":', encoding="utf-8")
    page = client.get("/copie/C01/bilan")
    html = page.get_data(as_text=True)
    assert page.status_code == 409
    assert 'data-modifier-retours' not in html
    assert '04_bilans/C01/bilan.json' in html
    assert 'Actualiser le bilan' in html


def test_edition_inchangee_avec_fins_de_ligne_chrome_garde_le_visa(env):
    circuit, client, fichier = bilan_initial(env)
    original = {"appreciation": "Premier\nSecond", "questions": [{"id": "1.1", "retour": "Un\nDeux"}],
                "annotations": [{"page": 1, "texte": "Vue\nMarge"}]}
    fichier.write_text(json.dumps(original), encoding="utf-8")
    visa = circuit.valider_bilan("C01")
    donnees = donnees_edition(client, appreciation="Premier\r\nSecond", annotation_0="Vue\r\nMarge",
                             plan_de_travail="")
    donnees["retour_1.1"] = "Un\r\nDeux"
    octets = fichier.read_bytes()
    assert client.post("/copie/C01/retours", data=donnees).status_code == 303
    assert fichier.read_bytes() == octets
    assert circuit.tracabilite("C01")["validation_bilan"] == visa["horodatage"]


def test_edition_erreur_conserve_saisie_sans_ecraser_un_bilan_plus_recent(env):
    _, client, fichier = bilan_initial(env)
    fichier.write_text(json.dumps({"appreciation": "Première appréciation."}), encoding="utf-8")
    donnees = donnees_edition(client, appreciation="Mon texte non enregistré.")
    courant = {"appreciation": "Appréciation mise à jour ailleurs."}
    fichier.write_text(json.dumps(courant), encoding="utf-8")

    reponse = client.post("/copie/C01/retours", data=donnees)
    assert reponse.status_code == 409
    html = reponse.get_data(as_text=True)
    assert "Mon texte non enregistré." in html
    assert 'data-brouillon-modifie="true"' in html
    assert json.loads(fichier.read_text()) == courant


def test_edition_annotation_conserve_le_repere_et_invalide_le_visa(env):
    circuit, client, fichier = bilan_initial(env)
    annotation = {"page": 1, "y_pct": 27, "critere": "1.1.1", "ancre": "Transition", "texte": "Avant."}
    fichier.write_text(json.dumps({"appreciation": "Texte initial.", "annotations": [annotation]}), encoding="utf-8")
    circuit.valider_bilan("C01")
    donnees = donnees_edition(client, annotation_0="Après la relecture.")

    assert client.post("/copie/C01/retours", data=donnees).status_code == 303
    assert json.loads(fichier.read_text())["annotations"] == [{**annotation, "texte": "Après la relecture."}]
    assert circuit.tracabilite("C01")["validation_bilan"] is None


def test_edition_absente_de_la_demonstration(demo):
    _, client = demo
    assert client.get("/copie/C01/retours", base_url="https://labomaths.tn").status_code == 404
    assert client.post("/copie/C01/retours", base_url="https://labomaths.tn").status_code == 403


def test_edition_necrit_pas_sans_jeton_csrf(env):
    _, client, fichier = bilan_initial(env)
    donnees = donnees_edition(client)
    donnees.pop("csrf")
    assert client.post("/copie/C01/retours", data=donnees).status_code == 400
    assert not fichier.exists()


def test_edition_recalcule_le_bilan_apres_la_derniere_annulation_d_harmonisation(env):
    circuit, client, fichier = bilan_initial(env)
    copie = "C01"
    note_avant = circuit.note_finale(copie)
    fichier.write_text(json.dumps({"appreciation": "Bilan initial.", "points_par_question": note_avant["points"],
                                   "note_sur_20": note_avant["note_sur_20"]}), encoding="utf-8")
    motif = "Crédit confirmé après lecture de la copie."
    cibles = {copie: 7}
    apercu = circuit.apercu_harmonisation(copie, "1.1", cibles, motif)
    circuit.confirmer_harmonisation(copie, "1.1", cibles, motif, revision_attendue=apercu["revision"],
                                    depassement_confirme=True)
    url_retours = f"/copie/{copie}/retours"
    url_bilan = f"/copie/{copie}/bilan"
    assert client.post(url_retours, data=donnees_edition(client)).status_code == 303
    apres_harmonisation = fichier.read_bytes()
    assert json.loads(apres_harmonisation)["points_par_question"]["1.1"] == 7
    url_validation = f"/copie/{copie}/valider-bilan"
    bilan = client.get(url_bilan)
    champs = ("csrf", "empreinte_bilan", "revision_notation")
    ancien_visa = {champ: champ_cache(bilan, champ) for champ in champs}
    assert client.post(url_validation, data=ancien_visa).status_code == 303
    ancien_formulaire = donnees_edition(client, appreciation="Brouillon resté ouvert dans un autre onglet.")

    assert client.post("/harmonisation/annuler", data={"csrf": ancien_visa["csrf"], "source": copie,
                       "harmonisation": apercu["revision"], "motif": "Crédit retiré après nouvelle lecture."}).status_code == 303
    retours_obsoletes = client.post(url_retours, data=ancien_formulaire)
    assert retours_obsoletes.status_code == 409
    assert "notation a été modifiée" in retours_obsoletes.get_data(as_text=True)
    assert client.post(url_validation, data=ancien_visa).status_code == 409
    assert fichier.read_bytes() == apres_harmonisation
    assert circuit.note_finale(copie)["points"] == note_avant["points"]
    points_verrouilles = circuit.saisie(copie)["points"]
    assert all(points >= points_verrouilles[question] for question, points in note_avant["points"].items())

    bilan = client.get(url_bilan)
    assert 'data-modifier-retours' in bilan.get_data(as_text=True)
    champs_actuels = donnees_edition(client, appreciation="Bilan actualisé après annulation.")
    assert client.post(url_retours, data=champs_actuels).status_code == 303
    actualise = json.loads(fichier.read_bytes())
    assert actualise["points_par_question"] == note_avant["points"]
    assert actualise["note_sur_20"] == note_avant["note_sur_20"]
    bilan_actualise = client.get(url_bilan)
    assert client.post(url_validation, data={champ: champ_cache(bilan_actualise, champ) for champ in champs}).status_code == 303
    assert client.get(f"/copie/{copie}/restitution").status_code == 200
    assert circuit.tracabilite(copie)["complet"]
