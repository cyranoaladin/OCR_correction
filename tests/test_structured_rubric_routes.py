import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_question_references import setup_references
from test_receipts import browser


def source(*, rule="Accepter une preuve directe.", source_name="corrige.txt"):
    return {"titre": "Exercice fictif", "version": "1.0", "source": source_name,
            "donnees": {"a": "a = 2"}, "unite_en_points": .5, "max_unites": 4,
            "exercices": {"1": 4}, "consignes": ["Conserver les réponses visibles."],
            "questions": [{"id": f"1.{index}", "max_unites": 2, "criteres": [
                {"id": f"1.{index}.1", "max_unites": 2, "attendu": text}]}
                          for index, text in enumerate((rule, "Donner la valeur."), 1)],
            "contrat_sortie": {"unites": "entier ou null"}}


def upload(client, path, data, name="rubrique.json"):
    raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    response = client.post(path + "/structured-rubrics", files={"file": (name, raw, "application/json")})
    assert response.status_code == 200, response.text
    return response.json(), raw


def activation(client, path, preview, *, roles=(), arbitrations=None):
    assessment = client.get(path).json()["assessment"]
    return {"version": assessment["version"], "rubric": preview["criteria"],
            "subject": "", "reference": "", "rounding": preview["unit"],
            "expected_maximum": preview["total_points"],
            "question_references": {item["id"]: {"exercise": item["exercise"],
                                    "statement": "Énoncé fictif relu", "reference": "Corrigé fictif relu"}
                                    for item in preview["questions"]},
            "structured_rubric": {"source_id": preview["source_id"], "document_roles": list(roles),
                                  "arbitrations": arbitrations or {}, "confirmed": True}}


def inspect_activation(client, path, payload):
    response = client.post(path + "/rubric/impact", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    payload["structured_rubric"]["activation_token"] = result["activation_token"]
    return result


def save(client, path, payload):
    response = client.put(path + "/rubric", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_exact_file_scoped_and_reimport_is_idempotent(tmp_path):
    store, assessment, _, _, _ = setup_references(tmp_path)
    reference = Path(__file__).with_name("fixtures") / "bareme-continuite-terminale.json"
    with browser(store) as client:
        path = f"/api/v1/assessments/{assessment}"
        before = client.get(path).json()["assessment"]
        preview, raw = upload(client, path, reference.read_bytes(), "Bareme_synthetique_iterations(1).json")
        assert preview["digest"] == "d70e8c7eeb09646cf048bd1925f5476a5298f00fd15ee3e97e0109050c7afe3d"
        assert preview["digest"] == hashlib.sha256(raw).hexdigest()
        assert (len(preview["questions"]), len(preview["criteria"]), preview["max_units"], preview["total_points"]) == (10, 53, 80, "20")
        assert [item["max_units"] for item in preview["exercises"]] == [16, 32, 32]
        assert [item["id"] for item in preview["questions"]][5:7] == ["2.3a", "2.3b"]
        assert not preview["source_matches"]
        assert preview["name"] == "Bareme_synthetique_iterations(1).json"
        assert client.get(f"/api/v1/documents/{preview['source_id']}/original").content == raw
        assert client.get(path).json()["assessment"] == before
        second = client.post("/api/v1/assessments", json={"title": "Autre", "group_id": before["group_id"],
                             "date": before["date"], "profile": before["profile"], "variant": "B"}).json()
        second_path = f"/api/v1/assessments/{second['id']}"
        separate, _ = upload(client, second_path, raw)
        assert separate["digest"] == preview["digest"] and separate["source_id"] != preview["source_id"]
        assert client.get(f"{second_path}/structured-rubrics/{preview['source_id']}").status_code == 404
    with browser(store) as client:
        assert upload(client, path, raw)[0]["source_id"] == preview["source_id"]


def test_group_evaluation_creation_accepts_browser_idempotency_key(tmp_path):
    store, assessment, _, _, _ = setup_references(tmp_path)
    with browser(store) as client:
        group = client.get(f"/api/v1/assessments/{assessment}").json()["group"]
        payload = {"title": "Exercice navigateur", "group_id": group["id"], "date": "2026-11-23",
                   "profile": "Terminale EDS mathématiques", "variant": "B"}
        headers = {"Idempotency-Key": "evaluation-fictive-navigateur-001"}
        first = client.post("/api/v1/assessments", json=payload, headers=headers)
        second = client.post("/api/v1/assessments", json=payload, headers=headers)
        assert first.status_code == second.status_code == 200, (first.text, second.text)
        assert first.json()["id"] == second.json()["id"]


def test_activation_binds_examined_values_documents_and_version(tmp_path):
    store, assessment, _, _, _ = setup_references(tmp_path)
    path = f"/api/v1/assessments/{assessment}"
    with browser(store) as client:
        preview, _ = upload(client, path, source())
        payload = activation(client, path, preview)
        assert client.put(path + "/rubric", json=payload).status_code == 409
        impact = inspect_activation(client, path, payload)
        payload["rubric"][0]["rules"] += " Variante relue."
        assert client.put(path + "/rubric", json=payload).status_code == 409
        inspect_activation(client, path, payload)
        saved = save(client, path, payload)
        assert saved["structured_rubric"]["digest"] == preview["digest"]
        assert saved["structured_rubric"]["format_version"] == preview["format_version"]
        assert saved["structured_rubric"]["confirmed_at"]
        assert [r["id"] for r in saved["rubric"]] == ["1.1.1", "1.2.1"]
        assert "1.1.1" in impact["criteria"]
        assert client.put(path + "/rubric", json=payload).status_code == 409
    with browser(store) as client:
        assert client.get(path).json()["assessment"] == saved
        new_source, _ = upload(client, path, source(rule="Une autre règle explicite."))
        new_payload = activation(client, path, new_source)
        diff = inspect_activation(client, path, new_payload)
        assert diff["criteria"] == ["1.1.1"]
        assert any(item["criterion_id"] == "1.1.1" and any(field["field"] == "rules" for field in item["fields"])
                   for item in diff["changes"])
        assert client.get(path).json()["assessment"] == saved
        after = save(client, path, new_payload)
        assert after["version"] == saved["version"] + 1
        assert after["structured_rubric"]["source_id"] != saved["structured_rubric"]["source_id"]


def test_local_document_conflict_retained_and_other_question_can_proceed(tmp_path):
    store, assessment, _, _, _ = setup_references(tmp_path)
    path = f"/api/v1/assessments/{assessment}"
    from atelier.documents import prepare_upload
    from atelier.worker import apply_reference_import

    with store.transaction(write=True) as conn:
        document = apply_reference_import(conn, assessment, prepare_upload(
            "corrige.txt", b"Question 1.1\nTotal : 7 points\nQuestion 1.2\nTotal : 1 point", store.blobs,
            extract_text=True), "reference")["file_ids"][0]
    roles = [{"file_id": document, "role": "reference", "pages": [], "section": ""},
             {"file_id": document, "role": "rubric", "pages": [], "section": "Question 1.1"}]
    with browser(store) as client:
        preview, _ = upload(client, path, source())
        assert [item["id"] for item in preview["source_matches"]] == [document]
        payload = activation(client, path, preview, roles=roles)
        impact = inspect_activation(client, path, payload)
        assert any(item["question"] == "1.1" and item["code"] == "document_total" and item["file_id"] == document
                   for item in impact["document_findings"])
        blocked = save(client, path, payload)
        assert blocked["structured_rubric"]["blocked_questions"] == ["1.1"]
        updated = activation(client, path, preview, roles=roles, arbitrations={
            "1.1": {"resolution": "confirmed", "reason": "Le corrigé avait une ancienne note maximale.", "file_id": document}})
        inspect_activation(client, path, updated)
        saved = save(client, path, updated)
        assert not saved["structured_rubric"]["blocked_questions"]
        assert saved["structured_rubric"]["arbitrations"]["1.1"]["file_id"] == document


def test_invalid_source_never_published(tmp_path):
    store, assessment, _, _, _ = setup_references(tmp_path)
    path = f"/api/v1/assessments/{assessment}"
    with browser(store) as client:
        for invalid in (b'{"titre": 1, "titre": 2}', b"{}", b" " * 512001):
            response = client.post(path + "/structured-rubrics", files={"file": ("invalide.json", invalid)})
            assert response.status_code in (413, 422), response.text
        assert all(item["kind"] != "rubric_json" for item in client.get(path).json()["documents"])


@pytest.mark.skipif(not shutil.which("age") or not shutil.which("age-keygen"), reason="age requis")
def test_backup_restores_original_active_rules_and_snapshot(tmp_path, monkeypatch):
    from atelier.backup import create_backup, restore_backup
    from atelier.store import Store

    monkeypatch.setenv("ATELIER_PURGE_REGISTRY", str(tmp_path / "registre"))
    store, assessment_id, copy_id, page_id, _ = setup_references(tmp_path / "source")
    path, copy_path = f"/api/v1/assessments/{assessment_id}", f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        preview, original = upload(client, path, source())
        payload = activation(client, path, preview)
        inspect_activation(client, path, payload)
        assessment = save(client, path, payload)
        state = client.get(copy_path).json()["copy"]
        regions = [{"id": f"R{index}", "question": f"1.{index}", "page_id": page_id,
                    "validated": True, "box": [.1, index*.12, .6, .1], "text": f"x = {index}"}
                   for index in range(1, 3)]
        state = client.patch(copy_path, json={"version": state["version"], "regions": regions}).json()["copy"]
        for index in range(1, 3):
            result = client.post(copy_path + "/decisions", json={"version": state["version"], "criterion_id": f"1.{index}.1",
                                 "region_id": f"R{index}", "points": "1", "motive": "Extrait vérifié."})
            assert result.status_code == 200, result.text
            state = result.json()["copy"]
        result = client.post(copy_path + "/finalize", json={"version": state["version"]})
        assert result.status_code == 200, result.text
        snapshot = result.json()
        assert snapshot["assessment"]["structured_rubric"] == assessment["structured_rubric"]
        from atelier.exports import snapshot_csv, snapshot_pdf
        csv = snapshot_csv([snapshot])
        assert b"version_references" in csv and preview["digest"].encode() in csv
        pdf = snapshot_pdf(snapshot, store.blobs)
        if shutil.which("pdftotext"):
            content = subprocess.check_output(["pdftotext", "-", "-"], input=pdf)
            assert f"Références v{assessment['version']}".encode() in content
            assert preview["digest"][:12].encode() in content
    private_key = tmp_path / "restore.agekey"
    subprocess.run(["age-keygen", "-o", str(private_key)], check=True, capture_output=True)
    recipient = subprocess.check_output(["age-keygen", "-y", str(private_key)], text=True).strip()
    archive, destination = tmp_path / "essai.age", tmp_path / "restaure"
    create_backup(store, recipient, archive)
    restore_backup(archive, private_key, destination)
    restored = Store(destination)
    restored.init()
    with browser(restored) as client:
        assert client.get(path).json()["assessment"] == assessment
        assert client.get(f"/api/v1/documents/{preview['source_id']}/original").content == original
        with restored.transaction() as conn:
            from atelier.copies import final_snapshot
            assert final_snapshot(conn, copy_id) == snapshot
            assert conn.execute("SELECT count(*) FROM job WHERE provider IS NOT NULL").fetchone()[0] == 0
