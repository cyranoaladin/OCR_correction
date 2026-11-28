from concurrent.futures import ThreadPoolExecutor
import json
import re
import stat
import subprocess

import pytest

from atelier.circuit_preparation import circuit_base
from atelier.circuit_runtime import charger_module
from atelier.store import Store
from test_circuit_preparation import _client, _confirm, _evaluation, _instructions, _preview
from test_receipts import browser


@pytest.fixture
def evaluation(tmp_path):
    store = Store(tmp_path / "atelier")
    store.init()
    identifier, _, _ = _evaluation(store)
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        assert _confirm(client, identifier, _preview(client, identifier)["revision"]).status_code == 200
    base = circuit_base(store, identifier)
    copie, = (base / "01_pages").iterdir()
    return store, identifier, base, copie.name


def test_le_poste_signe_et_refuse_la_suppression_de_sa_derniere_operation(evaluation):
    def champ_cache(response, nom):
        assert response.status_code == 200
        return re.search(fr'name="{nom}" value="([^"]+)"', response.text)[1]

    store, identifier, base, copie = evaluation
    path = f"/circuit/{identifier}/copie/{copie}"
    with browser(store) as client:
        form = client.get(path)
        assert form.status_code == 200
        csrf = champ_cache(form, "csrf")
        assert client.post(path + "/saisie", data={"csrf": csrf, "points_Q1": "0"},
                           follow_redirects=False).status_code == 303
        preview = client.get(path + "/confirmation-verrouillage")
        fields = {key: champ_cache(preview, key) for key in ("csrf", "revision")}
        assert client.post(path + "/verrouiller", data=fields, follow_redirects=False).status_code == 303

        journal = base / "prive/circuit/journal.jsonl"
        [event] = map(json.loads, journal.read_bytes().splitlines())
        assert event["signature"] == 1
        assert client.get(path).status_code == 200
        journal.write_bytes(b"")
        assert client.get(path).status_code == 409


def test_reprise_d_une_intention_apres_ecriture_et_refus_de_reforge(evaluation, monkeypatch):
    from atelier.circuit_runtime import charger_circuit

    store, identifier, base, copie = evaluation
    modele = charger_module("modele")
    circuit = charger_circuit(store, identifier, base)
    circuit.enregistrer_saisie(copie, {"Q1": 2}, {})

    def panne(*args):
        raise OSError("arrêt avant promotion")

    with monkeypatch.context() as fail:
        fail.setattr(circuit.ancrage, "confirmer", panne)
        with pytest.raises(OSError, match="promotion"):
            circuit.verrouiller(copie)
    reprise = charger_circuit(store, identifier, base)
    assert reprise.verifier_journal() == []
    assert reprise.est_verrouillee(copie)
    reprise.renoncer_verification(copie, "Fournisseur indisponible.")
    lignes = list(map(json.loads, reprise.journal.read_bytes().splitlines()))
    assert len(lignes) == 2
    assert reprise.preuve_journal()["n"] == 2
    lignes[-1]["donnees"]["motif"] = "Motif changé hors du poste."
    lignes[-1]["empreinte"] = modele.empreinte(lignes[-1]["donnees"])
    lignes[-1].pop("sha256")
    lignes[-1]["sha256"] = modele.empreinte(lignes[-1])
    reprise.journal.write_text("\n".join(map(modele.canon, lignes)) + "\n")
    assert reprise.verifier_journal()
    with pytest.raises(modele.Refus, match="journal"):
        reprise.saisie(copie)


def test_historique_sha_est_ancre_sans_modifier_ses_octets(evaluation):
    from atelier.circuit_runtime import charger_circuit

    store, identifier, base, copie = evaluation
    modele = charger_module("modele")
    historique = modele.Circuit(base)
    historique.enregistrer_saisie(copie, {"Q1": 2}, {})
    historique.verrouiller(copie)
    prefixe = historique.journal.read_bytes()
    assert "signature" not in json.loads(prefixe)
    circuit = charger_circuit(store, identifier, base)
    assert circuit.preuve_journal()["n"] == 1
    assert circuit.journal.read_bytes() == prefixe
    circuit.renoncer_verification(copie, "Fournisseur indisponible.")
    assert circuit.verifier_journal() == []
    assert circuit.journal.read_bytes().startswith(prefixe)
    circuit.journal.write_bytes(prefixe)
    assert any("tronqué" in erreur for erreur in circuit.verifier_journal())


def test_ecritures_concurrentes_et_ancre_liee_a_l_evaluation(evaluation):
    from atelier.circuit_integrite import AncrageCircuit
    from atelier.circuit_runtime import charger_circuit

    store, identifier, base, copie = evaluation
    first = charger_circuit(store, identifier, base)
    second = charger_circuit(store, identifier, base)
    autre_copie = "C002"
    first.enregistrer_saisie(copie, {"Q1": 2}, {})
    second.enregistrer_saisie(autre_copie, {"Q1": 3}, {})
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(circuit.verrouiller, code)
                   for circuit, code in [(first, copie), (second, autre_copie)]]
        for future in futures:
            future.result(timeout=5)
    assert first.preuve_journal()["n"] == 2
    assert first.ancrage.lire()["intention"] is None
    foreign = AncrageCircuit(store.config, identifier, "a" * 32)
    with pytest.raises(charger_module("modele").Refus, match="autre évaluation"):
        foreign.lire()


def test_une_intention_non_ecrite_ne_bloque_pas_la_reprise(evaluation, monkeypatch):
    from atelier.circuit_runtime import charger_circuit

    store, identifier, base, copie = evaluation
    circuit = charger_circuit(store, identifier, base)
    circuit.enregistrer_saisie(copie, {"Q1": 2}, {})
    preparer = circuit.ancrage.preparer

    def panne(*args):
        preparer(*args)
        raise OSError("avant l’écriture")

    with monkeypatch.context() as fail:
        fail.setattr(circuit.ancrage, "preparer", panne)
        with pytest.raises(OSError, match="avant l’écriture"):
            circuit.verrouiller(copie)
    reprise = charger_circuit(store, identifier, base)
    assert reprise.verifier_journal() == []
    assert not reprise.est_verrouillee(copie)
    reprise.verrouiller(copie)
    assert reprise.preuve_journal()["n"] == 1


def test_le_bilan_replie_l_empreinte_et_l_apercu_eleve_l_omet(evaluation):
    from atelier.circuit_runtime import charger_circuit

    store, identifier, base, copie = evaluation
    circuit = charger_circuit(store, identifier, base)
    circuit.enregistrer_saisie(copie, {"Q1": 2}, {})
    circuit.verrouiller(copie)
    circuit.renoncer_verification(copie, "Fournisseur indisponible.")
    charger_module("modele").ecrire_json(base / "04_bilans" / copie / "bilan.json",
                                        {**circuit.identite, "copie": copie, "appreciation": "Bilan fictif."})
    dernier = circuit.valider_bilan(copie)
    with browser(store) as client:
        base_url = f"/circuit/{identifier}/copie/{copie}"
        bilan = client.get(base_url + "/bilan")
        assert bilan.status_code == 200
        assert re.search(r'<details[^>]*>\s*<summary>Détails techniques</summary>.*?Empreinte du journal · 3 / <code>'
                         + dernier["sha256"][:8], bilan.text, re.S)
        assert "0 question revalorisée" in bilan.text
        assert dernier["sha256"] not in bilan.text
        eleve = client.get(base_url + "/restitution")
        assert eleve.status_code == 200
        assert "Empreinte du journal" not in eleve.text
        assert dernier["sha256"][:8] not in eleve.text


def test_l_archive_age_restaure_la_cle_et_l_ancre_hors_des_copies(evaluation, tmp_path):
    from atelier.backup import create_backup, restore_backup
    from atelier.circuit_runtime import charger_circuit

    store, identifier, base, copie = evaluation
    cir = charger_circuit(store, identifier, base)
    cir.enregistrer_saisie(copie, {"Q1": 2}, {})
    cir.verrouiller(copie)
    avant = cir.preuve_journal()
    key = tmp_path / "destinataire.agekey"
    subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
    recipient = subprocess.check_output(["age-keygen", "-y", str(key)], text=True).strip()
    archive = tmp_path / "circuit.age"
    assert create_backup(store, recipient, archive)["format"] == 3
    restored = tmp_path / "restauration"
    assert restore_backup(archive, key, restored)["format"] == 3
    restored_store = Store(restored)
    restored_circuit = charger_circuit(restored_store, identifier, circuit_base(restored_store, identifier))
    assert restored_circuit.preuve_journal() == avant
    assert restored_circuit.saisie(copie)["points"] == {"Q1": 2}
    assert stat.S_IMODE(restored_circuit.ancrage.fichier.stat().st_mode) == 0o600
    assert not restored_circuit.ancrage.fichier.is_relative_to(restored_circuit.base)
    restored_circuit.renoncer_verification(copie, "Scan inexploitable.")
    assert restored_circuit.preuve_journal()["n"] == 2
