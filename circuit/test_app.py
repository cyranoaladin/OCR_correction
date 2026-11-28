"""Page locale du professeur : saisie, verrouillage, arbitrage des hausses, validation du bilan."""
import json
import os
import re
import time
from datetime import datetime

import pytest
from flask import template_rendered

from app import creer_app
from modele import Circuit
from test_modele import BAREME, Horloge


@pytest.fixture
def env(tmp_path):
    (tmp_path / "00_references").mkdir()
    (tmp_path / "00_references" / "bareme_valide.json").write_text(json.dumps(BAREME))
    (tmp_path / "01_pages" / "C01").mkdir(parents=True)
    (tmp_path / "01_pages" / "C01" / "p01_vue.jpg").write_bytes(b"\xff\xd8\xff fausse image")
    (tmp_path / "prive").mkdir()
    (tmp_path / "prive" / "correspondance.json").write_text(json.dumps({"copies": {"C01": {"nom": "ALPHA Alice"}}}))
    horloge = Horloge()
    app = creer_app(tmp_path, horloge=horloge)
    app.config.update(TESTING=True, HORLOGE_TEST=horloge)
    return tmp_path, app.test_client()


def champ_cache(page, nom):
    assert page.status_code == 200
    champ = re.search(fr'name="{nom}" value="([^"]+)"'.encode(), page.data)
    assert champ is not None, f"Champ absent : {nom}"
    return champ.group(1).decode()


def jeton(client, url):
    return champ_cache(client.get(url), "csrf")


def champs_verification(client):
    page = client.get("/copie/C01")
    return {nom: champ_cache(page, nom) for nom in ("csrf", "revision_verification")}


def saisir(client, points=("1", "1,5"), verrouiller=True):
    page = client.get("/copie/C01")
    jetons = {nom: champ_cache(page, nom) for nom in ("csrf", "revision")}
    r = client.post("/copie/C01/saisie", data={**jetons, "points_1.1": points[0], "points_1.2": points[1], "commentaire_1.1": "signe non justifié"})
    assert r.status_code == 303
    if verrouiller:
        confirmation = client.get("/copie/C01/confirmation-verrouillage")
        donnees = {nom: champ_cache(confirmation, nom) for nom in ("csrf", "revision")}
        assert client.post("/copie/C01/verrouiller", data=donnees).status_code == 303


def ia(base, unites, copie="C01"):
    d = base / "03_corrections" / copie
    d.mkdir(parents=True, exist_ok=True)
    f = d / "decisions_finales.json"
    f.write_text(json.dumps({"copie": copie, "criteres": [{"id": c, "unites": u, "preuve": "f'(x) < 0", "justification": "signe établi en 1.1"}
                                          for c, u in unites.items()]}))
    os.utime(f, (time.time() + 3600,) * 2)


@pytest.fixture
def vues(env):
    contextes = []

    def recevoir(sender, template, context, **extra):
        contextes.append(context)

    with template_rendered.connected_to(recevoir, env[1].application):
        yield contextes


def evaluer(env, points=None, *, confronter=False):
    base, client = env
    circuit = Circuit(base, horloge=client.application.config["HORLOGE_TEST"])
    circuit.enregistrer_saisie("C01", points or {"1.1": 4, "1.2": 6}, {})
    circuit.verrouiller("C01")
    if confronter:
        ia(base, {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
        circuit.confronter("C01")
    return circuit


def test_tableau_filtre_sans_masquer_alerte_du_journal(env, vues):
    base, c = env
    (base / "01_pages" / "C02").mkdir()
    circuit = evaluer(env)
    journal = json.loads(circuit.journal.read_text().splitlines()[-1])
    journal["empreinte"] = "0" * 64
    with circuit.journal.open("a") as f:
        f.write(json.dumps(journal) + "\n")
    page = c.get("/?etat=a_noter")
    assert page.status_code == 200 and "Actions suspendues" in page.get_data(as_text=True)
    vue = vues[-1]
    assert vue["filtre"] == "a_noter" and vue["total"] == 2 and vue["journal"]
    assert [ligne["copie"] for ligne in vue["lignes"]] == ["C02"]
    assert vue["lignes"][0]["action_url"] is None


def test_etat_verification_disponible_puis_arbitrage(env, vues):
    base, c = env
    circuit = evaluer(env)
    c.get("/")
    assert vues[-1]["lignes"][0]["code"] == "attente_ia"
    ia(base, {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    c.get("/")
    assert vues[-1]["lignes"][0]["code"] == "verification_disponible"
    circuit.confronter("C01")
    c.get("/")
    ligne = vues[-1]["lignes"][0]
    assert ligne["code"] == "arbitrage" and ligne["en_attente"] == 1
    assert ligne["action_url"] == "/copie/C01/arbitrage"


def test_tableau_compte_une_note_nulle(env, vues):
    base, c = env
    circuit = evaluer(env, {"1.1": 0, "1.2": 0})
    ia(base, {"1.1.1": 0, "1.1.2": 0, "1.2.1": 0})
    circuit.confronter("C01")
    assert "0,00" in c.get("/").data.decode()
    ligne = vues[-1]["lignes"][0]
    assert ligne["code"] == "bilan_a_relire" and ligne["note"]["note_sur_20"] == 0
    assert ligne["action_url"] == "/copie/C01/bilan"


def test_tableau_distingue_arbitrage_altere(env, vues):
    base, c = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "preuve vérifiée")
    arbitrages = circuit.dossier / "arbitrages" / "C01.json"
    contenu = json.loads(arbitrages.read_text())
    contenu["1.1"]["accepte"] = False
    arbitrages.write_text(json.dumps(contenu))
    c.get("/")
    assert vues[-1]["lignes"][0]["code"] == "alteree"


def test_saisie_invalide_conserve_points_et_commentaires(env, vues):
    base, c = env
    r = c.post("/copie/C01/saisie", data={
        "csrf": jeton(c, "/copie/C01"), "points_1.1": "faux", "points_1.2": "0",
        "commentaire_1.1": "preuve examinée", "commentaire_1.2": "zéro volontaire",
    })
    assert r.status_code == 400
    vue = vues[-1]
    assert vue["valeurs"] == {"1.1": "faux", "1.2": "0"}
    assert vue["commentaires"] == {"1.1": "preuve examinée", "1.2": "zéro volontaire"}
    assert set(vue["erreurs"]) == {"1.1"}
    brouillon = Circuit(base).saisie("C01")
    assert brouillon["points"] == {"1.2": 0}
    assert brouillon["a_corriger"] == {"1.1": "faux"}


def test_verrouillage_sans_revision_refuse(env):
    base, c = env
    saisir(c, verrouiller=False)
    r = c.post("/copie/C01/verrouiller", data={"csrf": jeton(c, "/copie/C01")})
    assert r.status_code == 409
    assert not Circuit(base).est_verrouillee("C01")


def test_confirmation_verrouillage_caduque_apres_autre_saisie(env, vues):
    base, c = env
    saisir(c, verrouiller=False)
    assert c.get("/copie/C01/confirmation-verrouillage").status_code == 200
    revision = vues[-1]["revision"]
    saisir(c, points=("0", "1,5"), verrouiller=False)
    r = c.post("/copie/C01/verrouiller", data={"csrf": jeton(c, "/copie/C01"), "revision": revision})
    assert r.status_code == 409
    circuit = Circuit(base)
    assert not circuit.est_verrouillee("C01") and circuit.saisie("C01")["points"]["1.1"] == 0


def test_saisie_partielle_puis_preparation_de_verrouillage(env, vues):
    _, c = env
    saisir(c, points=("0", ""), verrouiller=False)
    c.get("/copie/C01")
    assert vues[-1]["renseignees"] == 1 and vues[-1]["valeurs"]["1.1"] == "0"
    assert c.get("/copie/C01/confirmation-verrouillage").status_code == 409
    page = c.get("/copie/C01")
    r = c.post("/copie/C01/saisie", data={
        "csrf": champ_cache(page, "csrf"), "revision": champ_cache(page, "revision"), "points_1.1": "0", "points_1.2": "1,5",
        "action": "preparer_verrouillage",
    })
    assert r.status_code == 303 and r.location == "/copie/C01/confirmation-verrouillage"
    assert c.get(r.location).status_code == 200
    assert vues[-1]["total_unites"] == 6


def test_arbitrage_qualifie_les_preuves_et_les_hausses_ouvertes(env, vues):
    _, c = env
    evaluer(env, confronter=True)
    assert c.get("/copie/C01/arbitrage").status_code == 200
    vue = vues[-1]
    assert vue["en_attente"] == 1 and not vue["bilan_disponible"]
    assert vue["detail"]["1.1"][0]["justification"] == "signe établi en 1.1"


@pytest.mark.parametrize("decision", ["accepter", "refuser"])
def test_arbitrage_refuse_un_clic_sur_une_ancienne_confrontation(env, decision):
    base, c = env
    circuit = evaluer(env, confronter=True)
    page = c.get("/copie/C01/arbitrage")
    csrf = champ_cache(page, "csrf")
    revision = champ_cache(page, "revision_confrontation")
    revision_question = champ_cache(page, "revision_question")
    circuit.annuler_confrontation("C01", "Nouvelle version attendue.")
    ia(base, {"1.1.1": 4, "1.1.2": 3, "1.2.1": 4})
    circuit.confronter("C01")
    avant = circuit.journal.read_bytes()
    r = c.post("/copie/C01/arbitrage/1.1", data={
        "csrf": csrf, "revision_confrontation": revision, "revision_question": revision_question,
        "decision": decision, "motif": "Preuve relue.",
    })
    assert r.status_code == 409 and "confrontation" in r.get_data(as_text=True).lower()
    assert circuit.arbitrages("C01") == {} and circuit.journal.read_bytes() == avant


def test_arbitrage_refuse_un_clic_sans_revision(env):
    _, c = env
    circuit = evaluer(env, confronter=True)
    r = c.post("/copie/C01/arbitrage/1.1", data={
        "csrf": jeton(c, "/copie/C01/arbitrage"), "decision": "accepter", "motif": "Preuve relue.",
    })
    assert r.status_code == 409 and circuit.arbitrages("C01") == {}


def test_annuler_confrontation_refuse_un_ancien_formulaire(env):
    base, c = env
    circuit = evaluer(env, confronter=True)
    page = c.get("/copie/C01/arbitrage")
    donnees = {nom: champ_cache(page, nom) for nom in ("csrf", "revision_confrontation")}
    circuit.annuler_confrontation("C01", "Autre demande.")
    ia(base, {"1.1.1": 4, "1.1.2": 3, "1.2.1": 4})
    nouvelle = circuit.confronter("C01")
    avant = circuit.journal.read_bytes()
    r = c.post("/copie/C01/annuler-confrontation", data={**donnees, "motif": "Ancienne demande."})
    assert r.status_code == 409
    assert circuit.confrontation("C01") == nouvelle and circuit.journal.read_bytes() == avant


@pytest.mark.parametrize("decision_identique", [False, True])
def test_annuler_arbitrage_refuse_un_formulaire_sur_une_ancienne_decision(env, decision_identique):
    _, c = env
    circuit = evaluer(env, confronter=True)
    ancienne = circuit.arbitrer("C01", "1.1", True, "Première décision.")
    page = c.get("/copie/C01/arbitrage")
    donnees = {nom: champ_cache(page, nom) for nom in ("csrf", "revision_confrontation", "revision_decision")}
    circuit.annuler_arbitrage("C01", "1.1", "Annulation du premier onglet.")
    if decision_identique:
        circuit.horloge = lambda: datetime.fromisoformat(ancienne["le"])
        nouvelle = circuit.arbitrer("C01", "1.1", True, "Première décision.")
        assert nouvelle == ancienne
    else:
        nouvelle = circuit.arbitrer("C01", "1.1", False, "Décision du second onglet.")
    avant = circuit.journal.read_bytes()
    r = c.post("/copie/C01/annuler-arbitrage/1.1", data={**donnees, "motif": "Ancienne demande."})
    assert r.status_code == 409
    assert circuit.arbitrages("C01") == {"1.1": nouvelle} and circuit.journal.read_bytes() == avant


@pytest.mark.parametrize("route", ["annuler-confrontation", "annuler-arbitrage/1.1"])
def test_annuler_refuse_un_clic_sans_revision(env, route):
    _, c = env
    circuit = evaluer(env, confronter=True)
    if route.startswith("annuler-arbitrage"):
        circuit.arbitrer("C01", "1.1", True, "Décision à conserver.")
    avant = circuit.journal.read_bytes()
    r = c.post("/copie/C01/" + route, data={"csrf": jeton(c, "/copie/C01/arbitrage"), "motif": "Relu."})
    assert r.status_code == 409 and circuit.journal.read_bytes() == avant


def test_bilan_exige_le_contenu_relu_et_la_revision_de_notation(env):
    base, c = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "preuve vérifiée")
    destination = base / "04_bilans" / "C01"
    destination.mkdir(parents=True)
    (destination / "bilan.json").write_text(json.dumps({"appreciation": "Bilan fictif."}))
    r = c.post("/copie/C01/valider-bilan", data={"csrf": jeton(c, "/copie/C01/bilan")})
    assert r.status_code == 409 and circuit.tracabilite("C01")["validation_bilan"] is None


def test_bilan_json_invalide_recoit_un_refus_metier(env):
    base, c = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "preuve vérifiée")
    destination = base / "04_bilans" / "C01"
    destination.mkdir(parents=True)
    (destination / "bilan.json").write_text('{"appreciation":')
    response = c.get("/copie/C01/bilan")
    assert response.status_code == 409


def test_harmonisation_propose_la_selection_des_copies(env):
    _, c = env
    assert c.get("/harmonisation").status_code == 200


def test_harmonisation_apercu_confirmation_puis_revision_du_bilan(env, vues):
    base, c = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "preuve vérifiée")
    bilan = base / "04_bilans" / "C01" / "bilan.json"
    bilan.parent.mkdir(parents=True)
    bilan.write_text(json.dumps({"appreciation": "Bilan fictif.", "questions": [{"id": "1.1", "retour": "Bonne démarche."}]}))
    circuit.valider_bilan("C01")
    c.get("/copie/C01/bilan")
    empreinte = vues[-1]["empreinte_bilan"]
    ancienne_revision = vues[-1]["revision_notation"]
    assert vues[-1]["questions_bilan"] == [
        {"id": "1.1", "points": 6, "maximum": 8, "retour": "Bonne démarche."},
        {"id": "1.2", "points": 6, "maximum": 8, "retour": None},
    ]
    donnees = {"csrf": jeton(c, "/harmonisation?source=C01&question=1.1"), "source": "C01", "question": "1.1",
               "origine": "reexamen", "cibles": "C01", "points_C01": "1,75", "motif": "Relu sur la copie"}
    avant = circuit.journal.read_bytes()
    assert c.post("/harmonisation", data={**donnees, "action": "apercu"}).status_code == 200
    apercu = vues[-1]["apercu"]
    assert apercu["cibles"]["C01"]["resultat"] == 7 and circuit.journal.read_bytes() == avant
    assert c.post("/harmonisation", data={**donnees, "action": "confirmer"}).status_code == 409
    envoi = {**donnees, "action": "confirmer", "revision": apercu["revision"], "depassement_confirme": "oui"}
    confirmation = c.post("/harmonisation", data=envoi, follow_redirects=True)
    assert confirmation.history[-1].status_code == 303
    assert "Rectification enregistrée pour 1 copie." in confirmation.get_data(as_text=True)
    assert c.post("/harmonisation", data=envoi).status_code == 409
    c.get("/")
    assert vues[-1]["lignes"][0]["code"] == "revision_a_valider"
    r = c.post("/copie/C01/valider-bilan", data={
        "csrf": donnees["csrf"], "empreinte_bilan": empreinte, "revision_notation": ancienne_revision,
    })
    assert r.status_code == 409
    c.get("/copie/C01/bilan")
    assert vues[-1]["revision_requise"] and vues[-1]["note"]["points"]["1.1"] == 7
    r = c.post("/copie/C01/valider-bilan", data={
        "csrf": donnees["csrf"], "empreinte_bilan": empreinte, "revision_notation": vues[-1]["revision_notation"],
    })
    assert r.status_code == 303
    c.get("/")
    assert vues[-1]["lignes"][0]["code"] == "bilan_valide"


def test_harmonisation_signale_des_points_deja_acquis_sans_modifier_le_journal(env, vues):
    _, c = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "preuve vérifiée")
    donnees = {"csrf": jeton(c, "/harmonisation?source=C01&question=1.1"), "source": "C01", "question": "1.1",
               "origine": "reexamen", "cibles": "C01", "points_C01": "1,5", "motif": "Crédit confirmé"}
    assert c.post("/harmonisation", data={**donnees, "action": "apercu"}).status_code == 200
    revision = vues[-1]["apercu"]["revision"]
    avant = circuit.journal.read_bytes()
    confirmation = c.post("/harmonisation", data={**donnees, "action": "confirmer", "revision": revision}, follow_redirects=True)
    assert "Les points visés sont déjà acquis." in confirmation.get_data(as_text=True)
    assert circuit.journal.read_bytes() == avant


def test_bilan_refuse_une_annotation_modifiee_apres_affichage(env, vues):
    base, c = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "preuve vérifiée")
    bilan = base / "04_bilans" / "C01" / "bilan.json"
    bilan.parent.mkdir(parents=True)
    annotation = {"page": 1, "critere": "1.1.1", "texte": "Bonne démarche."}
    bilan.write_text(json.dumps({"appreciation": "Bilan fictif.", "annotations": [annotation]}))
    csrf = jeton(c, "/copie/C01/bilan")
    donnees = {"csrf": csrf, "empreinte_bilan": vues[-1]["empreinte_bilan"],
               "revision_notation": vues[-1]["revision_notation"]}
    annotation["texte"] = "Annotation remplacée."
    bilan.write_text(json.dumps({"appreciation": "Bilan fictif.", "annotations": [annotation]}))
    avant = circuit.journal.read_bytes()
    assert c.post("/copie/C01/valider-bilan", data=donnees).status_code == 409
    assert circuit.journal.read_bytes() == avant


def test_csp_permet_le_script_local_sans_script_en_ligne(env):
    _, c = env
    csp = c.get("/").headers["Content-Security-Policy"]
    assert "script-src 'self';" in csp and "'unsafe-inline'" not in csp


def test_liste_puis_saisie_et_verrouillage(env):
    base, c = env
    assert "ALPHA Alice" in c.get("/").data.decode()
    saisir(c)
    s = json.loads((base / "prive" / "circuit" / "saisie" / "C01.json").read_text())
    assert s["points"] == {"1.1": 4, "1.2": 6}
    page = c.get("/copie/C01").data.decode()
    assert "Verrouillée" in page and 'name="points_1.1"' not in page


@pytest.mark.parametrize("valeur", ["1,3", "abc", "-1", "3"])
def test_points_hors_barème_ou_hors_quart_refuses(env, valeur):
    _, c = env
    t = jeton(c, "/copie/C01")
    r = c.post("/copie/C01/saisie", data={"csrf": t, "points_1.1": valeur, "points_1.2": "1"})
    assert r.status_code == 400


def test_sans_jeton_csrf_rien_n_est_enregistre(env):
    base, c = env
    assert c.post("/copie/C01/saisie", data={"points_1.1": "1", "points_1.2": "1"}).status_code == 400
    assert not (base / "prive" / "circuit" / "saisie" / "C01.json").exists()


def test_images_servies_sans_sortir_du_dossier(env):
    _, c = env
    assert c.get("/page/C01/p01_vue.jpg").status_code == 200
    for chemin in ["/page/C01/..%2f..%2f00_references%2fbareme_valide.json", "/page/C01/bareme.json", "/page/..%2fprive/x.jpg"]:
        assert c.get(chemin).status_code == 404, chemin


def test_arbitrage_puis_validation_du_bilan(env):
    base, c = env
    saisir(c)
    ia(base, {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    assert c.post("/copie/C01/verifier", data=champs_verification(c)).status_code == 303
    page = c.get("/copie/C01/arbitrage")
    corps = page.get_data(as_text=True)
    assert "signe établi en 1.1" in corps and 'name="decision_1.1"' in corps and 'name="decision_1.2"' not in corps
    donnees = {nom: champ_cache(page, nom) for nom in ("csrf", "revision_confrontation", "revision_question")}
    assert c.post("/copie/C01/arbitrage/1.1", data={**donnees, "decision": "accepter", "motif": "justification vue en marge"}).status_code == 303
    (base / "04_bilans" / "C01").mkdir(parents=True)
    (base / "04_bilans" / "C01" / "bilan.json").write_text(json.dumps({"appreciation": "Appréciation de test."}))
    bilan = c.get("/copie/C01/bilan")
    assert "Appréciation de test." in bilan.data.decode()
    donnees = {nom: champ_cache(bilan, nom) for nom in ("csrf", "empreinte_bilan", "revision_notation")}
    assert c.post("/copie/C01/valider-bilan", data=donnees).status_code == 303
    assert "15,00" in c.get("/").data.decode()


def test_verification_avant_verrouillage_refusee_avec_message(env):
    base, c = env
    saisir(c, verrouiller=False)
    ia(base, {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    r = c.post("/copie/C01/verifier", data={"csrf": jeton(c, "/copie/C01")})
    assert r.status_code == 409 and "verrouillée par le professeur" in r.data.decode()


def test_copie_inconnue_404(env):
    _, c = env
    assert c.get("/copie/C99").status_code == 404
    assert c.get("/copie/..%2fprive").status_code == 404


def test_hote_etranger_refuse(env):
    """Témoin fautif : une page tierce qui viserait l'outil par « DNS rebinding »."""
    _, c = env
    assert c.get("/", base_url="http://evil.example:8790").status_code == 400
    assert c.get("/", base_url="http://127.0.0.1:8790").status_code == 200


def test_jeton_csrf_faux_refuse(env):
    _, c = env
    jeton(c, "/copie/C01")
    assert c.post("/copie/C01/saisie", data={"csrf": "faux", "points_1.1": "1", "points_1.2": "1"}).status_code == 400


def test_copie_alteree_signalee_sans_planter(env):
    base, c = env
    saisir(c)
    f = base / "prive" / "circuit" / "saisie" / "C01.json"
    d = json.loads(f.read_text())
    d["points"]["1.1"] = 8
    f.write_text(json.dumps(d))
    assert "Copie altérée" in c.get("/").data.decode()
    assert c.get("/copie/C01").status_code == 409


def test_annulations_depuis_la_page(env):
    base, c = env
    saisir(c)
    ia(base, {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    assert c.post("/copie/C01/verifier", data=champs_verification(c)).status_code == 303
    page = c.get("/copie/C01/arbitrage")
    donnees = {nom: champ_cache(page, nom) for nom in ("csrf", "revision_confrontation", "revision_question")}
    assert c.post("/copie/C01/arbitrage/1.1", data={**donnees, "decision": "refuser", "motif": "clic par erreur"}).status_code == 303
    page = c.get("/copie/C01/arbitrage")
    assert "Annuler cette décision" in page.get_data(as_text=True)
    donnees = {nom: champ_cache(page, nom) for nom in ("csrf", "revision_confrontation", "revision_decision")}
    r = c.post("/copie/C01/annuler-arbitrage/1.1", data={**donnees, "motif": "erreur de clic"})
    assert r.status_code == 303 and 'name="decision_1.1"' in c.get("/copie/C01/arbitrage").data.decode()
    page = c.get("/copie/C01/arbitrage")
    donnees = {nom: champ_cache(page, nom) for nom in ("csrf", "revision_confrontation")}
    r = c.post("/copie/C01/annuler-confrontation", data={**donnees, "motif": "mauvaises pages"})
    assert r.status_code == 303 and "Confronter à la vérification IA" in c.get("/copie/C01").data.decode()


def test_preuves_masquees_si_le_fichier_ia_a_change(env):
    base, c = env
    saisir(c)
    ia(base, {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    assert c.post("/copie/C01/verifier", data=champs_verification(c)).status_code == 303
    f = base / "03_corrections" / "C01" / "decisions_finales.json"
    d = json.loads(f.read_text())
    d["criteres"][0]["justification"] = "texte changé"
    f.write_text(json.dumps(d))
    page = c.get("/copie/C01/arbitrage").data.decode()
    assert "a changé depuis la confrontation" in page and "texte changé" not in page


@pytest.fixture
def demo(env):
    base, _ = env
    saisir(env[1])
    app = creer_app(base, horloge=Horloge(), demo=True)
    app.config["TESTING"] = True
    return base, app.test_client()


def test_demo_en_lecture_seule_et_signalee(demo):
    base, c = demo
    page = c.get("/copie/C01", base_url="https://labomaths.tn")
    assert page.status_code == 200 and "Démonstration : correction augmentée par l" in page.data.decode()
    avant = (base / "prive" / "circuit" / "journal.jsonl").read_bytes()
    for url in ["/copie/C01/saisie", "/copie/C01/verrouiller", "/copie/C01/verifier", "/copie/C01/valider-bilan",
                "/copie/C01/arbitrage/1.1", "/copie/C01/annuler-arbitrage/1.1", "/copie/C01/annuler-confrontation",
                "/harmonisation"]:
        assert c.post(url, data={"csrf": "x"}, base_url="https://labomaths.tn").status_code == 403, url
    assert (base / "prive" / "circuit" / "journal.jsonl").read_bytes() == avant


def test_demo_sous_prefixe_et_entetes(demo):
    _, c = demo
    r = c.get("/copies", base_url="https://labomaths.tn", headers={"X-Forwarded-Prefix": "/correction-demo", "X-Forwarded-Proto": "https"})
    corps = r.data.decode()
    assert 'href="/correction-demo/copie/C01"' in corps and "/correction-demo/static/circuit.css" in corps
    assert "default-src 'self'" in r.headers["Content-Security-Policy"] and r.headers["X-Robots-Tag"].startswith("noindex")


def test_hote_public_refuse_hors_demo(env):
    _, c = env
    assert c.get("/", base_url="https://labomaths.tn").status_code == 400


def test_demarche_publique_et_mention_correction_augmentee(tmp_path):
    from creer_demo import main as creer_demo

    creer_demo(tmp_path, etapes=True)
    c = creer_app(tmp_path, demo=True).test_client()
    page = c.get("/", base_url="https://labomaths.tn").data.decode()
    for attendu in ["correction augmentée par l’IA", "Amel", "Yassine", "Lina", "Sami", "Le professeur corrige", "ne lui transmet pas ses points",
                    "règle suivie", "ne peut jamais être inférieure", "aucune IA n’a corrigé ces copies", "société extérieure",
                    "pas contrôlé par un organisme extérieur", "la démarche que j’applique"]:
        assert attendu in page, attendu
    assert "Correction augmentée par l" in c.get("/", base_url="https://labomaths.tn").data.decode()
    for absent in ["ne lui sont pas transmis", "ne reçoit pas", "à l'aveugle", "rien ne quitte ce poste"]:
        assert absent not in page, absent


def test_un_seul_lien_public(demo):
    """L'accueil de la démonstration porte la démarche et mène à chaque copie ; /demarche y renvoie."""
    _, c = demo
    accueil = c.get("/", base_url="https://labomaths.tn", headers={"X-Forwarded-Prefix": "/correction-demo"}).data.decode()
    for lien in ['/correction-demo/copie/D01"', '/correction-demo/copie/D02"', '/correction-demo/copie/D03/arbitrage"',
                 '/correction-demo/copie/D04/bilan"', '/correction-demo/copies"', 'id="demonstration"']:
        assert lien in accueil, lien
    r = c.get("/demarche", base_url="https://labomaths.tn")
    assert r.status_code == 301
    assert c.get("/copies", base_url="https://labomaths.tn").status_code == 200
