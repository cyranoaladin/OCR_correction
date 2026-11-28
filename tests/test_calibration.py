from atelier.copies import CopyInput, create_copy, get_assessment, get_copy

from test_assisted_workflow import assigned_copy
from test_receipts import browser, signed_copy
from atelier.store import all_rows


def test_calibration_preview_does_not_mutate_and_application_versions_all_copies(tmp_path):
    store, copy_id, page = assigned_copy(tmp_path)
    final = signed_copy(store, copy_id, page)
    aid = final["assessment"]["id"]
    selected = [copy_id]
    with store.transaction(write=True) as conn:
        for row in all_rows(conn, "SELECT id FROM source_page WHERE id<>? ORDER BY id", (page,)):
            selected.append(create_copy(conn, aid, CopyInput(page_ids=[row["id"]], complete=True))["id"])
    body = {"version": final["assessment"]["version"], "criterion_id": "C1", "copy_ids": selected,
            "rule": "Accepter la résolution par racine dans le domaine réel.", "reason": "Décision de calibration fictive."}
    endpoint = f"/api/v1/assessments/{aid}/calibration"
    with browser(store) as client:
        response = client.post(endpoint + "/preview", json=body)
        assert response.status_code == 200, response.text
        assert response.json()["criteria"] == ["C1"]
        assert len(response.json()["copies"]) == 3
        assert client.get(f"/api/v1/copies/{copy_id}/export").status_code == 200
        response = client.post(endpoint, json=body)
        assert response.status_code == 200, response.text
        assert response.json()["version"] == body["version"] + 1
        assert client.post(endpoint, json=body).status_code == 409
        assert client.get(f"/api/v1/copies/{copy_id}/export").status_code == 409
        assert client.get(f"/api/v1/copies/{copy_id}/export?snapshot={final['id']}").status_code == 200
    with store.transaction() as conn:
        assert body["rule"] in get_assessment(conn, aid)["rubric"][0]["rules"]
        assert get_copy(conn, copy_id)["decisions"]["C1"]["points"] == "2"
