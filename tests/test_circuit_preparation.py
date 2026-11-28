import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from atelier.assessment_routes import AssessmentInput, create_assessment, update_rubric
from atelier.copies import CopyInput, CopyPatch, create_copy, get_copy, page_records, patch_copy
from atelier.documents import prepare_upload
from atelier.grading import RubricInput
from atelier.school import CsvInput, import_csv
from atelier.store import Store, one
from atelier.worker import apply_import, apply_reference_import

from test_audit_pedagogie import printed


def _client(store):
    from atelier.circuit_preparation import router

    app = FastAPI()
    app.state.store = store
    app.include_router(router, prefix="/api/v1")
    return TestClient(app)


def _evaluation(store, title="Calcul fictif", *, criterion=None, mask=True, documents=True, extra_students=""):
    records = prepare_upload("copie-fictive.png", printed("Réponse à vérifier"), store.blobs)
    with store.transaction(write=True) as conn:
        if not conn.execute("SELECT 1 FROM school_group").fetchone():
            import_csv(conn, CsvInput(csv="student_id;nom;prenom;classe\n001;PERSONNEFICTIVE;Camille;TD" + extra_students,
                                     year="2026-2027"))
        group = one(conn, "SELECT id FROM school_group")
        student = one(conn, "SELECT id FROM student")
        assessment = create_assessment(conn, AssessmentInput(group_id=group["id"], title=title,
                                       date="2026-11-28", profile="Première EDS mathématiques"))
        identifier = assessment["id"]
        update_rubric(conn, identifier, RubricInput(
            version=1, subject=f"Sujet relu de {title}.", reference="Justifier le raisonnement.",
            expected_maximum="2", rubric=[{"id": "C1", "question": "Q1", "label": "Démarche",
                                          "max": "2", **(criterion or {})}]))
        if documents:
            for kind in ("subject", "reference"):
                reference = prepare_upload(f"{kind}.txt", b"Reference de test", store.blobs, extract_text=True)
                apply_reference_import(conn, identifier, reference, kind)
        page = apply_import(conn, identifier, records, "scan")["page_ids"][0]
        copy = create_copy(conn, identifier, CopyInput(student_id=student["id"], complete=True, page_ids=[page]))
        if mask:
            patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], masks=[
                {"page_id": page, "approved": True, "boxes": [[0, 0, .2, .2]]}]))
        return identifier, copy["id"], page


def _route(identifier):
    return f"/api/v1/assessments/{identifier}/circuit"


def _instructions(client, identifier, value=None):
    if value is None:
        value = {"version": 1, "instructions": ["  Relever les éléments visibles.  "]}
    if not isinstance(value, bytes):
        value = json.dumps(value).encode()
    return client.put(_route(identifier) + "/instructions",
                      files={"file": ("consignes.json", value, "application/json")})


def _preview(client, identifier):
    response = client.post(_route(identifier) + "/preview")
    assert response.status_code == 200, response.text
    return response.json()


def _confirm(client, identifier, revision, *, excluded=None):
    payload = {"revision": revision}
    if excluded is not None:
        payload["excluded"] = excluded
    return client.post(_route(identifier) + "/confirm", json=payload)


def _extra_copy(store, identifier, alt_id, *, complete=True):
    records = prepare_upload(f"copie-{alt_id}.png", printed(f"Réponse témoin {alt_id}"), store.blobs)
    with store.transaction(write=True) as conn:
        student = one(conn, "SELECT id FROM student WHERE student_id=?", (alt_id,))
        page = apply_import(conn, identifier, records, "scan")["page_ids"][0]
        copy = create_copy(conn, identifier, CopyInput(student_id=student["id"], complete=complete, page_ids=[page]))
        return patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], masks=[
            {"page_id": page, "approved": True, "boxes": [[0, 0, .2, .2]]}]))["copy"]["id"]


def test_preparation_relier_les_points_a_regler_aux_pieces_et_a_la_page_de_masquage(tmp_path):
    store = Store(tmp_path)
    store.init()
    identifier, copie, page = _evaluation(store, documents=False, mask=False)
    with _client(store) as client:
        lecture = client.get(_route(identifier)).json()["readiness"]
    assert lecture["copies"] == 0 and lecture["total_copies"] == 1
    base = f"/evaluations/{identifier}"
    assert lecture["issue_links"]["Déposez le sujet et enregistrez son texte relu."] == base + "/documents?cible=sujet"
    assert lecture["issue_links"]["Déposez le corrigé et enregistrez son texte relu."] == base + "/documents?cible=corrige"
    assert lecture["issue_links"]["Ajoutez les consignes de vérification."] == base + "/circuit?cible=consignes"
    [bloquee] = lecture["excluded"]
    assert bloquee["repair_link"] == f"/copies/{copie}/lecture?cible=masquage&page={page}&pseudonyme=1"


def test_dashboard_ne_compte_plus_les_etapes_historiques_du_poste_ouvert(tmp_path):
    from test_receipts import browser

    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store)
    with store.transaction() as conn:
        workspace = one(conn, "SELECT workspace_id FROM school_group")["workspace_id"]
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        assert _confirm(client, identifier, _preview(client, identifier)["revision"]).status_code == 200
    with browser(store) as client:
        [etat] = client.get(f"/api/v1/workspaces/{workspace}/workflow").json()["assessments"]
    assert etat["circuit_copies"] == 1
    assert all(etat[cle] == 0 for cle in ("reading_pending", "correction_pending", "return_pending", "exports_ready"))


def test_ouvre_deux_copies_apres_ack_et_ajoute_la_troisieme_apres_reprise(tmp_path):
    from atelier.circuit_preparation import circuit_base
    from atelier.circuit_runtime import charger_module
    from atelier.circuit_verification import locked_copy
    from test_core import new_client

    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store, extra_students="\n002;FICTIFB;Charlie;TD\n003;FICTIFC;Dominique;TD")
    _extra_copy(store, identifier, "002")
    retard = _extra_copy(store, identifier, "003", complete=False)
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        preview = _preview(client, identifier)
        assert preview["readiness"]["ready"] and preview["readiness"]["copies"] == 2
        assert preview["readiness"]["total_copies"] == 3
        [excluded] = preview["readiness"]["excluded"]
        assert excluded["code"] == "C003" and excluded["submission_id"] == retard
        assert "complétude" in excluded["reason"]
        assert excluded["repair_link"] == f"/copies/{retard}/lecture?cible=assemblage"
        revision = preview["revision"]
        for acks in (None, ["C002"], ["C003", "C003"]):
            assert _confirm(client, identifier, revision, excluded=acks).status_code in {409, 422}
        assert _confirm(client, identifier, revision, excluded=["C003"]).status_code == 200

    home = circuit_base(store, identifier)
    dossier = home / "00_references" / "dossier_circuit.json"
    avant = json.loads(dossier.read_text())
    assert set(avant["copies"]) == {"C001", "C002"}
    assert avant["copies_exclues"]["C003"]["reason"] == excluded["reason"]
    circuit = charger_module("modele").Circuit(home)
    circuit.enregistrer_saisie("C001", {"Q1": 4}, {})
    circuit.verrouiller("C001")
    portee = locked_copy(store, identifier, "C001")["scope"]

    with _client(Store(tmp_path)) as client:
        [bloquee] = client.get(_route(identifier)).json()["copies_to_add"]
        assert bloquee["reason"] and bloquee["revision"] is None
        path = _route(identifier) + "/copies"
        assert client.post(path, json={"submission_id": retard, "revision": "b" * 64}).status_code == 409
        with store.transaction(write=True) as conn:
            copy = get_copy(conn, retard)
            patch_copy(conn, retard, CopyPatch(version=copy["version"], complete=True))
        [candidate] = client.get(_route(identifier)).json()["copies_to_add"]
        assert candidate["reason"] is None and candidate["revision"]
        payload = {"submission_id": retard, "revision": candidate["revision"]}
        with store.transaction(write=True) as conn:
            copy = get_copy(conn, retard)
            [page] = page_records(conn, retard)
            patch_copy(conn, retard, CopyPatch(version=copy["version"], masks=[
                {"page_id": page["id"], "approved": True, "boxes": [[0, 0, .3, .3]]}]))
        assert client.post(path, json=payload).status_code == 409
        assert not (home / "01_pages" / "C003").exists()
        [candidate] = client.get(_route(identifier)).json()["copies_to_add"]
        payload["revision"] = candidate["revision"]
        assert client.post(path, json=payload).status_code == 200
        assert client.post(path, json=payload).status_code == 409
        assert client.get(_route(identifier)).json()["copies_to_add"] == []

    apres = json.loads(dossier.read_text())
    assert set(apres["copies"]) == {"C001", "C002", "C003"}
    assert apres["copies_exclues"] == avant["copies_exclues"]
    assert locked_copy(store, identifier, "C001")["scope"] == portee
    with store.transaction() as conn:
        attestation = one(conn, "SELECT dossier_sha256 FROM circuit_preparation WHERE assessment_id=?", (identifier,))
    assert attestation["dossier_sha256"] == hashlib.sha256(dossier.read_bytes()).hexdigest()
    with new_client(tmp_path) as client:
        assert client.get(f"/circuit/{identifier}/copie/C003").status_code == 200
        scan = client.get(f"/circuit/{identifier}/page/C003/p01_vue.jpg")
        assert scan.status_code == 200 and scan.headers["content-type"] == "image/jpeg"


def test_un_amenagement_laisse_en_attente_ne_bloque_pas_les_autres_copies(tmp_path):
    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store, extra_students="\n002;FICTIFB;Charlie;TD")
    copie = _extra_copy(store, identifier, "002")
    with store.transaction(write=True) as conn:
        student_id = get_copy(conn, copie)["student_id"]
        conn.execute("UPDATE roster SET accommodations=? WHERE assessment_id=? AND student_id=?",
                     (json.dumps([{"kind": "témoin"}]), identifier, student_id))
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        preview = _preview(client, identifier)
        assert preview["readiness"]["ready"] and preview["readiness"]["copies"] == 1
        [exclusion] = preview["readiness"]["excluded"]
        assert exclusion["code"] == "C002" and "aménagements" in exclusion["reason"]
        response = _confirm(client, identifier, preview["revision"], excluded=["C002"])
        assert response.status_code == 200
        [candidate] = response.json()["copies_to_add"]
        assert candidate["reason"] == exclusion["reason"] and candidate["revision"] is None
        payload = {"submission_id": copie, "revision": "b" * 64}
        assert client.post(_route(identifier) + "/copies", json=payload).status_code == 409


def test_un_ajout_interrompu_ne_publie_ni_pages_ni_liaison_et_peut_etre_rejoue(tmp_path, monkeypatch):
    from atelier import circuit_preparation

    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store, extra_students="\n002;FICTIFB;Charlie;TD")
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        assert _confirm(client, identifier, _preview(client, identifier)["revision"]).status_code == 200
        copie = _extra_copy(store, identifier, "002")
        [candidate] = client.get(_route(identifier)).json()["copies_to_add"]
        home = circuit_preparation.circuit_base(store, identifier)
        dossier = home / "00_references" / "dossier_circuit.json"
        liaison = home / "00_references" / "atelier_liaison.json"
        avant = (dossier.read_bytes(), liaison.read_bytes())
        replace = circuit_preparation.os.replace

        def panne_avant_publication(src, dst):
            if dst == dossier:
                raise OSError("panne témoin")
            return replace(src, dst)

        path = _route(identifier) + "/copies"
        payload = {"submission_id": copie, "revision": candidate["revision"]}
        with monkeypatch.context() as local:
            local.setattr(circuit_preparation.os, "replace", panne_avant_publication)
            assert client.post(path, json=payload).status_code == 409
        assert (dossier.read_bytes(), liaison.read_bytes()) == avant
        assert not (home / "01_pages" / "C002").exists()
        assert client.get(_route(identifier)).json()["copies_to_add"] == [candidate]
        assert client.post(path, json=payload).status_code == 200


def _interrompre_ajout(store, identifier, payload, phase):
    script = """
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import sys
from fastapi import FastAPI
from fastapi.testclient import TestClient
from atelier import circuit_preparation as preparation
from atelier.store import Store

store = Store(Path(sys.argv[1]))
identifier = int(sys.argv[2])
references = store.root / 'circuits' / str(identifier) / '00_references'
phase = sys.argv[4]
if phase == 'apres':
    original = Store.transaction

    @contextmanager
    def interruption(self, write=False, **kwargs):
        with original(self, write=write, **kwargs) as conn:
            yield conn
        if write:
            with original(self) as conn:
                if conn.execute('SELECT 1 FROM circuit_copy_source WHERE code=?', ('C002',)).fetchone():
                    os.kill(os.getpid(), signal.SIGKILL)

    Store.transaction = interruption
else:
    original = preparation._sync_directory

    def interruption(path):
        original(path)
        if path == references and ('C002' in json.loads((references / 'dossier_circuit.json').read_bytes())['copies']) == (phase == 'avant'):
            os.kill(os.getpid(), signal.SIGKILL)

    preparation._sync_directory = interruption
app = FastAPI()
app.state.store = store
app.include_router(preparation.router, prefix='/api/v1')
with TestClient(app) as client:
    path = f'/api/v1/assessments/{identifier}/circuit'
    response = client.get(path) if phase == 'reprise' else client.post(path + '/copies', json=json.loads(sys.argv[3]))
    raise AssertionError(response.text)
"""
    backend = Path(__file__).resolve().parents[1] / "backend"
    child = subprocess.run([sys.executable, "-B", "-c", script, str(store.root), str(identifier), json.dumps(payload), phase],
                           env={**os.environ, "PYTHONPATH": str(backend)}, capture_output=True, timeout=20)
    assert child.returncode == -signal.SIGKILL, child.stderr.decode()


@pytest.mark.parametrize("committed", [False, True])
def test_un_sigkill_pendant_la_publication_reprend_depuis_sqlite(tmp_path, committed):
    from atelier.circuit_preparation import INTENTION_AJOUT, circuit_base
    from test_core import new_client

    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store, extra_students="\n002;FICTIFB;Charlie;TD")
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        assert _confirm(client, identifier, _preview(client, identifier)["revision"]).status_code == 200
        copie = _extra_copy(store, identifier, "002")
        [candidate] = client.get(_route(identifier)).json()["copies_to_add"]
    home = circuit_base(store, identifier)
    payload = {"submission_id": copie, "revision": candidate["revision"]}
    _interrompre_ajout(store, identifier, payload, "apres" if committed else "avant")
    marqueur = home / "00_references" / INTENTION_AJOUT
    assert marqueur.is_dir()
    if not committed:
        _interrompre_ajout(store, identifier, payload, "reprise")
        assert marqueur.is_dir()
    path = _route(identifier) + "/copies"
    with new_client(tmp_path) as client:
        # Première consultation après la coupure, sans action de réparation manuelle.
        assert client.get(f"/circuit/{identifier}/copie/C001").status_code == 200
        assert client.get(_route(identifier)).json()["readiness"]["copies"] == (2 if committed else 1)
        assert (home / "01_pages" / "C002").is_dir() is committed
        assert client.post(path, json=payload).status_code == (409 if committed else 200)
        assert client.get(f"/circuit/{identifier}/copie/C002").status_code == 200
        assert client.get(_route(identifier)).json()["copies_to_add"] == []
    assert not marqueur.exists()


def test_activation_projects_a_rotated_masked_page_and_a_private_isolated_dossier(tmp_path):
    store = Store(tmp_path)
    store.init()
    first, _, page = _evaluation(store)
    second, _, _ = _evaluation(store, "Autre évaluation fictive")
    with store.transaction(write=True) as conn:
        conn.execute("UPDATE source_page SET rotation=90 WHERE id=?", (page,))
    with _client(store) as client:
        assert client.get(_route(first)).json()["active"] is False
        assert _instructions(client, first).status_code == 200
        assert _instructions(client, second).status_code == 200
        first_preview, second_preview = _preview(client, first), _preview(client, second)
        assert first_preview["readiness"] == {"ready": True, "issues": [], "copies": 1, "total_copies": 1,
                                               "issue_links": {}}
        assert _confirm(client, second, first_preview["revision"]).status_code == 409
        for identifier, preview in ((first, first_preview), (second, second_preview)):
            activated = _confirm(client, identifier, preview["revision"])
            assert activated.status_code == 200, activated.text
            assert activated.json()["url"] == f"/circuit/{identifier}/"
            assert _confirm(client, identifier, preview["revision"]).json() == activated.json()
    from atelier.circuit_preparation import circuit_base

    base = circuit_base(store, first)
    assert base == tmp_path / "circuits" / str(first)
    dossier = json.loads((base / "00_references" / "dossier_circuit.json").read_text())
    other = json.loads((circuit_base(store, second) / "00_references" / "dossier_circuit.json").read_text())
    assert dossier["version"] == 1 and dossier["evaluation_id"] != other["evaluation_id"]
    assert dossier["subject"] != other["subject"]
    assert dossier["correction"] == "Justifier le raisonnement."
    assert dossier["source_revision"] == first_preview["revision"]
    assert dossier["instructions"] == ["Relever les éléments visibles."]
    assert "PERSONNEFICTIVE" not in json.dumps(dossier)
    assert not (base / "prive" / "correspondance.json").exists()
    code, = dossier["copies"]
    assert set(other["copies"]) == {code} and code != "001"
    name = "p01_vue.jpg"
    image = (base / "01_pages" / code / name).read_bytes()
    assert dossier["copies"][code]["pages"] == {name: hashlib.sha256(image).hexdigest()}
    picture = Image.open(io.BytesIO(image))
    assert picture.height > picture.width
    assert max(picture.getpixel((picture.width - 15, 15))) < 20


def test_confirm_requires_current_reference_instruction_and_mask_revision(tmp_path):
    store = Store(tmp_path)
    store.init()
    identifier, copy_id, page = _evaluation(store)
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        old_revision = _preview(client, identifier)["revision"]
        with store.transaction(write=True) as conn:
            copy = get_copy(conn, copy_id)
            patch_copy(conn, copy_id, CopyPatch(version=copy["version"], masks=[
                {"page_id": page, "approved": True, "boxes": [[0, 0, .3, .3]]}]))
        assert _confirm(client, identifier, old_revision).status_code == 409
        updated_revision = _preview(client, identifier)["revision"]
        assert updated_revision != old_revision
        assert _instructions(client, identifier, {"version": 1, "instructions": ["Nouvelle règle."]}).status_code == 200
        assert _confirm(client, identifier, updated_revision).status_code == 409
        assert not (tmp_path / "circuits" / str(identifier)).exists()


@pytest.mark.parametrize("value", [
    {"version": 1, "instructions": ["Valide"], "nom": "Fictif"},
    {"version": 2, "instructions": ["Valide"]},
    {"version": True, "instructions": ["Valide"]},
    {"version": 1, "instructions": [" "]},
    b'{"version":1,"version":1,"instructions":["Valide"]}',
    b"x" * 70_000,
])
def test_instructions_refuse_noncanonical_and_oversized_files(tmp_path, value):
    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store)
    with _client(store) as client:
        response = _instructions(client, identifier, value)
        assert response.status_code in {413, 422}, response.text
        assert client.get(_route(identifier)).json()["instructions"] is None


def test_preparation_lists_missing_documents_masks_and_unsupported_pedagogy(tmp_path):
    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store, criterion={"pap_spelling": True}, mask=False, documents=False)
    with _client(store) as client:
        preview = _preview(client, identifier)
        assert preview["readiness"]["ready"] is False
        issues = " ".join(preview["readiness"]["issues"]).lower()
        for key in ("sujet", "corrigé", "consignes", "barème"):
            assert key in issues
        assert "masquage" in preview["readiness"]["excluded"][0]["reason"].lower()
        assert _confirm(client, identifier, preview["revision"]).status_code == 409
    assert not (tmp_path / "circuits" / str(identifier)).exists()


def test_prepares_the_closed_credit_list_from_a_reviewed_structured_rubric(tmp_path):
    from atelier.circuit_preparation import circuit_base
    from atelier.circuit_runtime import charger_module
    from atelier.circuit_verification import locked_copy
    from test_receipts import browser
    from test_structured_rubric_routes import activation, inspect_activation, save, source, upload

    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store)
    path = f"/api/v1/assessments/{identifier}"
    with store.transaction() as conn:
        documents = [dict(row) for row in conn.execute(
            "SELECT id,kind FROM source_file WHERE assessment_id=? AND kind IN ('subject','reference')",
            (identifier,))]
    with browser(store) as client:
        raw_rubric = source(source_name="reference.txt")
        raw_rubric["questions"][0]["criteres"][0]["consignes"] = ["Vérifier le raisonnement avant le résultat."]
        rubric, _ = upload(client, path, raw_rubric)
        roles = [{"file_id": row["id"], "role": row["kind"], "pages": [], "section": ""} for row in documents]
        payload = activation(client, path, rubric, roles=roles)
        inspect_activation(client, path, payload)
        save(client, path, payload)
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        preview = _preview(client, identifier)
        assert preview["readiness"]["ready"], preview["readiness"]
        assert _confirm(client, identifier, preview["revision"]).status_code == 200
    references = circuit_base(store, identifier) / "00_references"
    projected = json.loads((references / "bareme_valide.json").read_text())
    assert projected["unite_en_points"] == .5
    assert [q["criteres"][0]["valeurs_unites"] for q in projected["questions"]] == [[0, 2], [0, 2]]
    assert projected["questions"][0]["criteres"][0]["consignes"] == "Vérifier le raisonnement avant le résultat."
    manifest = json.loads((references / "dossier_circuit.json").read_text())
    copie, = manifest["copies"]
    circuit = charger_module("modele").Circuit(references.parent)
    circuit.enregistrer_saisie(copie, {"1.1": 0, "1.2": 0}, {})
    circuit.verrouiller(copie)
    payload = locked_copy(store, identifier, copie)["payload"]
    assert payload["instructions"] == ["Relever les éléments visibles.", "Conserver les réponses visibles."]
    assert payload["questions"][0]["criteres"][0]["consignes"] == "Vérifier le raisonnement avant le résultat."


def test_refuses_a_dissociated_copy_even_if_its_sqlite_id_is_reused(tmp_path):
    from atelier.circuit_preparation import circuit_base
    from fastapi import HTTPException

    store = Store(tmp_path)
    store.init()
    identifier, copy_id, _ = _evaluation(store)
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        preview = _preview(client, identifier)
        assert _confirm(client, identifier, preview["revision"]).status_code == 200
    with store.transaction(write=True) as conn:
        row = one(conn, "SELECT * FROM submission WHERE id=?", (copy_id,))
        conn.execute("DELETE FROM copy_revision WHERE copy_id=?", (copy_id,))
        conn.execute("DELETE FROM assignment WHERE copy_id=?", (copy_id,))
        conn.execute("DELETE FROM submission WHERE id=?", (copy_id,))
        conn.execute("INSERT INTO submission(id,assessment_id,student_id,data) VALUES (?,?,?,?)",
                     (copy_id, identifier, row["student_id"], row["data"]))
    with pytest.raises(HTTPException) as error:
        circuit_base(store, identifier)
    assert error.value.status_code == 409


def test_instructions_cannot_include_a_roster_identity(tmp_path):
    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store)
    with _client(store) as client:
        response = _instructions(client, identifier, {"version": 1, "instructions": ["Revoir PERSONNEFICTIVE."]})
        assert response.status_code == 422
        assert "PERSONNEFICTIVE" not in response.text
        assert client.get(_route(identifier)).json()["instructions"] is None


def test_failed_page_render_does_not_publish_and_can_retry_same_approval(tmp_path):
    store = Store(tmp_path)
    store.init()
    identifier, _, page = _evaluation(store)
    with store.transaction() as conn:
        digest = one(conn, "SELECT digest FROM source_page WHERE id=?", (page,))["digest"]
    blob = store.blobs / digest
    original = blob.read_bytes()
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        preview = _preview(client, identifier)
        blob.write_bytes("fichier altéré".encode())
        assert _confirm(client, identifier, preview["revision"]).status_code == 409
        assert not list((tmp_path / "circuits").iterdir())
        blob.write_bytes(original)
        assert _confirm(client, identifier, preview["revision"]).status_code == 200
        assert _instructions(client, identifier, {"version": 1, "instructions": ["Autre règle."]}).status_code == 409


def test_source_changes_while_rendering_are_refused_before_publication(tmp_path, monkeypatch):
    from atelier import circuit_preparation

    store = Store(tmp_path)
    store.init()
    identifier, _, page = _evaluation(store)
    read_page = circuit_preparation._read_page

    def render_after_concurrent_rotation(store, snapshot):
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE source_page SET rotation=90 WHERE id=?", (page,))
        return read_page(store, snapshot)

    monkeypatch.setattr(circuit_preparation, "_read_page", render_after_concurrent_rotation)
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        preview = _preview(client, identifier)
        assert _confirm(client, identifier, preview["revision"]).status_code == 409
        assert _preview(client, identifier)["revision"] != preview["revision"]
    assert not list((tmp_path / "circuits").iterdir())


def test_legacy_job_must_finish_before_opening_its_circuit(tmp_path):
    from atelier.jobs import enqueue, transition

    store = Store(tmp_path)
    store.init()
    identifier, copy_id, _ = _evaluation(store)
    with store.transaction(write=True) as conn:
        job = enqueue(conn, "read_local", copy_id, {})
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        preview = _preview(client, identifier)
        assert not preview["readiness"]["ready"]
        assert any("traitement" in issue.lower() for issue in preview["readiness"]["issues"])
        assert _confirm(client, identifier, preview["revision"]).status_code == 409
        with store.transaction(write=True) as conn:
            transition(conn, job["id"], "cancelled")
        preview = _preview(client, identifier)
        assert preview["readiness"]["ready"]
        assert _confirm(client, identifier, preview["revision"]).status_code == 200


def test_open_circuit_refuses_legacy_correction_and_assistance_routes(tmp_path):
    from test_receipts import browser

    store = Store(tmp_path)
    store.init()
    identifier, copy_id, page = _evaluation(store)
    other, other_copy, other_page = _evaluation(store, "Evaluation sans Circuit")
    with browser(store) as client:
        assert _instructions(client, identifier).status_code == 200
        preview = _preview(client, identifier)
        assert _confirm(client, identifier, preview["revision"]).status_code == 200
        base = f"/api/v1/copies/{copy_id}"
        version = client.get(base).json()["copy"]["version"]
        routes = [
            (base + "/decisions", {"version": version, "criterion_id": "C1", "points": "1", "motive": "Témoin"}),
            (base + "/finalize", {"version": version}),
            (base + "/read-local", {"version": version, "page_id": page}),
            (base + "/jobs", {"version": version, "kind": "read", "provider": "openai",
                              "model": "témoin", "estimate": "1"}),
            (f"/api/v1/assessments/{identifier}/finalize", {"versions": {str(copy_id): version}}),
            (f"/api/v1/assessments/{identifier}/jobs/preview", {"entries": [{"copy_id": copy_id, "version": version}],
              "kind": "read", "provider": "openai", "model": "témoin", "estimate": "1"}),
        ]
        for route, body in routes:
            response = client.post(route, json=body)
            assert response.status_code == 409, (route, response.text)
            assert "circuit enseignant" in response.json()["detail"].lower(), (route, response.text)
        assert not client.get(base).json()["copy"]["decisions"]
        other_path = f"/api/v1/copies/{other_copy}"
        other_copy_state = client.get(other_path).json()["copy"]
        payload = {"version": other_copy_state["version"], "page_id": other_page}
        assert client.post(other_path + "/read-local", json=payload).status_code == 202


@pytest.mark.parametrize("filename,key", [("dossier_circuit.json", "subject"), ("bareme_valide.json", "titre")])
def test_active_circuit_refuses_a_modified_projected_reference(tmp_path, filename, key):
    from atelier.circuit_preparation import circuit_base
    from fastapi import HTTPException

    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store)
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        preview = _preview(client, identifier)
        assert _confirm(client, identifier, preview["revision"]).status_code == 200
    file = circuit_base(store, identifier) / "00_references" / filename
    saved = json.loads(file.read_text())
    saved[key] = "Version modifiée sur disque."
    file.write_text(json.dumps(saved))
    with pytest.raises(HTTPException) as error:
        circuit_base(store, identifier)
    assert error.value.status_code == 409
