"""Retouches pédagogiques et protection du visa, sur copies fictives."""
import hashlib
import json

import pytest

import bilan as stockage_bilan
import journal
from modele import Refus
from retouches import enregistrer_retours, lecture_retours
from test_modele import MOTIF_HARMONISATION, bilan_fictif, ev, preparer_harmonisation


def lire(circuit, copie="C03"):
    return lecture_retours(circuit, copie)


def sauver(circuit, lecture, champs, copie="C03"):
    return enregistrer_retours(circuit, copie, champs, empreinte_attendue=lecture["empreinte_bilan"],
                               revision_attendue=lecture["revision_note"])


def textes(*, appreciation="À poursuivre.", retours=None, annotations=None, plan=None):
    return {"appreciation": appreciation, "retours": retours or {}, "annotations": annotations or [],
            "plan_de_travail": plan or []}


def test_retouches_conservent_repere_champs_historiques_et_version_visitee(ev):
    preparer_harmonisation(ev)
    f = bilan_fictif(ev, "C03", {
        "copie": "C03", "appreciation": "Ancienne appréciation.",
        "questions": [{"id": "1.1", "retour": "À revoir.", "competence": "Argumenter"}],
        "annotations": [{"critere": "1.1.1", "page": 2, "y_pct": 28, "texte": "Ancienne annotation."}],
        "plan_de_travail": [{"conseil": "Revoir.", "question": "1.1", "ancien": 3}],
        "reussites": ["Structure correcte."], "champ_historique": {"source": "ancien format"},
    })
    octets_avant = f.read_bytes()
    note_avant = ev.note_finale("C03")
    ev.valider_bilan("C03")
    journal_avant = ev.journal.read_bytes()
    lecture = lire(ev)
    suivante = sauver(ev, lecture, textes(
        retours={"1.1": "Reprenez la justification.", "1.2": ""},
        annotations=["Vérifiez le signe."], plan=["Refaites cette étape."],
    ))
    bilan = suivante["bilan"]
    assert bilan["appreciation"] == "À poursuivre."
    assert bilan["questions"] == [{"id": "1.1", "retour": "Reprenez la justification.", "competence": "Argumenter"}]
    assert bilan["annotations"] == [{"critere": "1.1.1", "page": 2, "y_pct": 28, "texte": "Vérifiez le signe."}]
    assert bilan["plan_de_travail"] == [{"conseil": "Refaites cette étape.", "question": "1.1", "ancien": 3}]
    assert bilan["reussites"] == ["Structure correcte."]
    assert bilan["champ_historique"] == {"source": "ancien format"}
    archive = ev.dossier / "versions_bilan" / "C03" / f"{hashlib.sha256(octets_avant).hexdigest()}.json"
    assert archive.read_bytes() == octets_avant
    assert hashlib.sha256(f.read_bytes()).hexdigest() == suivante["empreinte_bilan"]
    assert ev.journal.read_bytes() == journal_avant
    assert ev.tracabilite("C03")["validation_bilan"] is None
    assert ev.note_finale("C03") == note_avant


def test_retouches_sans_changement_ne_reformatent_pas_le_fichier_ni_le_visa(ev):
    preparer_harmonisation(ev)
    f = bilan_fictif(ev, "C03", {})
    f.write_bytes(b'{  "appreciation"  : "Conserver ce bilan." }\n')
    visa = ev.valider_bilan("C03")
    avant = f.read_bytes()
    lecture = lire(ev)
    assert sauver(ev, lecture, textes(appreciation="Conserver ce bilan.", retours={"1.1": "", "1.2": ""})) == lecture
    assert f.read_bytes() == avant
    assert ev.tracabilite("C03")["validation_bilan"] == visa["horodatage"]
    assert not (ev.dossier / "versions_bilan").exists()


def test_retouches_refusent_un_deuxieme_onglet_sur_la_meme_version(ev):
    preparer_harmonisation(ev)
    f = bilan_fictif(ev, "C03", {"appreciation": "Version initiale."})
    premier = lire(ev)
    second = lire(ev)
    sauver(ev, premier, textes())
    avant = f.read_bytes()
    with pytest.raises(Refus, match="modifié"):
        sauver(ev, second, textes(appreciation="Ce retour serait perdu."))
    assert f.read_bytes() == avant
    assert len(list((ev.dossier / "versions_bilan/C03").glob("*.json"))) == 1


def test_retouches_preservent_le_bilan_externe_arrive_apres_l_archivage(ev, monkeypatch):
    preparer_harmonisation(ev)
    bilan = bilan_fictif(ev, "C03", {"appreciation": "Version relue."})
    lecture = lire(ev)
    nouveau = b'{"appreciation":"Version externe arrivee pendant la sauvegarde."}'
    ecrire = stockage_bilan._ecrire_octets

    def ecrire_et_recevoir(fichier, contenu, **options):
        ecrire(fichier, contenu, **options)
        if fichier.parent.parent.name == "versions_bilan":
            bilan.write_bytes(nouveau)

    monkeypatch.setattr(stockage_bilan, "_ecrire_octets", ecrire_et_recevoir)
    with pytest.raises(Refus, match="modifié"):
        sauver(ev, lecture, textes())
    assert bilan.read_bytes() == nouveau


def test_retouches_preservent_une_creation_externe_concurrente(ev, monkeypatch):
    preparer_harmonisation(ev)
    lecture = lire(ev)
    bilan = ev.base / "04_bilans/C03/bilan.json"
    nouveau = b'{"appreciation":"Premiere version externe."}'
    fsync = journal.os.fsync

    def synchroniser_et_recevoir(descripteur):
        fsync(descripteur)
        bilan.write_bytes(nouveau)

    monkeypatch.setattr(journal.os, "fsync", synchroniser_et_recevoir)
    with pytest.raises(Refus, match="créé"):
        sauver(ev, lecture, textes())
    assert bilan.read_bytes() == nouveau


def test_retouches_realignent_les_champs_de_score_apres_rectification(ev):
    preparer_harmonisation(ev)
    bilan_fictif(ev, "C03", {"appreciation": "À poursuivre.",
                           "points_par_question": {"1.1": 4, "1.2": 6}, "note_sur_20": 12.5})
    ancien = lire(ev)
    cibles = {"C03": 6}
    apercu = ev.apercu_harmonisation("C03", "1.1", cibles, MOTIF_HARMONISATION)
    ev.confirmer_harmonisation("C03", "1.1", cibles, MOTIF_HARMONISATION, revision_attendue=apercu["revision"],
                               depassement_confirme=True)
    with pytest.raises(Refus, match="notation"):
        sauver(ev, ancien, textes())
    lecture = lire(ev)
    assert lecture["bilan"]["points_par_question"] == {"1.1": 6, "1.2": 6}
    actuel = sauver(ev, lecture, textes())
    assert actuel["bilan"]["note_sur_20"] == 15.0
    assert ev.lecture_bilan("C03")["erreur_bilan"] is None


def test_retouches_peuvent_creer_un_bilan_absent_avec_un_retour(ev):
    preparer_harmonisation(ev)
    lecture = lire(ev)
    assert lecture["bilan"] == {} and lecture["empreinte_bilan"] == "absent"
    resultat = sauver(ev, lecture, textes(appreciation="", retours={"1.1": "Revoir le signe."}))
    assert resultat["bilan"]["questions"] == [{"id": "1.1", "retour": "Revoir le signe."}]
    assert ev.tracabilite("C03")["validation_bilan"] is None
    assert not (ev.dossier / "versions_bilan").exists()


@pytest.mark.parametrize("octets", [b"{", b"[]", b'{"copie":"C02","appreciation":"autre"}'])
def test_retouches_refusent_de_remplacer_un_bilan_invalide(ev, octets):
    preparer_harmonisation(ev)
    f = bilan_fictif(ev, "C03", {})
    f.write_bytes(octets)
    with pytest.raises(Refus):
        lire(ev)
    with pytest.raises(Refus):
        sauver(ev, {"empreinte_bilan": hashlib.sha256(octets).hexdigest(), "revision_note": "ancienne"}, textes())
    assert f.read_bytes() == octets
