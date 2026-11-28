import json
import multiprocessing
import os
import signal

import pytest

from atelier import providers
from atelier.circuit_runtime import charger_module
from atelier.jobs import budget, recover
from test_circuit_verification import poste, qualifier, reserve, traiter  # noqa: F401 - fixture partagée


@pytest.mark.parametrize("retouchee", [False, True])
def test_sigkill_nouvelle_reception_apres_ecart(poste, monkeypatch, retouchee):
    client, store, circuit, _, _ = poste
    route = qualifier(poste, monkeypatch)
    assert client.post(route + "/confirm", json=reserve(client, route)).status_code == 202
    traiter(store)
    circuit.confronter("C01")
    circuit.annuler_confrontation("C01", "La première vérification doit être écartée.")
    assert circuit.peut_renoncer_verification("C01")

    confirmation = client.post(route + "/confirm", json=reserve(client, route))
    assert confirmation.status_code == 202
    job_id = confirmation.json()["id"]
    reception = circuit.chemin_reception_ia(circuit.base, job_id)
    inscrire = type(circuit)._inscrire

    def travailler():
        def couper_apres_ecriture(instance, evenement, copie, donnees, *args, **kwargs):
            if evenement == "reception_verification_ia":
                assert reception.is_file()
                os.kill(os.getpid(), signal.SIGKILL)
            return inscrire(instance, evenement, copie, donnees, *args, **kwargs)

        monkeypatch.setattr(type(circuit), "_inscrire", couper_apres_ecriture)
        traiter(store)

    worker = multiprocessing.get_context("fork").Process(target=travailler)
    worker.start()
    worker.join(20)
    if worker.is_alive():
        worker.kill()
        worker.join(5)
        pytest.fail("Le worker ne s’est pas arrêté dans la fenêtre de réception attendue.")
    assert worker.exitcode == -signal.SIGKILL
    with store.transaction(write=True) as conn:
        recover(conn, all_running=True)
    assert client.get(route).json()["job"]["deposit_pending"] is True
    assert job_id not in [e["donnees"]["job_id"] for e in circuit._evenements("C01", "reception_verification_ia")]

    candidat = json.loads(reception.read_bytes())
    motif = "Finir sans nouvelle vérification."
    web = charger_module("app").creer_app(circuit.base, circuit=circuit).test_client()
    page = "/copie/C01"
    assert "Terminer sans vérification IA" not in web.get(page).text
    with web.session_transaction() as session:
        formulaire = {"csrf": session["csrf"], "motif": motif}
    monkeypatch.setattr(providers, "_http_client", lambda: pytest.fail("La réponse a déjà été reçue."))
    if retouchee:
        candidat["response"]["result"]["criteres"][0]["preuve"] = "preuve substituée"
        reception.write_bytes(json.dumps(candidat, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
        assert client.post(route + "/deposit", json={"job_id": job_id}).status_code == 409
        assert circuit.peut_renoncer_verification("C01")
        assert "Terminer sans vérification IA" in web.get(page).text
        assert web.post(page + "/terminer-sans-verification", data=formulaire).status_code == 303
        assert circuit.motif_renoncement("C01") == motif
    else:
        assert circuit.lire_reception_ia("C01", job_id, candidat["scope"], limite=100000) == candidat["response"]
        assert not circuit.peut_renoncer_verification("C01")
        with pytest.raises(charger_module("modele").Refus, match="exploitable"):
            circuit.renoncer_verification("C01", motif)
        assert web.post(page + "/terminer-sans-verification", data=formulaire).status_code == 409
        assert circuit.motif_renoncement("C01") is None
        depose = client.post(route + "/deposit", json={"job_id": job_id})
        assert depose.status_code == 200 and depose.json()["state"] == "succeeded"
        with store.transaction() as conn:
            assert budget(conn)["unknown"] == "0"
