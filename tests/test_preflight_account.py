from test_assisted_workflow import assigned_copy
from test_receipts import browser


def test_preflight_shows_account_and_rejects_another_account(tmp_path, monkeypatch):
    from atelier import providers

    monkeypatch.setattr(providers, "_secret_service_available", lambda: False)
    store, identifier, page = assigned_copy(tmp_path)
    path = f"/api/v1/copies/{identifier}"
    with browser(store) as client:
        saved = client.patch(path, json={"version": 1, "masks": [{"page_id": page, "approved": True, "boxes": []}]})
        assert saved.status_code == 200
        copy = saved.json()["copy"]
        body = {"provider": "openai", "model": "modele-fictif", "estimate": "0", "kind": "read",
                "version": copy["version"]}
        endpoints = [
            (path + "/jobs", body),
            (f"/api/v1/assessments/{copy['assessment_id']}/jobs",
             {**body, "entries": [{"copy_id": identifier, "version": copy["version"]}]}),
        ]
        result = client.put("/api/v1/providers", json={"api_key": "cle-fictive-un", "project": "proj_fictif_un"})
        assert result.status_code == 200
        initial = client.get("/api/v1/providers").json()
        job_count = len(client.get("/api/v1/jobs").json())
        choices = []
        for endpoint, payload in endpoints:
            prepared = client.post(endpoint + "/preview", json=payload)
            assert prepared.status_code == 200, prepared.text
            preview = prepared.json()
            assert "proj_fictif_un" in preview["account"]["label"]
            assert "cle-fictive-un" not in prepared.text and len(preview["account"]["stamp"]) == 64
            assert any("masqué" in category for category in preview["data_categories"])
            choices.append(preview["account"]["stamp"])
        assert client.put("/api/v1/providers", json={"api_key": "cle-fictive-deux", "project": "proj_fictif_deux"}).status_code == 200
        for (endpoint, payload), stamp in zip(endpoints, choices, strict=True):
            refused = client.post(endpoint, json={**payload, "account_stamp": stamp})
            assert refused.status_code == 409
            assert "compte" in refused.json()["detail"].lower()
        assert len(client.get("/api/v1/jobs").json()) == job_count
        latest = client.get("/api/v1/providers").json()
        assert initial["budget"] == latest["budget"]
