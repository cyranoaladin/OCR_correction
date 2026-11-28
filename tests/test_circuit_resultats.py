import codecs
import csv
import io
import re
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from atelier.circuit_preparation import circuit_base
from atelier.circuit_runtime import charger_module
from atelier.copies import CopyInput, CopyPatch, create_copy, patch_copy, update_roster_attendance
from atelier.documents import prepare_upload
from atelier.school import CsvInput, import_csv
from atelier.store import Store
from atelier.worker import apply_import
from test_audit_pedagogie import printed
from test_circuit_preparation import _confirm, _evaluation, _instructions, _preview, _route
from test_core import new_client


@pytest.fixture
def poste_resultats(tmp_path):
    store = Store(tmp_path)
    store.init()
    with store.transaction(write=True) as conn:
        import_csv(conn, CsvInput(year="2026-2027", csv=(
            "student_id;nom;prenom;classe\n"
            "001;\"L’Écuyer; Ouest\";Zoé;TD\n002;=FORMULE_FICTIVE;Sacha;TD\n"
            "003;Témoin absent;Ana;TD\n004;Témoin dispensé;Léo;TD\n005;Témoin en attente;Noé;TD\n"
            "006;-Témoin non remis;Lou;TD\n007;Témoin non importé;Mia;TD"
        )))
    identifier, _, _ = _evaluation(store, "Calcul fictif")
    with store.transaction(write=True) as conn:
        second, absent, exempt, non_remise, non_importee = [row["id"] for row in conn.execute(
            "SELECT id FROM student WHERE student_id IN ('002','003','004','006','007') ORDER BY student_id")]
        records = prepare_upload("autre-copie.png", printed("Une seconde réponse"), store.blobs)
        page = apply_import(conn, identifier, records, "scan")["page_ids"][0]
        copy = create_copy(conn, identifier, CopyInput(student_id=second, complete=True, page_ids=[page]))
        patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], masks=[{"page_id": page, "approved": True}]))
        update_roster_attendance(conn, identifier, absent, "absent")
        update_roster_attendance(conn, identifier, exempt, "exempt")
        update_roster_attendance(conn, identifier, non_remise, "not_submitted")
        update_roster_attendance(conn, identifier, non_importee, "not_imported")
    with new_client(tmp_path) as client:
        initial = client.get(_route(identifier) + "/resultats.csv")
        assert initial.status_code == 404
        assert _instructions(client, identifier).status_code == 200
        activated = _confirm(client, identifier, _preview(client, identifier)["revision"])
        assert activated.status_code == 200, activated.text
        from atelier.circuit_runtime import charger_circuit

        instant = datetime.now(timezone.utc) - timedelta(hours=1)
        times = iter(instant + timedelta(seconds=index) for index in range(60))
        base = circuit_base(store, identifier)
        yield client, identifier, charger_circuit(store, identifier, base, horloge=lambda: next(times))


def _bilan(circuit, code, unites, *, valider=False):
    modele = charger_module("modele")
    circuit.enregistrer_saisie(code, {"Q1": unites}, {})
    circuit.verrouiller(code)
    modele.ecrire_json(circuit.base / "03_corrections" / code / "decisions_finales.json",
                       {**circuit.fiche_verification(code), "criteres": [{"id": "C1", "unites": unites}]})
    circuit.confronter(code)
    modele.ecrire_json(circuit.base / "04_bilans" / code / "bilan.json",
                       {**circuit.identite, "copie": code, "appreciation": "Appréciation fictive."})
    if valider:
        circuit.valider_bilan(code)


def _csv(client, identifier):
    reponse = client.get(_route(identifier) + "/resultats.csv")
    assert reponse.status_code == 200, reponse.text
    assert reponse.headers["content-disposition"] == 'attachment; filename="saisie_pronote.csv"'
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.headers["content-type"].startswith("text/csv")
    assert reponse.content.startswith(codecs.BOM_UTF8)
    return list(csv.reader(io.StringIO(reponse.content.decode("utf-8-sig")), delimiter=";"))


def test_csv_pronote_inclut_tout_le_roster_et_seulement_les_notes_visees(poste_resultats):
    client, identifier, circuit = poste_resultats
    _bilan(circuit, "C001", 5, valider=True)
    _bilan(circuit, "C002", 0)
    tableau = client.get(f"/circuit/{identifier}/").text
    provisoire = re.search(r'<tr[^>]+data-copie-ligne="C002".*?</tr>', tableau, re.S)
    assert provisoire and "0,00" in provisoire[0] and "data-note-provisoire" in provisoire[0]
    assert _csv(client, identifier) == [
        ["NOM", "PRÉNOM", "NOTE", "ÉTAT"],
        ["L’Écuyer; Ouest", "Zoé", "12,50", "validée"],
        ["'=FORMULE_FICTIVE", "Sacha", "", "non validée"],
        ["Témoin absent", "Ana", "", "absent"],
        ["Témoin dispensé", "Léo", "", "dispensé"],
        ["Témoin en attente", "Noé", "", "non importée"],
        ["'-Témoin non remis", "Lou", "", "non remise"],
        ["Témoin non importé", "Mia", "", "non importée"],
    ]
    circuit.valider_bilan("C002")
    assert _csv(client, identifier)[2][2:] == ["0,00", "validée"]
    charger_module("modele").ecrire_json(
        circuit.base / "04_bilans" / "C001" / "bilan.json",
        {**circuit.identite, "copie": "C001", "appreciation": "Bilan retouché sans nouveau visa."})
    assert _csv(client, identifier)[1][2:] == ["", "non validée"]


def test_releve_imprimable_affiche_le_meme_perimetre_de_notes(poste_resultats):
    client, identifier, circuit = poste_resultats
    _bilan(circuit, "C001", 5, valider=True)
    _bilan(circuit, "C002", 3)
    reponse = client.get(_route(identifier) + "/resultats")
    assert reponse.status_code == 200, reponse.text
    assert reponse.headers["content-type"].startswith("application/pdf")
    assert reponse.content.startswith(b"%PDF-")
    texte = subprocess.run(["pdftotext", "-layout", "-", "-"], input=reponse.content,
                           capture_output=True, check=True).stdout.decode()
    for attendu in ("Relevé des résultats", "Calcul fictif", "L’Écuyer; Ouest", "12,50",
                    "Témoin absent", "Témoin dispensé", "non validée", "non remise", "non importée"):
        assert attendu in texte
    assert "7,50" not in texte


def test_tableau_nominatif_depuis_le_roster_et_pas_de_requete_nominative(poste_resultats):
    client, identifier, circuit = poste_resultats
    _bilan(circuit, "C001", 5, valider=True)
    path = f"/circuit/{identifier}/"
    reponse = client.get(path, params={"etat": "bilan_valide", "q": "identite-hors-url"})
    assert reponse.status_code == 200, reponse.text
    html = reponse.text
    assert "L’Écuyer; Ouest" in html and "Zoé" in html
    assert "Sacha" not in html
    assert "identite-hors-url" not in html and 'name="q"' not in html
    assert not re.search(r'href="[^"]*(?:\?|&amp;)q=', html)
    assert _route(identifier) + "/resultats.csv" in html
    assert _route(identifier) + "/resultats" in html
    assert not (circuit.base / "prive" / "correspondance.json").exists()
    assert not any("L’Écuyer".encode() in chemin.read_bytes()
                   for chemin in circuit.base.rglob("*.json"))
