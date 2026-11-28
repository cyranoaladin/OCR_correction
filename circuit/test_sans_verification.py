"""Sortie de secours traçable pour une copie verrouillée."""

import pytest

from modele import Refus
from portail import bloc_portail
from test_app import champ_cache, env, saisir  # noqa: F401 - fixtures et parcours HTTP
from test_modele import ev, ia, saisie_verrouillee  # noqa: F401 - fixture partagée


MOTIF = "Le scan ne permet pas une vérification fiable."


def test_renoncement_garde_les_points_verrouilles_et_renseigne_le_portail(ev):
    saisie_verrouillee(ev)
    ev.renoncer_verification("C01", MOTIF)
    assert ev.note_finale("C01")["note_sur_20"] == ev.note_finale("C01")["note_professeur_sur_20"]
    confrontation = ev.confrontation("C01")
    assert confrontation["empreinte_correction_ia"] is None
    assert all(question["nature"] == "accord" for question in confrontation["questions"].values())
    assert ev.verifier_journal() == []
    dossier = ev.base / "04_bilans" / "C01"
    dossier.mkdir(parents=True)
    (dossier / "bilan.json").write_text('{"appreciation":"Travail relu."}')
    ev.valider_bilan("C01")
    assert bloc_portail(ev.base, "C01", ev)["circuit"]["verification_ia_realisee"] is False
    decision, = ev._evenements("C01", "verification_ia_impossible")
    assert decision["donnees"]["motif"] == MOTIF


def test_renoncement_refuse_avant_verrou_et_apres_confrontation(ev):
    with pytest.raises(Refus, match="[Vv]errouill"):
        ev.renoncer_verification("C01", MOTIF)
    saisie_verrouillee(ev)
    with pytest.raises(Refus, match="8 caractères"):
        ev.renoncer_verification("C01", " court ")
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 0, "1.2.1": 6})
    ev.confronter("C01")
    with pytest.raises(Refus, match="confront"):
        ev.renoncer_verification("C01", MOTIF)
    assert not ev._evenements("C01", "verification_ia_impossible")


def test_resultat_arrive_apres_renoncement_ne_change_pas_la_note(ev):
    saisie_verrouillee(ev)
    ev.renoncer_verification("C01", MOTIF)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 4, "1.2.1": 8})
    with pytest.raises(Refus, match="sans vérification"):
        ev.confronter("C01")
    with pytest.raises(Refus, match="sans vérification"):
        ev.annuler_confrontation("C01", MOTIF)
    assert ev.note_finale("C01")["points"] == {"1.1": 4, "1.2": 6}


def test_reception_ia_exploitable_interdit_le_renoncement(ev):
    saisie_verrouillee(ev)
    with ev._verrou():
        ev._inscrire("reception_verification_ia", "C01", {"job_id": 1}, conserver=True)
    assert ev.peut_renoncer_verification("C01") is False
    with pytest.raises(Refus, match="exploitable"):
        ev.renoncer_verification("C01", MOTIF)


def test_parcours_http_publie_un_bilan_sans_annoncer_d_ia(env):
    _, client = env
    saisir(client)
    page = client.get("/copie/C01")
    assert "Terminer sans vérification IA" in page.get_data(as_text=True)
    avant = page.get_data(as_text=True)
    assert 'data-etape="notation" data-progression="terminee"><span aria-hidden="true">✓</span>' in avant
    assert 'data-etape="arbitrage" data-progression="a_venir">Arbitrage' in avant
    r = client.post("/copie/C01/terminer-sans-verification", data={"csrf": champ_cache(page, "csrf"), "motif": MOTIF})
    assert r.status_code == 303 and r.location == "/copie/C01/bilan"
    edition = client.get("/copie/C01/retours")
    for vue in (client.get(r.location), edition):
        contenu = vue.get_data(as_text=True)
        assert 'data-etape="verification" data-progression="non_faite">Vérification IA : non faite' in contenu
        assert 'data-etape="arbitrage" data-progression="sans_objet">Arbitrage : sans objet' in contenu
        assert MOTIF in contenu
    jetons = {nom: champ_cache(edition, nom) for nom in ("csrf", "empreinte_bilan", "revision_notation")}
    r = client.post("/copie/C01/retours", data={**jetons, "appreciation": "Travail relu."})
    assert r.status_code == 303
    bilan = client.get(r.location)
    jetons = {nom: champ_cache(bilan, nom) for nom in ("csrf", "empreinte_bilan", "revision_notation")}
    assert client.post("/copie/C01/valider-bilan", data=jetons).status_code == 303
    restitution = client.get("/copie/C01/restitution").get_data(as_text=True)
    assert "Bilan validé" in restitution and "La note repose sur la correction" in restitution
    assert "confronté sa note" not in restitution and MOTIF not in restitution
