"""Circuit « enseignant d'abord » : chaque porte a un témoin légitime et un témoin fautif."""
import json
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from modele import Circuit, Refus, empreinte_fichier

BAREME = {"unite_en_points": 0.25, "max_unites": 16,
          "questions": [{"id": "1.1", "max_unites": 8, "criteres": [{"id": "1.1.1", "max_unites": 4}, {"id": "1.1.2", "max_unites": 4}]},
                        {"id": "1.2", "max_unites": 8, "criteres": [{"id": "1.2.1", "max_unites": 8}]}]}


class Horloge:
    def __init__(self):
        self.t = datetime.now(timezone.utc) - timedelta(hours=2)

    def __call__(self):
        self.t += timedelta(minutes=1)
        return self.t


@pytest.fixture
def ev(tmp_path):
    (tmp_path / "00_references").mkdir()
    (tmp_path / "00_references" / "bareme_valide.json").write_text(json.dumps(BAREME))
    return Circuit(tmp_path, horloge=Horloge())


def ia(ev, copie, unites):
    """Décisions de la correction IA à l'aveugle, écrites après le verrouillage."""
    d = ev.base / "03_corrections" / copie
    d.mkdir(parents=True, exist_ok=True)
    f = d / "decisions_finales.json"
    f.write_text(json.dumps({"copie": copie, "criteres": [{"id": c, "unites": u} for c, u in unites.items()]}))
    futur = time.time() + 3600
    os.utime(f, (futur, futur))


def saisie_verrouillee(ev, copie="C01", points=None):
    ev.enregistrer_saisie(copie, points or {"1.1": 4, "1.2": 6}, {"1.1": "dérivée juste, signe non justifié"})
    ev.verrouiller(copie)


# --- Saisie du professeur ---
def test_saisie_complete_puis_verrouillage(ev):
    saisie_verrouillee(ev)
    assert ev.est_verrouillee("C01")
    assert ev.saisie("C01")["points"] == {"1.1": 4, "1.2": 6}


@pytest.mark.parametrize("points", [{"1.1": 4, "1.2": 9}, {"1.1": -1, "1.2": 0}, {"1.1": 1.5, "1.2": 0},
                                    {"1.1": 4, "1.2": 0, "9.9": 1}, {"1.1": True, "1.2": 0}])
def test_saisie_fautive_refusee(ev, points):
    with pytest.raises(Refus):
        ev.enregistrer_saisie("C01", points, {})


def test_saisie_incomplete_ne_se_verrouille_pas(ev):
    with pytest.raises(Refus):
        ev.verrouiller("C01")


def test_saisie_verrouillee_ne_se_modifie_plus(ev):
    saisie_verrouillee(ev)
    with pytest.raises(Refus):
        ev.enregistrer_saisie("C01", {"1.1": 8, "1.2": 8}, {})


def test_copie_au_nom_invalide_refusee(ev):
    with pytest.raises(Refus):
        ev.enregistrer_saisie("../x", {"1.1": 4, "1.2": 6}, {})


# --- Vérification par l'IA, à l'aveugle et après le verrouillage ---
def test_confrontation_legitime(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    c = ev.confronter("C01")
    assert c["questions"]["1.1"] == {"professeur": 4, "ia": 6, "ecart": 2, "nature": "hausse_proposee"}
    assert c["questions"]["1.2"]["nature"] == "baisse_signalee"


def test_confrontation_avant_verrouillage_refusee(ev):
    ev.enregistrer_saisie("C01", {"1.1": 4, "1.2": 6}, {})
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 4, "1.2.1": 8})
    with pytest.raises(Refus):
        ev.confronter("C01")


def test_correction_ia_anterieure_au_verrouillage_refusee(ev):
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 4, "1.2.1": 8})
    f = ev.base / "03_corrections" / "C01" / "decisions_finales.json"
    os.utime(f, (0, 0))
    saisie_verrouillee(ev)
    with pytest.raises(Refus):
        ev.confronter("C01")


def test_correction_ia_incomplete_refusee(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": None, "1.2.1": 8})
    with pytest.raises(Refus):
        ev.confronter("C01")


# --- Arbitrages et note finale ---
def test_hausse_acceptee_ajoute_les_points(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    ev.confronter("C01")
    ev.arbitrer("C01", "1.1", True, "signe justifié en marge, vu sur la copie")
    n = ev.note_finale("C01")
    assert n["points"] == {"1.1": 6, "1.2": 6}
    assert n["note_sur_20"] == 15.0 and n["note_professeur_sur_20"] == 12.5


def test_hausse_refusee_et_baisse_signalee_gardent_les_points_du_professeur(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    ev.confronter("C01")
    ev.arbitrer("C01", "1.1", False, "la justification n'est pas sur la copie")
    assert ev.note_finale("C01")["points"] == {"1.1": 4, "1.2": 6}


def test_note_finale_attend_toutes_les_decisions(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    ev.confronter("C01")
    with pytest.raises(Refus):
        ev.note_finale("C01")


@pytest.mark.parametrize("question,motif", [("1.2", "baisse"), ("1.1", "")])
def test_arbitrage_fautif_refuse(ev, question, motif):
    """Une baisse ne s'arbitre pas (les points du professeur restent) ; un arbitrage exige un motif."""
    saisie_verrouillee(ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    ev.confronter("C01")
    with pytest.raises(Refus):
        ev.arbitrer("C01", question, True, motif)


def test_accord_sans_arbitrage_donne_la_note_du_professeur(ev):
    saisie_verrouillee(ev, points={"1.1": 6, "1.2": 4})
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    ev.confronter("C01")
    assert ev.note_finale("C01")["note_sur_20"] == 12.5


# --- Validation du bilan et traçabilité ---
def test_bilan_valide_apres_note_et_tracabilite_ordonnee(ev):
    saisie_verrouillee(ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    ev.confronter("C01")
    ev.arbitrer("C01", "1.1", True, "justification vue en marge")
    b = ev.base / "04_bilans" / "C01"
    b.mkdir(parents=True)
    (b / "bilan.json").write_text('{"appreciation": "Justification vérifiée."}')
    ev.valider_bilan("C01")
    t = ev.tracabilite("C01")
    assert t["complet"] is True and t["hausses_acceptees"] == 1 and t["points_ajoutes_sur_20"] == 2.5
    assert t["saisie_professeur"] < t["verification_ia"] < t["validation_bilan"]
    assert set(t) == {"saisie_professeur", "verification_ia", "validation_bilan", "hausses_acceptees", "points_ajoutes_sur_20", "complet"}


def test_bilan_ne_se_valide_pas_avant_la_note(ev):
    saisie_verrouillee(ev)
    with pytest.raises(Refus):
        ev.valider_bilan("C01")


def test_copie_hors_circuit_na_pas_de_tracabilite(ev):
    assert ev.tracabilite("C09") is None


# --- Journal chaîné ---
def test_journal_intact_puis_altere(ev):
    saisie_verrouillee(ev)
    assert ev.verifier_journal() == []
    lignes = ev.journal.read_text().splitlines()
    e = json.loads(lignes[0])
    e["horodatage"] = "2026-01-01T00:00:00+00:00"
    lignes[0] = json.dumps(e)
    ev.journal.write_text("\n".join(lignes) + "\n")
    assert ev.verifier_journal()


@pytest.mark.parametrize("ligne", ["[]", "1", "null", '"texte"'])
def test_journal_refuse_une_entree_qui_n_est_pas_un_objet(ev, ligne):
    saisie_verrouillee(ev)
    ev.journal.write_text(ligne + "\n")
    assert ev.verifier_journal() == ["journal du circuit altéré : entrée illisible à la ligne 1"]
    with pytest.raises(Refus, match="ligne 1"):
        ev.est_verrouillee("C01")
    with pytest.raises(Refus, match="ligne 1"):
        ev.arbitrages("C01")


def test_saisie_modifiee_hors_outil_detectee(ev):
    saisie_verrouillee(ev)
    f = ev.dossier / "saisie" / "C01.json"
    d = json.loads(f.read_text())
    d["points"]["1.1"] = 8
    f.write_text(json.dumps(d))
    with pytest.raises(Refus):
        ev.saisie("C01")


def test_bloc_portail_seulement_si_circuit_complet(ev):
    from portail import bloc_portail
    saisie_verrouillee(ev)
    with pytest.raises(Refus):
        bloc_portail(ev.base, "C01", ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    ev.confronter("C01")
    ev.arbitrer("C01", "1.1", True, "justification vue en marge")
    (ev.base / "04_bilans" / "C01").mkdir(parents=True)
    (ev.base / "04_bilans" / "C01" / "bilan.json").write_text('{"appreciation": "Justification vérifiée."}')
    ev.valider_bilan("C01")
    b = bloc_portail(ev.base, "C01", ev)
    assert b["note"] == 15.0 and b["circuit"]["complet"] is True


# --- Intégrité après verrouillage (relecture indépendante du 26/11/2026) ---
def confrontee(ev, unites=None):
    saisie_verrouillee(ev)
    ia(ev, "C01", unites or {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    return ev.confronter("C01")


def falsifier(f, modif):
    d = json.loads(f.read_text())
    modif(d)
    f.write_text(json.dumps(d))


@pytest.mark.parametrize("modif", [lambda d: d["questions"]["1.2"].update(professeur=0),
                                   lambda d: d["questions"]["1.1"].update(ecart=4, ia=8)])
def test_confrontation_falsifiee_refusee(ev, modif):
    confrontee(ev)
    ev.arbitrer("C01", "1.1", False, "non vu sur la copie")
    assert ev.note_finale("C01")["note_sur_20"] == 12.5
    falsifier(ev.dossier / "confrontation" / "C01.json", modif)
    with pytest.raises(Refus):
        ev.note_finale("C01")


def test_arbitrage_falsifie_refuse(ev):
    confrontee(ev)
    ev.arbitrer("C01", "1.1", False, "non vu sur la copie")
    falsifier(ev.dossier / "arbitrages" / "C01.json", lambda d: d["1.1"].update(accepte=True))
    with pytest.raises(Refus):
        ev.note_finale("C01")


def test_reconfrontation_refusee(ev):
    confrontee(ev)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 4, "1.2.1": 8})
    with pytest.raises(Refus):
        ev.confronter("C01")


def test_annulation_de_confrontation_puis_nouvelle_verification(ev):
    """Témoin légitime : une vérification lancée à tort s'écarte, motif à l'appui, puis se refait."""
    confrontee(ev)
    ev.annuler_confrontation("C01", "IA lancée sur la mauvaise version des pages")
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 4, "1.2.1": 8})
    c = ev.confronter("C01")
    assert c["questions"]["1.2"]["nature"] == "hausse_proposee" and ev.verifier_journal() == []


def test_annulation_de_confrontation_refusee_apres_decision(ev):
    confrontee(ev)
    ev.arbitrer("C01", "1.1", True, "Preuve vérifiée.")
    with pytest.raises(Refus):
        ev.annuler_confrontation("C01", "trop tard")


@pytest.mark.parametrize("unites,copie", [({"1.1.1": 2.5, "1.1.2": 2, "1.2.1": 4}, "C01"), ({"1.1.1": 40, "1.1.2": 2, "1.2.1": 4}, "C01"),
                                          ({"1.1.1": -1, "1.1.2": 2, "1.2.1": 4}, "C01"), ({"1.1.1": 4, "1.2.1": 4}, "C01"),
                                          ({"1.1.1": 4, "1.1.2": 2, "1.2.1": 4, "9.9.9": 1}, "C01"), ({"1.1.1": 4, "1.1.2": 2, "1.2.1": 4}, "AUTRE")])
def test_correction_ia_hors_bareme_ou_d_une_autre_copie_refusee(ev, unites, copie):
    saisie_verrouillee(ev)
    ia(ev, "C01", unites)
    if copie != "C01":
        falsifier(ev.base / "03_corrections" / "C01" / "decisions_finales.json", lambda d: d.update(copie=copie))
    with pytest.raises(Refus):
        ev.confronter("C01")


def test_annulation_d_arbitrage_puis_nouvelle_decision(ev):
    confrontee(ev)
    ev.arbitrer("C01", "1.1", False, "clic par erreur")
    ev.annuler_arbitrage("C01", "1.1", "erreur de clic")
    ev.arbitrer("C01", "1.1", True, "justification vue en marge")
    assert ev.note_finale("C01")["note_sur_20"] == 15.0 and ev.verifier_journal() == []


def test_bilan_modifie_apres_validation_n_est_plus_valide(ev):
    confrontee(ev)
    ev.arbitrer("C01", "1.1", True, "Preuve vérifiée.")
    (ev.base / "04_bilans" / "C01").mkdir(parents=True)
    f = ev.base / "04_bilans" / "C01" / "bilan.json"
    f.write_text('{"appreciation": "Justification vérifiée."}')
    ev.valider_bilan("C01")
    assert ev.tracabilite("C01")["complet"] is True
    with pytest.raises(Refus):
        ev.annuler_arbitrage("C01", "1.1", "trop tard")
    f.write_text('{"appreciation": "modifiée"}')
    t = ev.tracabilite("C01")
    assert t["complet"] is False and t["validation_bilan"] is None


def test_confrontation_sans_trace_au_journal_detectee(ev):
    confrontee(ev)
    ev.journal.write_text("")
    assert ev.verifier_journal()


def test_deux_decisions_simultanees_gardent_le_journal_intact(ev):
    import threading
    confrontee(ev, {"1.1.1": 4, "1.1.2": 4, "1.2.1": 8})
    fils = [threading.Thread(target=ev.arbitrer, args=("C01", q, True, "Preuve vérifiée.")) for q in ("1.1", "1.2")]
    for f in fils:
        f.start()
    for f in fils:
        f.join()
    assert ev.verifier_journal() == [] and len(ev.arbitrages("C01")) == 2


def preparer_harmonisation(ev, *, attendre=False):
    for copie in ("C01", "C02", "C03"):
        saisie_verrouillee(ev, copie)
        ia(ev, copie, {"1.1.1": 4, "1.1.2": 2 if copie != "C03" else 0, "1.2.1": 8 if attendre else 6})
        ev.confronter(copie)
        if copie != "C03":
            ev.arbitrer(copie, "1.1", True, "Une justification figure sur la copie.")


MOTIF_HARMONISATION = "La méthode justifie le même crédit."


def apercu_harmonisation(ev, cibles):
    return ev.apercu_harmonisation("C01", "1.1", cibles, MOTIF_HARMONISATION, origine="arbitrage")


def confirmer_harmonisation(ev, cibles, revision):
    return ev.confirmer_harmonisation(
        "C01", "1.1", cibles, MOTIF_HARMONISATION, origine="arbitrage", revision_attendue=revision,
        depassement_confirme=True,
    )


def test_harmonisation_ajoute_seulement_la_difference_et_ne_compte_qu_une_hausse(ev):
    preparer_harmonisation(ev)
    cibles = {"C02": 7, "C03": 4}
    apercu = apercu_harmonisation(ev, cibles)
    assert apercu["cibles"] == {
        "C02": {"acquis": 6, "cible": 7, "resultat": 7, "credit": 1, "depasse_source": True},
        "C03": {"acquis": 4, "cible": 4, "resultat": 4, "credit": 0, "depasse_source": False},
    }
    avant = ev.journal.read_bytes()
    confirmer_harmonisation(ev, cibles, apercu["revision"])
    apres = ev.journal.read_bytes()
    assert len(apres.splitlines()) == len(avant.splitlines()) + 1
    assert ev.note_finale("C02")["points"] == {"1.1": 7, "1.2": 6}
    assert ev.note_finale("C02")["hausses_acceptees"] == 1
    try:
        confirmer_harmonisation(ev, cibles, apercu["revision"])
    except Refus:
        pass
    assert ev.journal.read_bytes() == apres
    assert ev.note_finale("C03")["points"]["1.1"] == 4


def test_harmonisation_apercu_perime_apres_annulation_de_la_source(ev):
    preparer_harmonisation(ev)
    cibles = {"C02": 7}
    apercu = apercu_harmonisation(ev, cibles)
    ev.annuler_arbitrage("C01", "1.1", "Nouvelle lecture.")
    avant = ev.journal.read_bytes()
    with pytest.raises(Refus):
        confirmer_harmonisation(ev, cibles, apercu["revision"])
    assert ev.journal.read_bytes() == avant
    assert ev.note_finale("C02")["points"]["1.1"] == 6


def test_harmonisation_acquise_malgre_annulation_source_et_cible(ev):
    preparer_harmonisation(ev)
    cibles = {"C02": 7, "C03": 6}
    confirmer_harmonisation(ev, cibles, apercu_harmonisation(ev, cibles)["revision"])
    ev.annuler_arbitrage("C01", "1.1", "Nouvelle lecture de la source.")
    assert ev.note_finale("C03")["points"]["1.1"] == 6
    with pytest.raises(Refus, match="hausses à décider"):
        ev.note_finale("C01")
    ev.annuler_arbitrage("C02", "1.1", "Nouvelle lecture de la cible.")
    assert ev.plancher_rectification("C02", "1.1") == 7
    assert ev.planchers_rectification("C02") == {"1.1": 7}
    ev.arbitrer("C02", "1.1", False, "Le crédit vient du réexamen indépendant.")
    assert ev.note_finale("C02")["points"]["1.1"] == 7


def test_harmonisation_ne_cree_pas_de_plancher_si_credit_deja_acquis(ev):
    preparer_harmonisation(ev)
    cibles = {"C02": 6, "C03": 6}
    confirmer_harmonisation(ev, cibles, apercu_harmonisation(ev, cibles)["revision"])
    ev.annuler_arbitrage("C02", "1.1", "Nouvelle lecture.")
    ev.arbitrer("C02", "1.1", False, "Le crédit n'est plus justifié.")
    assert ev.note_finale("C02")["points"]["1.1"] == 4


def test_harmonisation_controle_uniquement_l_attente_sur_la_question_cible(ev):
    preparer_harmonisation(ev, attendre=True)
    cibles = {"C03": 6}
    confirmer_harmonisation(ev, cibles, apercu_harmonisation(ev, cibles)["revision"])
    assert ev.points_question("C03", "1.1") == 6
    with pytest.raises(Refus, match="hausse"):
        ev.points_question("C03", "1.2")


@pytest.mark.parametrize("cible,invalide", [("C02", 9), ("C02", True), ("C09", 6)])
def test_harmonisation_refuse_un_lot_mixte_invalide_sans_mutation(ev, cible, invalide):
    preparer_harmonisation(ev)
    avant = ev.journal.read_bytes()
    with pytest.raises(Refus):
        confirmer_harmonisation(ev, {"C03": 6, cible: invalide}, "aperçu inadapté")
    assert ev.journal.read_bytes() == avant
    assert ev.note_finale("C03")["points"]["1.1"] == 4


def test_harmonisation_refuse_de_rejouer_un_lot_altere(ev):
    preparer_harmonisation(ev)
    cibles = {"C02": 7, "C03": 6}
    apercu = apercu_harmonisation(ev, cibles)
    confirmer_harmonisation(ev, cibles, apercu["revision"])
    lignes = ev.journal.read_text().splitlines()
    assert MOTIF_HARMONISATION in lignes[-1]
    lignes[-1] = lignes[-1].replace(MOTIF_HARMONISATION, "Motif altéré.")
    ev.journal.write_text("\n".join(lignes) + "\n")
    avant = ev.journal.read_bytes()
    with pytest.raises(Refus, match="journal"):
        ev.note_finale("C02")
    with pytest.raises(Refus, match="journal"):
        apercu_harmonisation(ev, cibles)
    with pytest.raises(Refus, match="journal"):
        confirmer_harmonisation(ev, cibles, apercu["revision"])
    assert ev.journal.read_bytes() == avant


def test_harmonisation_deux_confirmations_concurrentes_ne_valident_qu_un_lot(ev):
    from concurrent.futures import ThreadPoolExecutor

    preparer_harmonisation(ev)
    cibles = {"C03": 6}
    revision = apercu_harmonisation(ev, cibles)["revision"]
    avant = len(ev.journal.read_bytes().splitlines())
    with ThreadPoolExecutor(max_workers=2) as executeur:
        futures = [executeur.submit(confirmer_harmonisation, ev, cibles, revision) for _ in range(2)]
    assert len([f for f in futures if f.exception() is None]) == 1
    assert len([f for f in futures if isinstance(f.exception(), Refus)]) == 1
    assert len(ev.journal.read_bytes().splitlines()) == avant + 1
    assert ev.note_finale("C03")["points"]["1.1"] == 6


def bilan_fictif(ev, copie, contenu):
    f = ev.base / "04_bilans" / copie / "bilan.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(contenu))
    return f


@pytest.mark.parametrize("contenu", [
    {},
    {"copie": "C09", "appreciation": "Autre copie."},
    {"questions": [{"id": "9.9", "retour": "Question inconnue."}]},
    {"questions": [{"id": "1.1", "retour": "Premier."}, {"id": "1.1", "retour": "Second."}]},
    {"annotations": [{"critere": "9.9.9", "texte": "Un critère inconnu."}]},
    {"appreciation": "Un point à vérifier.", "points_par_question": {"1.1": 4, "1.2": 9}},
    {"appreciation": "Un point à vérifier.", "note_sur_20": 14},
])
def test_bilan_refuse_valider_un_document_incompatible(ev, contenu):
    preparer_harmonisation(ev)
    bilan_fictif(ev, "C03", contenu)
    avec = ev.journal.read_bytes()
    with pytest.raises(Refus):
        ev.valider_bilan("C03")
    assert ev.journal.read_bytes() == avec


def test_bilan_refuse_un_contenu_modifie_apres_lecture(ev):
    preparer_harmonisation(ev)
    bilan_fictif(ev, "C03", {"appreciation": "Version lue.", "annotations": [{"critere": "1.1.1", "texte": "Première."}]})
    lecture = ev.lecture_bilan("C03")
    bilan_fictif(ev, "C03", {"appreciation": "Version lue.", "annotations": [{"critere": "1.1.1", "texte": "Deuxième."}]})
    with pytest.raises(Refus, match="modifi"):
        ev.valider_bilan("C03", empreinte_attendue=lecture["empreinte_bilan"], revision_attendue=lecture["revision_note"])
    assert ev.tracabilite("C03")["validation_bilan"] is None


def test_bilan_historique_suspendu_apres_rectification_et_revalide(ev):
    from portail import bloc_portail

    preparer_harmonisation(ev)
    f = bilan_fictif(ev, "C03", {"appreciation": "Forme historique et sans note."})
    with ev._verrou():
        ev._inscrire("validation_bilan", "C03", {"bilan": empreinte_fichier(f)})
    assert bloc_portail(ev.base, "C03", ev)["note"] == 12.5
    ancienne = ev.lecture_bilan("C03")
    cibles = {"C03": 6}
    confirmer_harmonisation(ev, cibles, apercu_harmonisation(ev, cibles)["revision"])
    assert ev.lecture_bilan("C03")["deja_valide"] is True
    with pytest.raises(Refus):
        bloc_portail(ev.base, "C03", ev)
    with pytest.raises(Refus, match="modifi"):
        ev.valider_bilan("C03", empreinte_attendue=ancienne["empreinte_bilan"], revision_attendue=ancienne["revision_note"])
    nouvelle = ev.lecture_bilan("C03")
    ev.valider_bilan("C03", empreinte_attendue=nouvelle["empreinte_bilan"], revision_attendue=nouvelle["revision_note"])
    assert bloc_portail(ev.base, "C03", ev)["note"] == 15.0


def test_bilan_suspendu_apres_rectification_sans_changement_de_note_arrondie(ev):
    from portail import bloc_portail

    ev.bareme["questions"][1]["max_unites"] = 200
    ev.bareme["questions"][1]["criteres"][0]["max_unites"] = 200
    ev.bareme["max_unites"] = 208
    f = ev.base / "00_references" / "bareme_valide.json"
    f.write_text(json.dumps(ev.bareme))
    ev = Circuit(ev.base, horloge=Horloge())
    saisie_verrouillee(ev, points={"1.1": 0, "1.2": 0})
    ia(ev, "C01", {"1.1.1": 0, "1.1.2": 0, "1.2.1": 0})
    ev.confronter("C01")
    bilan_fictif(ev, "C01", {"appreciation": "Relecture requise si les points changent.", "note_sur_20": 0})
    ev.valider_bilan("C01")
    assert bloc_portail(ev.base, "C01", ev)["note"] == 0
    apercu = ev.apercu_harmonisation("C01", "1.1", {"C01": 1}, MOTIF_HARMONISATION)
    ev.confirmer_harmonisation("C01", "1.1", {"C01": 1}, MOTIF_HARMONISATION, revision_attendue=apercu["revision"],
                               depassement_confirme=True)
    note = ev.note_finale("C01")
    assert (note["note_sur_20"], note["hausses_acceptees"], note["points_ajoutes_sur_20"]) == (0, 1, 0)
    with pytest.raises(Refus):
        bloc_portail(ev.base, "C01", ev)


def test_harmonisation_refuse_un_plancher_hors_bareme_apres_reouverture(ev):
    preparer_harmonisation(ev)
    cibles = {"C03": 8}
    confirmer_harmonisation(ev, cibles, apercu_harmonisation(ev, cibles)["revision"])
    bareme = ev.base / "00_references" / "bareme_valide.json"
    donnees = json.loads(bareme.read_text())
    donnees["questions"][0]["max_unites"] = 6
    donnees["max_unites"] = 14
    bareme.write_text(json.dumps(donnees))

    rouvert = Circuit(ev.base, horloge=Horloge())
    with pytest.raises(Refus, match="plancher.*hors barème"):
        rouvert.note_finale("C03")
    with pytest.raises(Refus, match="plancher.*hors barème"):
        rouvert.points_question("C03", "1.1")


def inscrire_visa_historique(ev, copie, contenu):
    f = bilan_fictif(ev, copie, contenu)
    with ev._verrou():
        ev._inscrire("validation_bilan", copie, {"bilan": empreinte_fichier(f)})


@pytest.mark.parametrize("contenu", [
    {"copie": "C09", "appreciation": "Appartient à une autre copie."},
    {"appreciation": "Points d'une autre version.", "points_par_question": {"1.1": 5, "1.2": 6}},
    {"appreciation": "Note d'une autre version.", "note_sur_20": 20},
])
def test_bilan_visa_historique_ne_couvre_pas_une_donnee_discordante(ev, contenu):
    from portail import bloc_portail

    preparer_harmonisation(ev)
    inscrire_visa_historique(ev, "C03", contenu)
    assert ev.lecture_bilan("C03")["erreur_bilan"]
    assert ev.tracabilite("C03")["validation_bilan"] is None
    with pytest.raises(Refus):
        bloc_portail(ev.base, "C03", ev)


def test_bilan_visa_historique_vide_reste_lisible(ev):
    from portail import bloc_portail

    preparer_harmonisation(ev)
    inscrire_visa_historique(ev, "C03", {})
    assert ev.tracabilite("C03")["complet"]
    assert bloc_portail(ev.base, "C03", ev)["note"] == 12.5


def test_bilan_repetition_du_meme_visa_conserve_sa_date(ev):
    preparer_harmonisation(ev)
    bilan_fictif(ev, "C03", {"appreciation": "Appréciation relue."})
    lecture = ev.lecture_bilan("C03")
    attendus = {"empreinte_attendue": lecture["empreinte_bilan"], "revision_attendue": lecture["revision_note"]}
    premier = ev.valider_bilan("C03", **attendus)
    avant = ev.journal.read_bytes()
    second = ev.valider_bilan("C03", **attendus)
    assert second == premier
    assert ev.journal.read_bytes() == avant
    assert ev.tracabilite("C03")["validation_bilan"] == premier["horodatage"]
