"""Hausses partielles, répétitions de formulaires et validité du dernier visa."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from modele import Circuit, Refus, empreinte_fichier
from test_app import champ_cache, env, evaluer, ia as ia_http, saisir
from test_modele import confrontee, ev, ia, saisie_verrouillee

MOTIF = "La justification figure dans la marge."


def test_acceptation_partielle_journalisee_et_limitee_au_credit_retenu(ev):
    confrontee(ev)
    decision = ev.arbitrer("C01", "1.1", True, MOTIF, points=5)
    assert decision["points"] == 5
    assert ev.arbitrages("C01")["1.1"] == decision
    assert ev.note_finale("C01")["points"] == {"1.1": 5, "1.2": 6}
    assert ev.verifier_journal() == []


@pytest.mark.parametrize("points", [3, 4, 7, "5", 5.0, True])
def test_hausse_partielle_refuse_hors_bornes_ou_hors_unites(ev, points):
    confrontee(ev)
    avant = ev.journal.read_bytes()
    with pytest.raises(Refus, match="points"):
        ev.arbitrer("C01", "1.1", True, MOTIF, points=points)
    assert ev.journal.read_bytes() == avant and ev.arbitrages("C01") == {}


@pytest.mark.parametrize("accepte", ["false", 1, 0, None])
def test_arbitrer_refuse_un_pseudo_booleen(ev, accepte):
    confrontee(ev)
    avant = ev.journal.read_bytes()
    with pytest.raises(Refus, match="booléen"):
        ev.arbitrer("C01", "1.1", accepte, MOTIF)
    assert ev.journal.read_bytes() == avant and ev.arbitrages("C01") == {}


@pytest.mark.parametrize("motif", ["ne", "   A  B  ", "12345678", "!?-0#%&()"])
def test_motif_strict_exige_huit_caracteres_non_blancs_et_une_lettre(ev, motif):
    confrontee(ev)
    with pytest.raises(Refus, match=r"8 caractères.*lettre"):
        ev.arbitrer("C01", "1.1", False, motif)
    assert ev.arbitrer("C01", "1.1", False, " Éclairé ! ")["motif"] == "Éclairé !"
    with pytest.raises(Refus, match=r"8 caractères.*lettre"):
        ev.annuler_arbitrage("C01", "1.1", motif)
    assert ev.arbitrages("C01")["1.1"]["accepte"] is False


def test_verrouillage_identique_renvoie_le_meme_evenement_mais_refuse_la_revision_obsolete(ev):
    ev.enregistrer_saisie("C01", {"1.1": 4, "1.2": 6}, {})
    revision = ev.revision_saisie("C01")
    premiere = ev.verrouiller("C01", revision)
    avant = ev.journal.read_bytes()
    assert ev.verrouiller("C01", revision) == premiere
    with pytest.raises(Refus, match="modifiée"):
        ev.verrouiller("C01", "0" * 64)
    assert ev.journal.read_bytes() == avant


def test_http_verrouillage_refuse_un_brouillon_a_corriger_meme_si_tous_points_existent(env):
    base, client = env
    saisir(client, verrouiller=False)
    copie = "/copie/C01"
    page = client.get(copie)
    donnees = {nom: champ_cache(page, nom) for nom in ("csrf", "revision")}
    brouillon = client.post(copie + "/saisie", data={**donnees, "points_1.1": "1", "points_1.2": "1,49"})
    assert brouillon.status_code == 400
    circuit = Circuit(base)
    assert circuit.saisie("C01")["points"] == {"1.1": 4, "1.2": 6}
    assert circuit.saisie("C01")["a_corriger"] == {"1.2": "1,49"}
    refuse = client.post(copie + "/verrouiller", data={**donnees, "revision": circuit.revision_saisie("C01")})
    assert refuse.status_code == 409 and "saisie incomplète" in refuse.get_data(as_text=True)
    assert not circuit.est_verrouillee("C01")
    correction = {**donnees, "revision": circuit.revision_saisie("C01"), "points_1.1": "1", "points_1.2": "1,5"}
    assert client.post(copie + "/saisie", data=correction).status_code == 303
    page = client.get(copie + "/confirmation-verrouillage")
    confirme = {nom: champ_cache(page, nom) for nom in ("csrf", "revision")}
    for _ in range(2):
        assert client.post(copie + "/verrouiller", data=confirme).status_code == 303
    assert len(circuit._evenements("C01", "verrouillage")) == 1


def test_confrontation_identique_renvoie_la_meme_projection_mais_refuse_un_fichier_modifie(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    premiere = ev.confronter("C01")
    avant = ev.journal.read_bytes()
    assert ev.confronter("C01") == premiere
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 3, "1.2.1": 4})
    with pytest.raises(Refus, match="fichier.*changé"):
        ev.confronter("C01")
    assert ev.journal.read_bytes() == avant


def test_arbitrage_simultane_identique_est_unique_et_refuse_une_autre_decision(ev):
    confrontee(ev)
    with ThreadPoolExecutor(max_workers=2) as pool:
        premier, second = (pool.submit(ev.arbitrer, "C01", "1.1", True, MOTIF) for _ in range(2))
        assert premier.result() == second.result()
    avant = ev.journal.read_bytes()
    assert len(ev._evenements("C01", "arbitrage")) == 1
    for accepte, motif, points in ((False, MOTIF, None), (True, "Motif différent et vérifié.", None), (True, MOTIF, 5)):
        with pytest.raises(Refus, match="déjà décidée"):
            ev.arbitrer("C01", "1.1", accepte, motif, points=points)
    assert ev.journal.read_bytes() == avant


@pytest.mark.parametrize("historique", [False, True])
def test_un_visa_est_protege_seulement_tant_qu_il_est_courant(ev, historique):
    confrontee(ev)
    ev.arbitrer("C01", "1.1", True, MOTIF)
    fichier = ev.base / "04_bilans" / "C01" / "bilan.json"
    fichier.parent.mkdir(parents=True)
    fichier.write_text(json.dumps({"appreciation": "Bilan fictif."}))
    initial = fichier.read_bytes()
    if historique:
        ev._inscrire("validation_bilan", "C01", {"bilan": empreinte_fichier(fichier)})
    else:
        ev.valider_bilan("C01")
    assert ev.lecture_arbitrage("C01")["visa_courant_valide"]
    with pytest.raises(Refus, match="validé"):
        ev.annuler_arbitrage("C01", "1.1", MOTIF)
    fichier.write_text(json.dumps({"appreciation": "Nouvelle version du bilan."}))
    assert not ev.lecture_arbitrage("C01")["visa_courant_valide"]
    ev.annuler_arbitrage("C01", "1.1", MOTIF)
    ev.arbitrer("C01", "1.1", True, MOTIF)
    fichier.write_bytes(initial)
    assert ev.lecture_bilan("C01")["deja_valide"]
    assert ev.tracabilite("C01")["validation_bilan"] is None
    ev.valider_bilan("C01")
    assert ev.lecture_arbitrage("C01")["visa_courant_valide"]


def test_visa_courant_protege_aussi_une_confrontation_sans_hausse(ev):
    confrontee(ev, {"1.1.1": 3, "1.1.2": 1, "1.2.1": 6})
    fichier = ev.base / "04_bilans" / "C01" / "bilan.json"
    fichier.parent.mkdir(parents=True)
    fichier.write_text(json.dumps({"appreciation": "Bilan fictif."}))
    ev.valider_bilan("C01")
    with pytest.raises(Refus):
        ev.annuler_confrontation("C01", MOTIF)
    fichier.write_text(json.dumps({"appreciation": "Bilan modifié à relire."}))
    ev.annuler_confrontation("C01", MOTIF)
    assert ev.confrontation("C01") is None
    assert ev.tracabilite("C01")["validation_bilan"] is None


def test_http_hausse_partielle_et_refus_du_rejeu_apres_annulation(env):
    _, client = env
    circuit = evaluer(env, confronter=True)
    url = "/copie/C01/arbitrage"
    page = client.get(url)
    assert b'name="points_acceptes"' in page.data and b'value="1,5"' in page.data
    donnees = {nom: champ_cache(page, nom) for nom in ("csrf", "revision_confrontation", "revision_question")}
    partielle = {**donnees, "decision": "accepter", "motif": MOTIF, "points_acceptes": "1,25"}
    assert client.post(url + "/1.1", data={**partielle, "points_acceptes": "1,24"}).status_code == 409
    assert client.post(url + "/1.1", data=partielle).status_code == 303
    assert client.post(url + "/1.1", data=partielle).status_code == 303
    assert circuit.note_finale("C01")["points"]["1.1"] == 5
    circuit.annuler_arbitrage("C01", "1.1", MOTIF)
    assert client.post(url + "/1.1", data=partielle).status_code == 409
    assert circuit.arbitrages("C01") == {}


def test_http_la_preuve_de_confrontation_refuse_le_rejeu_apres_annulation(env):
    base, client = env
    circuit = evaluer(env)
    unites = {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4}
    ia_http(base, unites)
    copie = "/copie/C01"
    page = client.get(copie)
    donnees = {nom: champ_cache(page, nom) for nom in ("csrf", "revision_verification")}
    assert client.post(copie + "/verifier", data=donnees).status_code == 303
    assert client.post(copie + "/verifier", data=donnees).status_code == 303
    circuit.annuler_confrontation("C01", MOTIF)
    ia_http(base, {**unites, "1.1.2": 3})
    assert client.post(copie + "/verifier", data=donnees).status_code == 409
    assert circuit.confrontation("C01") is None
    nouvelle = champ_cache(client.get(copie), "revision_verification")
    assert client.post(copie + "/verifier", data={**donnees, "revision_verification": nouvelle}).status_code == 303
