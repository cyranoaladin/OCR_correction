from concurrent.futures import ThreadPoolExecutor
import json

import pytest

import modele
from app import creer_app
from modele import Circuit, Refus, ecrire_json
from test_modele import ev, ia, saisie_verrouillee


def preparer(ev, copie="C01"):
    saisie_verrouillee(ev, copie)
    ia(ev, copie, {"1.1.1": 4, "1.1.2": 4, "1.2.1": 8})


def test_echec_du_journal_ne_publie_pas_le_fichier_et_permet_de_reessayer(ev, monkeypatch):
    preparer(ev)
    trace = ev.journal.read_bytes()

    def panne(*args, **kwargs):
        raise OSError("journal indisponible")

    with monkeypatch.context() as p:
        p.setattr(ev, "_inscrire", panne)
        with pytest.raises(OSError, match="journal indisponible"):
            ev.confronter("C01")
    assert ev.journal.read_bytes() == trace
    assert not ev._fichier("confrontation", "C01").exists()
    ev.enregistrer_saisie("C02", {"1.1": 4}, {})
    assert ev.confronter("C01")["questions"]["1.1"]["ecart"] == 4


@pytest.mark.parametrize("queue", [b'{"n":', b"\xc3", b'{"n":99,"evenement":"non valide"}'])
def test_derniere_ligne_sans_lf_ignoree_puis_tronquee(ev, queue):
    preparer(ev)
    trace = ev.journal.read_bytes()
    ev.journal.write_bytes(trace + queue)
    assert ev.verifier_journal() == []
    assert ev.journal.read_bytes() == trace + queue
    ev.confronter("C01")
    nouveau = ev.journal.read_bytes()
    assert nouveau.startswith(trace) and nouveau.endswith(b"\n")
    assert len(nouveau.split(b"\n")) == len(trace.split(b"\n")) + 1
    assert ev.verifier_journal() == []


def test_ligne_corrompue_terminee_garde_le_blocage_global(ev):
    preparer(ev)
    trace = ev.journal.read_bytes() + b'{"n":\n'
    ev.journal.write_bytes(trace)
    with pytest.raises(Refus, match="journal"):
        ev.enregistrer_saisie("C02", {"1.1": 4}, {})
    assert ev.journal.read_bytes() == trace


@pytest.mark.parametrize("operation", ["confrontation", "arbitrage", "annulation_arbitrage", "annulation_confrontation"])
def test_apres_journal_durable_le_fichier_est_rejoue_une_fois(ev, monkeypatch, operation):
    preparer(ev)
    ciblage = ev._fichier("confrontation" if operation.endswith("confrontation") else "arbitrages", "C01")
    archive = ciblage.with_name("C01.annulee-1.json.bak")
    ancienne_confrontation = None
    if operation != "confrontation":
        ancienne_confrontation = ev.confronter("C01")
    if operation == "annulation_arbitrage":
        ev.arbitrer("C01", "1.1", True, "Justification visible")
    actions = {
        "confrontation": lambda: ev.confronter("C01"),
        "arbitrage": lambda: ev.arbitrer("C01", "1.1", True, "Justification visible"),
        "annulation_arbitrage": lambda: ev.annuler_arbitrage("C01", "1.1", "Relecture"),
        "annulation_confrontation": lambda: ev.annuler_confrontation("C01", "Relecture"),
    }
    avant = ev.journal.read_bytes()

    def panne(*args, **kwargs):
        raise OSError("projection indisponible")

    with monkeypatch.context() as p:
        p.setattr(modele, "ecrire_json", panne)
        if operation == "annulation_confrontation":
            p.setattr(modele.os, "link", panne)
        with pytest.raises(OSError, match="projection indisponible"):
            actions[operation]()
    engage = ev.journal.read_bytes()
    assert engage.startswith(avant) and len(engage.splitlines()) == len(avant.splitlines()) + 1
    repris = Circuit(ev.base)
    if operation == "confrontation":
        assert repris.confrontation("C01")["questions"]["1.1"]["ecart"] == 4
    elif operation == "annulation_confrontation":
        assert repris.confrontation("C01") is None
    else:
        assert ("1.1" in repris.arbitrages("C01")) == (operation == "arbitrage")
    repris.reconcilier("C01")
    repris.reconcilier("C01")
    assert repris.journal.read_bytes() == engage
    if operation == "annulation_confrontation":
        assert not ciblage.exists()
        assert json.loads(archive.read_text()) == ancienne_confrontation
    else:
        assert ciblage.is_file()
    assert repris.verifier_journal() == []


def test_fichier_sans_trace_bloque_seulement_sa_copie(ev):
    preparer(ev, "C01")
    orphan = ev._fichier("confrontation", "C01")
    ecrire_json(orphan, {"version": "orpheline"})
    assert ev.verifier_journal() == ["confrontation/C01.json sans trace au journal"]
    ev.enregistrer_saisie("C02", {"1.1": 4}, {})
    assert ev.saisie("C02")["points"] == {"1.1": 4}
    with pytest.raises(Refus, match="sans trace"):
        ev.confronter("C01")
    assert json.loads(orphan.read_text()) == {"version": "orpheline"}


def test_orphelin_affiche_seulement_sur_la_ligne_concernee(ev):
    preparer(ev, "C01")
    for copie in ("C01", "C02"):
        (ev.base / "01_pages" / copie).mkdir(parents=True)
    ecrire_json(ev._fichier("confrontation", "C01"), {"version": "orpheline"})
    client = creer_app(ev.base).test_client()
    tableau = client.get("/").get_data(as_text=True)
    assert "Copie altérée" in tableau
    assert "Actions suspendues" not in tableau
    assert client.get("/copie/C01").status_code == 409
    assert client.get("/copie/C02").status_code == 200
    assert client.get("/reprendre/C02").location == "/copie/C02"
    revue = client.get("/revue").get_data(as_text=True)
    assert "confrontation/C01.json sans trace au journal" in revue
    assert "Journal du circuit altéré" not in revue


def test_annulation_necrase_pas_une_archive_d_une_autre_version(ev):
    preparer(ev)
    ev.confronter("C01")
    archive = ev._fichier("confrontation", "C01").with_name("C01.annulee-1.json.bak")
    ecrire_json(archive, {"version": "autre"})
    journal = ev.journal.read_bytes()
    avant = archive.read_bytes()
    with pytest.raises(Refus, match="archive.*autre version"):
        ev.annuler_confrontation("C01", "Relecture")
    assert ev.journal.read_bytes() == journal and archive.read_bytes() == avant
    assert ev.confrontation("C01") is not None


def test_rejeu_refuse_un_fichier_d_une_autre_version(ev):
    preparer(ev)
    ev.confronter("C01")
    ev.arbitrer("C01", "1.1", True, "Justification visible")
    ev.arbitrer("C01", "1.2", False, "Preuve insuffisante")
    copie = ev._fichier("arbitrages", "C01")
    ecrire_json(copie, {})
    avant = copie.read_bytes()
    with pytest.raises(Refus, match="altéré|modifiée"):
        ev.reconcilier("C01")
    assert copie.read_bytes() == avant


def test_arbitrage_et_reconciliation_concurrents(ev, monkeypatch):
    preparer(ev)
    ev.confronter("C01")
    with monkeypatch.context() as p:
        def panne(*args, **kwargs):
            raise OSError("projection indisponible")

        p.setattr(modele, "ecrire_json", panne)
        with pytest.raises(OSError):
            ev.arbitrer("C01", "1.1", True, "Justification visible")
    with ThreadPoolExecutor(max_workers=2) as pool:
        actions = (pool.submit(ev.reconcilier, "C01"),
                   pool.submit(ev.arbitrer, "C01", "1.2", False, "Preuve insuffisante"))
        for action in actions:
            action.result(timeout=5)
    assert set(ev.arbitrages("C01")) == {"1.1", "1.2"}
    assert ev.verifier_journal() == []
