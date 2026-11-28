import httpx
import pytest

from atelier import providers
from atelier.circuit_runtime import charger_module
from test_circuit_verification import poste, proposition, qualifier, reserve, terminal, traiter  # noqa: F401


def test_ecarter_puis_relancer_avec_une_nouvelle_reference(poste, monkeypatch):
    client, store, circuit, _, _ = poste
    route = qualifier(poste, monkeypatch)
    assert client.post(route + "/confirm", json=reserve(client, route)).status_code == 202
    traiter(store)
    old = circuit.fiche_verification("C01")
    circuit.confronter("C01")
    model = charger_module("modele")
    resultat = circuit._fichier_ia("C01")
    contenu = resultat.read_bytes()
    circuit.annuler_confrontation("C01", "La preuve de la première vérification était mal localisée.")
    assert not resultat.exists()
    archive = resultat.with_name("decisions_finales.annulee-1.json.bak")
    assert archive.read_bytes() == contenu
    assert circuit.fiche_verification("C01") != old
    statut = client.get(route).json()
    assert statut["available"] and statut["job"]["resultat_ecarte"] and not statut["job"]["deposit_pending"]
    with pytest.raises(model.Refus, match="absente"):
        circuit.confronter("C01")
    resultat.write_bytes(contenu)
    with pytest.raises(model.Refus, match="absente|référence"):
        circuit.confronter("C01")
    assert not resultat.exists()
    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=terminal(proposition())))))
    assert client.post(route + "/confirm", json=reserve(client, route)).status_code == 202
    traiter(store)
    assert client.get(route).json()["job"]["state"] == "succeeded"
    assert circuit.confronter("C01")["questions"]["Q1"]["ia"] == 4
