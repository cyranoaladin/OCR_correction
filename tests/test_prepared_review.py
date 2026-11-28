from atelier.jobs import claim
from atelier.worker import process
from test_core import new_client
from test_mutation_receipts import assessment
from test_pap import upload as upload_fictitious_pap
from test_prepared_import import ready_lot


def setup(tmp_path, monkeypatch):
    intake = tmp_path / "remise"
    ready_lot(intake)
    monkeypatch.setenv("ATELIER_INTAKE", str(intake))
    monkeypatch.setenv("ATELIER_INTAKE_WORKSPACE", "1")
    return tmp_path / "atelier"


ROOT = "/api/v1/imports/prepared"
LOT = ROOT + "/LOT-FICTIF"
OVERVIEW = "/api/v1/imports/reception?workspace=1"


def visit(client):
    client.get("/api/v1/health")


def seed(client):
    response = client.post("/api/v1/students/import", json={
        "year": "2026-2027", "csv": "student_id;nom;prenom;classe\n001;Fictif;Camille;Fictif",
    })
    assert response.status_code == 200, response.text
    return assessment(client)


def validate(client, selection):
    preview = client.post(LOT + "/preview", json=selection)
    assert preview.status_code == 200, preview.text
    return {**selection, "token": preview.json()["token"]}


def test_published_source_is_reviewable_before_import_and_bound_to_manifest(tmp_path, monkeypatch):
    data = setup(tmp_path, monkeypatch)
    file = tmp_path / "remise/lots/LOT-FICTIF/originaux/F1.pdf"
    original = file.read_bytes()
    with new_client(data) as client:
        path = LOT + "/sources/F1/pdf?workspace=1"
        assert client.get(path).status_code == 403
        visit(client)
        assert client.get(LOT + "?workspace=1").json()["sources"] == [
            {"id": "F1", "pages": 3}, {"id": "F2", "pages": 3},
        ]
        totals = client.get(OVERVIEW).json()["summary"]
        assert (totals["source_pages"], totals["pages"], totals["copies"]) == (6, 3, 1)
        whole = client.get(path)
        assert whole.status_code == 200 and whole.content == original
        assert "F1.pdf" not in whole.headers["Content-Disposition"]
        ranged = client.get(path, headers={"Range": "bytes=0-11"})
        assert ranged.status_code == 206 and ranged.content == original[:12]
        assert client.get(path.replace("workspace=1", "workspace=2")).status_code == 403
        file.write_bytes(original[:-1] + b"X")
        assert client.get(path).status_code == 409
        assert client.get("/api/v1/jobs").json() == []


def test_wrong_student_variant_is_detected_before_creating_import_job(tmp_path, monkeypatch):
    data = setup(tmp_path, monkeypatch)
    with new_client(data) as client:
        visit(client)
        aid = seed(client)
        with client.app.state.store.transaction(write=True) as conn:
            conn.execute("UPDATE roster SET expected_variant='B' WHERE assessment_id=? AND student_id=1", (aid,))
        selection = {"workspace": 1, "assessment": aid, "copies": [{"copy_id": "C1", "student": 1}]}
        response = client.post(LOT + "/preview", json=selection)
        assert response.status_code == 409
        assert "variante B" in response.json()["detail"]
        assert client.get("/api/v1/jobs").json() == []


def test_confirmed_subset_survives_reopening_and_import_is_idempotent(tmp_path, monkeypatch):
    data = setup(tmp_path, monkeypatch)
    with new_client(data) as client:
        visit(client)
        aid = seed(client)
        pending_pap = upload_fictitious_pap(client, candidate="1")
        assert pending_pap.status_code == 201
        shelf = client.get(OVERVIEW)
        assert shelf.status_code == 200, shelf.text
        assert shelf.json()["summary"]["copies"] == 1
        assert shelf.json()["summary"]["inscriptions"] == 1
        provenance = client.get(LOT + "?workspace=1").json()["copies"][0]["provenance"]
        assert [(item["source_id"], item["page_source"]) for item in provenance] == [("F1", 3), ("F2", 2), ("F1", 1)]
        unassigned = validate(client, {"workspace": 1, "assessment": aid, "copies": [{"copy_id": "C1"}]})
        assert client.post(LOT + "/review", json=unassigned).status_code == 422
        selection = validate(client, {"workspace": 1, "assessment": aid, "copies": [{"copy_id": "C1", "student": 1}]})
        saved = client.post(LOT + "/review", json=selection)
        assert saved.status_code == 201, saved.text
        record = saved.json()
        assert client.post(LOT + "/review", json=selection).json()["id"] == record["id"]
        assert client.get(OVERVIEW).json()["summary"]["awaiting_import"] == 1
        assert client.get("/api/v1/jobs").json() == []
    with new_client(data) as client:
        visit(client)
        detail = LOT + "/review?workspace=1"
        assert client.get(detail).json()["id"] == record["id"]
        assert client.get(detail.replace("workspace=1", "workspace=2")).status_code == 403
        target = LOT + f"/review/{record['id']}/import?workspace=1"
        queued = client.post(target)
        assert queued.status_code == 202, queued.text
        assert client.post(target).json()["id"] == queued.json()["id"]
        with client.app.state.store.transaction(write=True) as conn:
            operation = claim(conn)
        process(client.app.state.store, operation)
        receipt = client.get(detail).json()
        assert receipt["job"]["state"] == "succeeded", receipt
        assert len(receipt["job"]["result"]["copy_ids"]) == 1
        imported, = client.get(LOT + "?workspace=1").json()["copies"]
        assert imported["assigned"] and imported["pap"]["status"] == "to_review"
        overview = client.get(OVERVIEW).json()["summary"]
        assert overview["awaiting_import"] == 0 and overview["imported"] == overview["assigned"] == 1
        assert overview["reading_pending"] == 1 and overview["validated"] == 0


def add_exception(metadata, files=None):
    from copy import deepcopy
    from hashlib import sha256
    from atelier.store import dump, load

    index_path = metadata / "remise-v1.json"
    index = load(index_path.read_text())
    reference = index["lots"][0]
    manifest_path = metadata / reference["manifeste_relatif"]
    manifest = load(manifest_path.read_text())
    base = files or manifest_path.parent.parent
    added_source = deepcopy(manifest["sources"][0])
    path = base / added_source["chemin_relatif"]
    extra = path.with_name("F3.pdf")
    extra.write_bytes(path.read_bytes())
    added_source.update(source_id="F3", nom_original_prive="F3.pdf",
                        chemin_relatif=extra.relative_to(base).as_posix())
    manifest["sources"].append(added_source)
    exception = deepcopy(manifest["copies"][0])
    path = base / exception["chemin_relatif"]
    file = path.with_name("C2.pdf")
    file.write_bytes(path.read_bytes())
    exception.update(copy_id="C2", chemin_relatif=file.relative_to(base).as_posix(), etat="a_revoir")
    exception["affectation"]["etat"] = "a_revoir"
    exception["decisions"] = ["Origine incertaine dans le témoin fictif."]
    exception["pages_ordonnees"][0]["source_id"] = "F3"
    manifest["copies"].append(exception)
    data = dump(manifest).encode()
    manifest_path.write_bytes(data)
    reference.update(sha256=sha256(data).hexdigest(), taille_octets=len(data))
    index_path.write_text(dump(index))


def test_subset_and_confirmation_refresh_after_concurrent_roster_update(tmp_path, monkeypatch):
    data = setup(tmp_path, monkeypatch)
    add_exception(tmp_path / "remise")
    with new_client(data) as client:
        visit(client)
        aid = seed(client)
        selection = {"workspace": 1, "assessment": aid, "copies": [{"copy_id": "C1", "student": 1}]}
        rejected = {**selection, "copies": [{"copy_id": "C2", "student": 1}]}
        assert client.post(LOT + "/preview", json=rejected).status_code == 409
        witness = client.post(LOT + "/preview", json=selection).json()
        assert (witness["copies"], witness["pages"], witness["sources"]) == (1, 3, 2)
        assert client.get(OVERVIEW).json()["summary"]["exceptions"] == 1
        first = client.post(LOT + "/review", json={**selection, "token": witness["token"]}).json()
        with client.app.state.store.transaction(write=True) as conn:
            conn.execute("UPDATE roster SET condition_version=condition_version+1 WHERE assessment_id=?", (aid,))
        status = client.get(LOT + "/review?workspace=1").json()
        assert status["state"] == "stale" and status["summary"] is None
        old = LOT + f"/review/{first['id']}"
        assert client.post(old + "/import?workspace=1").status_code == 409
        assert client.delete(old + "?workspace=1").status_code == 204
        assert client.post(old + "/import?workspace=1").status_code == 404
        reopened = client.post(LOT + "/review", json=validate(client, selection)).json()
        target = LOT + f"/review/{reopened['id']}/import?workspace=1"
        job = client.post(target).json()
        summary = client.get(OVERVIEW).json()["summary"]
        assert summary["awaiting_import"] == 0 and summary["processing"] == 1
        assert summary["copies"] == 2 and summary["prepared"] == 1 and summary["exceptions"] == 1
        with client.app.state.store.transaction(write=True) as conn:
            operation = claim(conn)
        process(client.app.state.store, operation)
        assert client.post(target).json()["id"] == job["id"]
        summary = client.get(OVERVIEW).json()["summary"]
        assert summary["imported"] == 1 and summary["exceptions"] == 1
