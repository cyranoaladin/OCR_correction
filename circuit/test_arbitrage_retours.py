import json

from test_app import champ_cache, demo, env, evaluer, jeton  # noqa: F401
from test_edition import bilan_initial


BIBLIOTHEQUE = "/copie/C01/commentaires-types"


def test_arbitrage_met_en_evidence_un_repere_absent_et_garde_le_lien_physique(env):
    base, client = env
    circuit = evaluer(env, points={"1.1": 3, "1.2": 3}, confronter=False)
    resultat = base / "03_corrections" / "C01" / "decisions_finales.json"
    resultat.parent.mkdir(parents=True)
    resultat.write_text(json.dumps({"copie": "C01", "criteres": [
        {"id": "1.1.1", "unites": 4, "preuve": "Preuve à la première page.", "page_pdf": 1},
        {"id": "1.1.2", "unites": 2, "preuve": "(copie fictive)"},
        {"id": "1.2.1", "unites": 4, "preuve": "Page indisponible", "page_pdf": 99},
    ]}))
    circuit.confronter("C01")
    page = client.get("/copie/C01/arbitrage")
    assert page.status_code == 200
    texte = page.get_data(as_text=True)
    assert texte.count('data-preuve-faible') == 2
    assert texte.count('href="#scan-arbitrage"') == 2
    assert 'href="#scan-C01-1"' in texte and 'href="#scan-C01-99"' not in texte
    assert texte.count('aria-keyshortcuts="A R"') == 2
    assert 'data-motif-arbitrage' in texte


def test_bilan_avertit_par_question_et_permet_la_validation(env):
    circuit, client, fichier = bilan_initial(env)
    fichier.write_text(json.dumps({"appreciation": "Bilan fictif.", "questions": [
        {"id": "1.1", "retour": "Le signe est lisible."}, {"id": "1.2", "retour": "  "},
    ]}))
    url = "/copie/C01/bilan"
    page = client.get(url)
    texte = page.get_data(as_text=True)
    assert 'data-retour-manquant="1.2"' in texte
    assert 'data-retour-manquant="1.1"' not in texte
    assert '/copie/C01/retours#retour-2' in texte
    data = {champ: champ_cache(page, champ) for champ in ("csrf", "revision_notation", "empreinte_bilan")}
    assert client.post("/copie/C01/valider-bilan", data=data).status_code == 303
    assert circuit.tracabilite("C01")["complet"]
    assert 'data-retour-manquant' not in client.get(url).get_data(as_text=True)
    restitution = client.get("/copie/C01/restitution").get_data(as_text=True)
    assert "Les points ont été comparés" in restitution and "Il a confronté" not in restitution


def test_bibliotheque_privee_editable_protege_sa_revision(env):
    _, client, _ = bilan_initial(env)
    page = client.get(BIBLIOTHEQUE)
    jetons = {champ: champ_cache(page, champ) for champ in ("csrf", "revision")}
    texte = "Commentaire privé <exemple>."
    formulaire = {**jetons, "action": "ajouter", "texte": texte, "questions": "1.2"}
    assert client.post(BIBLIOTHEQUE, data={**formulaire, "csrf": ""}).status_code == 400
    assert client.post(BIBLIOTHEQUE, data={**formulaire, "questions": "9.9"}).status_code == 409
    assert client.post(BIBLIOTHEQUE, data=formulaire).status_code == 303
    assert client.post(BIBLIOTHEQUE, data=formulaire).status_code == 409
    fichier = env[0] / "prive" / "commentaires_types.json"
    [commentaire] = json.loads(fichier.read_bytes())
    assert commentaire["texte"] == texte and commentaire["questions"] == ["1.2"]
    actualisation = client.get(BIBLIOTHEQUE, query_string={"format": "json"})
    assert actualisation.json["commentaires"] == [commentaire]
    assert actualisation.headers["Cache-Control"] == "no-store"
    assert client.get(BIBLIOTHEQUE + "?format=json", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    edition = client.get("/copie/C01/retours").get_data(as_text=True)
    assert "Commentaire privé &lt;exemple&gt;." in edition and "data-inserer-commentaire" in edition
    assert "Commentaire privé" not in client.get("/copie/C01/restitution").get_data(as_text=True)
    assert client.get("/prive/commentaires_types.json").status_code == 404

    revision = champ_cache(client.get(BIBLIOTHEQUE), "revision")
    modification = {**jetons, "action": "modifier", "revision": revision, "identifiant": commentaire["id"], "texte": "Texte retouché."}
    assert client.post(BIBLIOTHEQUE, data=modification).status_code == 303
    assert json.loads(fichier.read_bytes())[0]["texte"] == "Texte retouché."
    assert client.post(BIBLIOTHEQUE, data={**modification, "action": "supprimer"}).status_code == 409
    revision = champ_cache(client.get(BIBLIOTHEQUE), "revision")
    assert client.post(BIBLIOTHEQUE, data={**modification, "revision": revision, "action": "supprimer"}).status_code == 303
    assert json.loads(fichier.read_bytes()) == []


def test_bibliotheque_illisible_n_empeche_pas_la_redaction(env):
    _, client, _ = bilan_initial(env)
    fichier = env[0] / "prive" / "commentaires_types.json"
    fichier.write_text("[corrompu")
    edition = client.get("/copie/C01/retours")
    assert edition.status_code == 200
    assert "La bibliothèque de commentaires est illisible" in edition.get_data(as_text=True)
    assert client.get(BIBLIOTHEQUE).status_code == 409
    assert fichier.read_text() == "[corrompu"


def test_bibliotheque_absente_de_la_demonstration(demo):
    _, client = demo
    assert client.get(BIBLIOTHEQUE, base_url="https://labomaths.tn").status_code == 404
