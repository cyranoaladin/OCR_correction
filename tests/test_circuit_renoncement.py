import httpx
import pytest

from atelier import providers
from atelier.circuit_runtime import charger_module
from test_circuit_verification import poste, proposition, qualifier, reserve, terminal, traiter  # noqa: F401 - fixture partagée


def test_reception_exploitable_journalisee_empeche_le_renoncement(poste, monkeypatch):
    client, store, circuit, _, _ = poste
    copie = qualifier(poste, monkeypatch)
    assert client.post(copie + "/confirm", json=reserve(client, copie)).status_code == 202
    traiter(store)
    assert circuit.etat_verification("C01")["code"] == "disponible"
    with pytest.raises(charger_module("modele").Refus, match="exploitable"):
        circuit.renoncer_verification("C01", "Retirer cette vérification du parcours.")
    assert not circuit.verification_abandonnee("C01")


def test_reponse_en_route_ne_modifie_pas_une_copie_terminee_sans_ia(poste, monkeypatch):
    client, store, circuit, _, _ = poste
    copie = qualifier(poste, monkeypatch)
    assert client.post(copie + "/confirm", json=reserve(client, copie)).status_code == 202
    requetes = []

    def fournisseur(requete):
        requetes.append(requete)
        circuit.renoncer_verification("C01", "La vérification a été abandonnée pendant l’attente.")
        return httpx.Response(200, json=terminal(proposition()))

    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(fournisseur)))
    traiter(store)
    assert len(requetes) == 1
    statut = client.get(copie).json()
    assert statut["available"] is False and "sans vérification IA" in statut["reason"]
    assert statut["job"]["state"] != "succeeded"
    assert not (circuit.base / "03_corrections" / "C01" / "decisions_finales.json").exists()
    assert circuit.note_finale("C01")["points"] == {"Q1": 1}


def test_ecarter_une_confrontation_payee_permet_de_terminer_sans_ia(poste, monkeypatch):
    client, store, circuit, _, _ = poste
    verification = qualifier(poste, monkeypatch)
    assert client.post(verification + "/confirm", json=reserve(client, verification)).status_code == 202
    traiter(store)
    assert circuit.etat_verification("C01")["code"] == "disponible"
    circuit.confronter("C01")
    motif = "Le passage invoqué est illisible."
    web = charger_module("app").creer_app(circuit.base, circuit=circuit).test_client()
    chemin = "/copie/C01/terminer-sans-verification"
    assert "Terminer sans vérification IA" not in web.get("/copie/C01").text
    with web.session_transaction() as session:
        csrf = session["csrf"]
    assert web.post(chemin, data={"csrf": csrf, "motif": motif}).status_code == 409
    with pytest.raises(charger_module("modele").Refus, match="confrontation"):
        circuit.renoncer_verification("C01", motif)
    assert not circuit.peut_renoncer_verification("C01")

    circuit.annuler_confrontation("C01", "La vérification doit être écartée.")
    assert circuit.confrontation("C01") is None
    assert circuit.peut_renoncer_verification("C01")
    assert "Terminer sans vérification IA" in web.get("/copie/C01").text
    sortie = web.post(chemin, data={"csrf": csrf, "motif": motif})
    assert sortie.status_code == 303 and sortie.location == "/copie/C01/bilan"
    decision, = circuit._evenements("C01", "verification_ia_impossible")
    assert circuit.renoncer_verification("C01", motif) == decision
    assert circuit.motif_renoncement("C01") == motif
    assert not circuit.peut_renoncer_verification("C01")
    assert circuit.note_finale("C01")["points"] == {"Q1": 1}
    assert len(circuit._evenements("C01", "verification_ia_impossible")) == 1


def test_nouvelle_reception_apres_ecart_interdit_le_renoncement(poste, monkeypatch):
    client, store, circuit, _, _ = poste
    verification = qualifier(poste, monkeypatch)
    assert client.post(verification + "/confirm", json=reserve(client, verification)).status_code == 202
    traiter(store)
    circuit.confronter("C01")
    circuit.annuler_confrontation("C01", "La vérification doit être écartée.")

    assert client.post(verification + "/confirm", json=reserve(client, verification)).status_code == 202
    traiter(store)
    assert circuit.etat_verification("C01")["code"] == "disponible"
    assert not circuit.peut_renoncer_verification("C01")
    with pytest.raises(charger_module("modele").Refus, match="exploitable"):
        circuit.renoncer_verification("C01", "Le passage invoqué est illisible.")
    assert circuit.motif_renoncement("C01") is None
