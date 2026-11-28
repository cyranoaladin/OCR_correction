import pytest

from modele import Refus
from test_app import env, vues  # noqa: F401
from test_modele import MOTIF_HARMONISATION, apercu_harmonisation, bilan_fictif, ev, preparer_harmonisation  # noqa: F401


def test_depassement_de_la_source_exige_une_confirmation_explicite(ev):
    preparer_harmonisation(ev)
    cibles = {"C03": 7}
    apercu = apercu_harmonisation(ev, cibles)
    assert apercu["cibles"]["C03"]["depasse_source"] is True
    assert apercu["points_source"] == 6
    options = {"origine": "arbitrage", "revision_attendue": apercu["revision"]}
    avant = ev.journal.read_bytes()
    for confirmation in (False, "false", 1):
        with pytest.raises(Refus, match="dépasser"):
            ev.confirmer_harmonisation("C01", "1.1", cibles, MOTIF_HARMONISATION,
                                        depassement_confirme=confirmation, **options)
    assert ev.journal.read_bytes() == avant
    ev.confirmer_harmonisation("C01", "1.1", cibles, MOTIF_HARMONISATION, depassement_confirme=True, **options)
    assert ev.note_finale("C03")["points"]["1.1"] == 7


def test_annulation_retire_seulement_la_hausse_visee_et_renouvelle_le_visa(ev):
    preparer_harmonisation(ev)
    cibles = {"C03": 6}
    apercu = apercu_harmonisation(ev, cibles)
    ev.confirmer_harmonisation("C01", "1.1", cibles, MOTIF_HARMONISATION,
                                origine="arbitrage", revision_attendue=apercu["revision"])
    bilan_fictif(ev, "C03", {"appreciation": "Appréciation fictive."})
    ev.valider_bilan("C03")
    trace_avant = ev.tracabilite("C03")
    assert trace_avant["complet"]
    with pytest.raises(Refus, match="introuvable"):
        ev.annuler_harmonisation("C01", "a" * 64, "Retour sur la décision pédagogique.")
    ev.annuler_harmonisation("C01", apercu["revision"], "Retour sur la décision pédagogique.")
    assert ev.note_finale("C03")["points"]["1.1"] == ev.saisie("C03")["points"]["1.1"] == 4
    assert ev.tracabilite("C03")["validation_bilan"] is None
    assert ev._entrees()[-1]["evenement"] == "annulation_harmonisation"
    avant = ev.journal.read_bytes()
    with pytest.raises(Refus, match="déjà été annulée"):
        ev.annuler_harmonisation("C01", apercu["revision"], "Retour sur la décision pédagogique.")
    assert ev.journal.read_bytes() == avant


def test_apercu_et_annulation_depuis_la_page_harmonisation(env, vues):
    from test_app import evaluer, jeton

    _, client = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "Preuve vérifiée sur la copie.")
    page = "/harmonisation?source=C01&question=1.1"
    csrf = jeton(client, page)
    donnees = {"csrf": csrf, "source": "C01", "question": "1.1", "cibles": "C01",
               "points_C01": "1,75", "motif": "Crédit ajouté après relecture."}
    reponse = client.post("/harmonisation", data={**donnees, "action": "apercu"})
    assert reponse.status_code == 200
    assert 'name="depassement_confirme"' in reponse.get_data(as_text=True)
    revision = vues[-1]["apercu"]["revision"]
    confirmation = {**donnees, "action": "confirmer", "revision": revision}
    assert client.post("/harmonisation", data=confirmation).status_code == 409
    assert client.post("/harmonisation", data={**confirmation, "depassement_confirme": "oui"}).status_code == 303
    historique = client.get(page).get_data(as_text=True)
    assert 'name="harmonisation"' in historique and revision in historique
    annulation = {"csrf": csrf, "source": "C01", "harmonisation": revision, "motif": "Rectification faite sur la mauvaise question."}
    assert client.post("/harmonisation/annuler", data={**annulation, "csrf": ""}).status_code == 400
    assert client.post("/harmonisation/annuler", data=annulation).status_code == 303
    assert circuit.note_finale("C01")["points"]["1.1"] == 6
    assert revision not in client.get(page).get_data(as_text=True)
