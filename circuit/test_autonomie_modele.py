"""Liaisons entre l’évaluation, le verrouillage et les fichiers de cette copie."""
import json
import os

import pytest

from modele import Circuit, Refus
from portail import bloc_portail
from test_modele import BAREME, Horloge, bilan_fictif, ia, saisie_verrouillee


EVAL_A = "1234567812344abc8def123456781234"
EVAL_B = "9876543298764abc8def987654329876"


def evaluation(base, identifiant):
    references = base / "00_references"
    references.mkdir(parents=True)
    (references / "bareme_valide.json").write_text(json.dumps(BAREME))
    if identifiant:
        (references / "circuit_evaluation.json").write_text(json.dumps({"version": 1, "evaluation_id": identifiant}))
    return Circuit(base, horloge=Horloge())


@pytest.fixture
def autonome(tmp_path):
    return evaluation(tmp_path, EVAL_A)


def enregistrer_resultat(circuit, enveloppe, copie="C01"):
    ia(circuit, copie, {"1.1.1": 4, "1.1.2": 1, "1.2.1": 6})
    fichier = circuit.base / "03_corrections" / copie / "decisions_finales.json"
    resultat = json.loads(fichier.read_text())
    resultat.update(enveloppe)
    fichier.write_text(json.dumps(resultat))
    return fichier


def test_fiche_suivant_verrouillage_stable_sans_points(autonome):
    assert autonome.identite == {"version": 1, "evaluation_id": EVAL_A}
    with pytest.raises(Refus, match="verrou"):
        autonome.fiche_verification("C01")
    saisie_verrouillee(autonome)
    fiche = autonome.fiche_verification("C01")
    assert set(fiche) == {"evaluation_id", "copie", "reference_verification"}
    assert (fiche["evaluation_id"], fiche["copie"]) == (EVAL_A, "C01")
    assert isinstance(fiche["reference_verification"], str) and fiche["reference_verification"]
    saisie_verrouillee(autonome, "C02")
    assert autonome.fiche_verification("C02")["reference_verification"] != fiche["reference_verification"]
    assert Circuit(autonome.base).fiche_verification("C01") == fiche


def test_resultat_ia_respecte_les_credits_autorises_du_critere(autonome):
    fichier = autonome.base / "00_references" / "bareme_valide.json"
    bareme = json.loads(fichier.read_text())
    bareme["questions"][0]["criteres"][0]["valeurs_unites"] = [0, 2]
    fichier.write_text(json.dumps(bareme))
    circuit = Circuit(autonome.base, horloge=Horloge())
    saisie_verrouillee(circuit)
    enregistrer_resultat(circuit, circuit.fiche_verification("C01"))
    with pytest.raises(Refus, match="crédit"):
        circuit.points_ia("C01")


def test_fiche_indisponible_pour_un_dossier_sans_identite(tmp_path):
    circuit = evaluation(tmp_path, None)
    assert circuit.identite is None
    saisie_verrouillee(circuit)
    with pytest.raises(Refus, match="identit"):
        circuit.fiche_verification("C01")


@pytest.mark.parametrize("enveloppe, cause", [
    ({}, "évaluation"),
    ({"evaluation_id": EVAL_A}, "référence"),
    ({"evaluation_id": EVAL_B, "reference_verification": "fausse"}, "évaluation"),
    ({"evaluation_id": EVAL_A, "reference_verification": "fausse"}, "référence"),
])
def test_resultat_non_lie_refuse_sans_ecriture(autonome, enveloppe, cause):
    saisie_verrouillee(autonome)
    enregistrer_resultat(autonome, enveloppe)
    avant = autonome.journal.read_bytes()
    etat = autonome.etat_verification("C01")
    assert etat["code"] == "refusee" and cause in etat["cause"]
    with pytest.raises(Refus, match=cause):
        autonome.points_ia("C01")
    with pytest.raises(Refus, match=cause):
        autonome.confronter("C01")
    assert autonome.confrontation("C01") is None
    assert autonome.journal.read_bytes() == avant


def test_resultat_autre_evaluation_avec_meme_code_copie_refuse(autonome, tmp_path):
    autre = evaluation(tmp_path / "autre", EVAL_B)
    saisie_verrouillee(autonome)
    saisie_verrouillee(autre)
    etranger = autre.fiche_verification("C01")
    enregistrer_resultat(autonome, etranger)
    with pytest.raises(Refus, match="évaluation"):
        autonome.confronter("C01")
    etranger["evaluation_id"] = EVAL_A
    enregistrer_resultat(autonome, etranger)
    with pytest.raises(Refus, match="référence"):
        autonome.confronter("C01")


def test_reference_correcte_ne_dispense_pas_du_controle_de_date(autonome):
    saisie_verrouillee(autonome)
    fichier = enregistrer_resultat(autonome, autonome.fiche_verification("C01"))
    os.utime(fichier, (0, 0))
    with pytest.raises(Refus, match="antérieure"):
        autonome.confronter("C01")


def test_reference_du_bareme_precedent_refusee_apres_reouverture(autonome):
    saisie_verrouillee(autonome)
    fiche = autonome.fiche_verification("C01")
    enregistrer_resultat(autonome, fiche)
    chemin_bareme = autonome.base / "00_references" / "bareme_valide.json"
    bareme = json.loads(chemin_bareme.read_text())
    bareme["questions"][0]["criteres"][0]["attendu"] = "La monotonie doit être justifiée."
    chemin_bareme.write_text(json.dumps(bareme))
    rouvert = Circuit(autonome.base)
    assert rouvert.fiche_verification("C01")["reference_verification"] != fiche["reference_verification"]
    assert rouvert.saisie("C01")["points"] == {"1.1": 4, "1.2": 6}
    with pytest.raises(Refus, match="référence"):
        rouvert.confronter("C01")


def confronter_avec_identite(circuit):
    saisie_verrouillee(circuit)
    enregistrer_resultat(circuit, circuit.fiche_verification("C01"))
    assert circuit.etat_verification("C01")["code"] == "disponible"
    assert circuit.confronter("C01")["questions"]["1.1"]["ecart"] == 1
    circuit.arbitrer("C01", "1.1", True, "Une justification apparaît dans la marge.")


@pytest.mark.parametrize("enveloppe, cause", [
    ({"copie": "C01"}, "évaluation"),
    ({"copie": "C01", "evaluation_id": EVAL_B}, "évaluation"),
    ({"evaluation_id": EVAL_A}, "copie"),
    ({"copie": "C02", "evaluation_id": EVAL_A}, "copie"),
])
def test_bilan_identifie_avec_champs_manquants_ou_etrangers_refuse(autonome, enveloppe, cause):
    confronter_avec_identite(autonome)
    bilan_fictif(autonome, "C01", {**enveloppe, "appreciation": "Justification vérifiée."})
    lecture = autonome.lecture_bilan("C01")
    assert cause in lecture["erreur_bilan"]
    with pytest.raises(Refus, match=cause):
        autonome.valider_bilan("C01")
    with pytest.raises(Refus):
        bloc_portail(autonome.base, "C01", autonome)


def test_bilan_identifie_validable_et_restituable(autonome):
    confronter_avec_identite(autonome)
    bilan_fictif(autonome, "C01", {"copie": "C01", "evaluation_id": EVAL_A, "appreciation": "Justification vérifiée."})
    autonome.valider_bilan("C01")
    assert bloc_portail(autonome.base, "C01", autonome)["points_par_question"] == {"1.1": 5, "1.2": 6}


def test_une_confrontation_historique_apres_annulation_garde_ses_preuves(autonome, monkeypatch):
    saisie_verrouillee(autonome)
    ancienne_fiche = autonome.fiche_verification("C01")
    enregistrer_resultat(autonome, ancienne_fiche)
    autonome.confronter("C01")
    autonome.annuler_confrontation("C01", "La première vérification est à écarter.")
    with monkeypatch.context() as historique:
        historique.setattr(autonome, "_fiche_pour_verrou", lambda *args, **kwargs: ancienne_fiche)
        enregistrer_resultat(autonome, {**ancienne_fiche, "version_historique": 2})
        autonome.confronter("C01")
    assert autonome.fiche_verification("C01") != ancienne_fiche
    assert autonome.preuves_confrontees("C01")["1.1"][0]["id"] == "1.1.1"
