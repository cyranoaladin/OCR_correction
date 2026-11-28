"""Cohérence de la notation relue et du résultat IA confronté."""

import json
import os

import pytest

from modele import Refus
from test_modele import ev, ia, saisie_verrouillee


POINTS = {"1.1": 4, "1.2": 6}
CREDITS = {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4}


def test_confirmation_obsolete_ne_verrouille_pas_un_autre_brouillon(ev):
    ev.enregistrer_saisie("C01", POINTS, {})
    revision = ev.revision_saisie("C01")
    modification = {"1.1": 5, "1.2": 6}
    ev.enregistrer_saisie("C01", modification, {"1.1": "preuve retrouvée"})

    with pytest.raises(Refus, match="modifiée"):
        ev.verrouiller("C01", revision_attendue=revision)
    assert not ev.est_verrouillee("C01")
    assert ev.saisie("C01")["points"] == modification
    ev.verrouiller("C01", revision_attendue=ev.revision_saisie("C01"))
    assert ev.est_verrouillee("C01")


def test_etat_verification_distingue_absence_refus_et_disponibilite(ev):
    saisie_verrouillee(ev)
    assert ev.etat_verification("C01")["code"] == "attente"
    ia(ev, "C01", CREDITS)
    resultat = ev.base / "03_corrections/C01/decisions_finales.json"
    date_valide = resultat.stat().st_mtime
    os.utime(resultat, (1, 1))
    assert ev.etat_verification("C01")["code"] == "refusee"
    assert "antérieure" in ev.etat_verification("C01")["cause"]
    os.utime(resultat, (date_valide, date_valide))
    assert ev.etat_verification("C01")["code"] == "disponible"


def test_correction_ia_avec_ligne_malformee_est_un_refus_metier(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", CREDITS)
    resultat = ev.base / "03_corrections/C01/decisions_finales.json"
    source = json.loads(resultat.read_text())
    source["criteres"].append("critère sans identifiant")
    resultat.write_text(json.dumps(source))
    with pytest.raises(Refus, match="critères"):
        ev.confronter("C01")


def test_points_ia_cumules_ne_depassent_pas_le_maximum_de_la_question(ev):
    ev.questions["1.1"] = 5
    saisie_verrouillee(ev)
    ia(ev, "C01", CREDITS)
    with pytest.raises(Refus, match="question.*hors barème"):
        ev.confronter("C01")


def test_confrontation_legacy_journalisee_introuvable_ne_peut_pas_etre_remplacee(ev, monkeypatch):
    saisie_verrouillee(ev)
    ia(ev, "C01", CREDITS)
    inscrire = ev._inscrire

    def ancien_evenement(*args, **kw):
        return inscrire(*args, **{**kw, "conserver": False})

    with monkeypatch.context() as p:
        p.setattr(ev, "_inscrire", ancien_evenement)
        ev.confronter("C01")
    journal = ev.journal.read_bytes()
    (ev.dossier / "confrontation/C01.json").unlink()

    with pytest.raises(Refus, match="introuvable"):
        ev.confrontation("C01")
    with pytest.raises(Refus, match="introuvable"):
        ev.confronter("C01")
    assert ev.journal.read_bytes() == journal


def test_brouillon_malforme_est_refuse_comme_alteration(ev):
    ev.enregistrer_saisie("C01", POINTS, {})
    (ev.dossier / "saisie/C01.json").write_text("[]")
    with pytest.raises(Refus, match="saisie"):
        ev.saisie("C01")


@pytest.mark.parametrize("contenu", ["[]", "null", '{"1.1": null}'])
def test_fichier_arbitrages_non_objet_est_refuse(ev, contenu):
    saisie_verrouillee(ev)
    ia(ev, "C01", CREDITS)
    ev.confronter("C01")
    fichier = ev.dossier / "arbitrages/C01.json"
    fichier.parent.mkdir()
    fichier.write_text(contenu)
    with pytest.raises(Refus, match="arbitrages"):
        ev.arbitrages("C01")


def test_confrontation_ne_modifie_pas_un_journal_altere(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", CREDITS)
    evenement = json.loads(ev.journal.read_text())
    evenement["horodatage"] = "2026-01-01T00:00:00+00:00"
    ev.journal.write_text(json.dumps(evenement) + "\n")
    journal = ev.journal.read_bytes()
    with pytest.raises(Refus, match="journal.*altéré"):
        ev.confronter("C01")
    assert ev.journal.read_bytes() == journal
    assert not (ev.dossier / "confrontation/C01.json").exists()


def test_preuves_utilisent_les_questions_du_bareme_sans_deduire_du_prefixe(ev):
    ev.bareme["questions"][0]["criteres"][0]["id"] = "preuve-A"
    ev.criteres["preuve-A"] = ev.criteres.pop("1.1.1")
    saisie_verrouillee(ev)
    ia(ev, "C01", {"preuve-A": 4, "1.1.2": 2, "1.2.1": 4})
    ev.confronter("C01")

    preuves = ev.preuves_confrontees("C01")
    assert [critere["id"] for critere in preuves["1.1"]] == ["preuve-A", "1.1.2"]


def test_arbitrage_en_onglet_obsolete_refuse_une_nouvelle_confrontation(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", CREDITS)
    ev.confronter("C01")
    premiere = ev.lecture_arbitrage("C01")["revision"]

    ev.annuler_confrontation("C01", "nouvel examen requis")
    ia(ev, "C01", {**CREDITS, "1.1.2": 3})
    ev.confronter("C01")
    seconde = ev.lecture_arbitrage("C01")["revision"]
    assert premiere != seconde
    with pytest.raises(Refus, match="confrontation.*changé"):
        ev.arbitrer("C01", "1.1", True, "preuve revue", revision_attendue=premiere)
    assert ev.arbitrages("C01") == {}
    ev.arbitrer("C01", "1.1", True, "preuve revue", revision_attendue=seconde)


def test_annulation_en_onglet_obsolete_ne_supprime_pas_la_nouvelle_confrontation(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", CREDITS)
    ev.confronter("C01")
    premiere = ev.lecture_arbitrage("C01")["revision"]
    ev.annuler_confrontation("C01", "nouvel examen requis")
    ia(ev, "C01", {**CREDITS, "1.1.2": 3})
    ev.confronter("C01")
    nouvelle = ev.lecture_arbitrage("C01")["confrontation"]
    journal = ev.journal.read_bytes()

    with pytest.raises(Refus, match="confrontation.*changé"):
        ev.annuler_confrontation("C01", "motif de la première confrontation", revision_attendue=premiere)
    assert ev.confrontation("C01") == nouvelle
    assert ev.journal.read_bytes() == journal


@pytest.mark.parametrize("meme_decision", [False, True])
def test_annulation_en_onglet_obsolete_ne_supprime_pas_le_nouvel_arbitrage(ev, meme_decision):
    saisie_verrouillee(ev)
    ia(ev, "C01", CREDITS)
    ev.confronter("C01")
    instant = ev.horloge()
    ev.horloge = lambda: instant
    ev.arbitrer("C01", "1.1", True, "preuve sur la copie")
    avant = ev.lecture_arbitrage("C01")
    ev.annuler_arbitrage("C01", "1.1", "nouvel examen requis")
    actuelle = ev.arbitrer("C01", "1.1", meme_decision, "preuve sur la copie")
    if meme_decision:
        assert avant["decisions"]["1.1"] == actuelle
    journal = ev.journal.read_bytes()

    with pytest.raises(Refus, match="décision.*changé"):
        ev.annuler_arbitrage(
            "C01", "1.1", "motif de la première décision",
            revision_confrontation_attendue=avant["revision"], empreinte_attendue=avant["revisions_decisions"]["1.1"],
        )
    assert ev.arbitrages("C01") == {"1.1": actuelle}
    assert ev.journal.read_bytes() == journal


@pytest.mark.parametrize("accepte", [True, False])
def test_arbitrer_attend_le_retablissement_de_la_preuve_confrontee(ev, accepte):
    saisie_verrouillee(ev)
    ia(ev, "C01", CREDITS)
    ev.confronter("C01")
    resultat = ev.base / "03_corrections/C01/decisions_finales.json"
    original = resultat.read_bytes()
    journal = ev.journal.read_bytes()

    resultat.write_bytes(original + b" ")
    with pytest.raises(Refus, match="changé"):
        ev.arbitrer("C01", "1.1", accepte, "je revois la preuve")
    assert ev.journal.read_bytes() == journal
    assert ev.arbitrages("C01") == {}

    resultat.write_bytes(original)
    assert ev.arbitrer("C01", "1.1", accepte, "preuve rétablie")["accepte"] is accepte
