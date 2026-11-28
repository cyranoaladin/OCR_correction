import pytest

from modele import Circuit, Refus
from test_modele import ev, saisie_verrouillee  # noqa: F401


def test_la_facade_garde_les_trois_domaines_et_une_revue_publique(ev):
    saisie_verrouillee(ev)
    assert isinstance(ev, Circuit)
    assert Circuit.verifier_chaine_journal.__module__ == "journal"
    assert Circuit.apercu_harmonisation.__module__ == "harmonisation"
    assert Circuit.lecture_bilan.__module__ == "bilan"
    assert ev.cellules_revue("C01")["1.1"]["points"] == 4
    matrice, journal = ev.instantane_revue(["C01", "C02"])
    assert journal == [] and matrice["C01"]["cellules"]["1.2"]["verrouillee"]
    assert matrice["C02"]["cellules"]["1.1"]["points"] is None


def test_ecriture_atomique_circuit_peut_refuser_un_ancien_fichier(ev):
    destination = ev.dossier / "essai-atomique.json"
    ev.ecriture_atomique(destination, b'{}', version_attendue=None)
    assert destination.read_bytes() == b'{}'
    with pytest.raises(Refus, match="modifié"):
        ev.ecriture_atomique(destination, b'[]', version_attendue=b'[]')
    assert destination.read_bytes() == b'{}'
    ev.ecriture_atomique(destination, b'[]', version_attendue=b'{}')
    assert destination.read_bytes() == b'[]'
