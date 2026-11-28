from hashlib import sha256

from atelier.jobs import claim
from atelier.store import dump
from atelier.worker import process
from test_core import new_client
from test_mutation_receipts import assessment
from test_workflow import multi_pdf


def ready_lot(root):
    folder = root / "lots" / "LOT-FICTIF"
    root.mkdir(mode=0o700)
    records = {}

    def asset(relative, content):
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return {"chemin_relatif": relative, "taille_octets": len(content), "sha256": sha256(content).hexdigest()}

    raw = multi_pdf()
    for source in ("F1", "F2"):
        records[source] = {**asset(f"originaux/{source}.pdf", raw), "source_id": source,
                           "nom_original_prive": f"{source}.pdf", "nombre_pages": 3, "role": "scan_original"}
    pages = [{"source_id": source, "page_source": number, "recadrage_pt": [0, 0, 20, 30],
              "placement_a4_pt": [0, 0, 40, 60], "rotation_source_pdf_horaire_deg": 0,
              "rotation_apres_affichage_horaire_deg": 0, "moitie": "G", "page_derivee": index,
              "etat_zone": "avec_contenu"} for index, (source, number) in enumerate([("F1", 3), ("F2", 2), ("F1", 1)], 1)]
    prepared = {**asset("copies_preparees/C1.pdf", raw), "copy_id": "C1", "role": "copie_preparee",
                "version_derive": 1, "nombre_pages": 3, "etat": "pret", "pages_ordonnees": pages,
                "zones_non_incluses": [], "decisions": [], "affectation": {"etat": "propose",
                "roster_id": "LISTE-FICTIVE", "student_id_propose": None, "student_id_confirme": None,
                "student_id_atelier": None, "ligne_donnees": None}}
    manifest = {"schema": "atelier.copies_preparees", "lot_id": "LOT-FICTIF", "version_manifeste": 1,
                "espace_noms": "preparateur-fictif", "etat": "pret", "annee_scolaire": "2026-2027",
                "groupe_propose": "Fictif", "evaluation_proposee": {"variante": "A"},
                "validation": {"auteur": "Recette", "date_utc": "2026-11-22T10:00:00Z", "portee": "assemblage"},
                "convention_pages": {"origine": 1}, "reference_liste": {},
                "sources": list(records.values()), "copies": [prepared], "decomptes": {}}
    reference = asset("manifestes/lot.json", dump(manifest).encode())
    top = {"schema": "atelier.remise_copies", "version_manifeste": 1, "etat": "pret",
           "annee_scolaire": "2026-2027", "espace_noms": "preparateur-fictif",
           "lots": [{"lot_id": "LOT-FICTIF", "version_manifeste": 1, "etat": "pret",
                     "manifeste_relatif": "lots/LOT-FICTIF/manifestes/lot.json",
                     "sha256": reference["sha256"], "taille_octets": reference["taille_octets"], "decomptes": {}}]}
    (root / "remise-v1.json").write_text(dump(top))
    return folder


def test_prepared_lot_provenance_publication_repeat_and_restart(tmp_path, monkeypatch):
    intake = tmp_path / "entrees"
    ready_lot(intake)
    monkeypatch.setenv("ATELIER_INTAKE", str(intake))
    monkeypatch.setenv("ATELIER_INTAKE_WORKSPACE", "1")
    base = "/api/v1/imports/prepared"
    route = base + "/LOT-FICTIF"
    with new_client(tmp_path / "atelier") as client:
        aid = assessment(client)
        client.get("/api/v1/health")
        args = {"workspace": 1, "assessment": aid, "copies": [{"copy_id": "C1"}]}
        config = client.get(base + "?workspace=1")
        assert config.status_code == 200 and config.json()["lots"][0]["id"] == "LOT-FICTIF"
        quoted = client.post(route + "/preview", json=args)
        assert quoted.status_code == 200, quoted.text
        send = {**args, "token": quoted.json()["token"]}
        result = client.post(route, json=send)
        assert result.status_code == 202, result.text
        store = client.app.state.store
        with store.transaction(write=True) as conn:
            operation = claim(conn)
        process(store, operation)
        status = client.get(f"/api/v1/jobs/{operation['id']}").json()
        assert status["state"] == "succeeded", status
        cid = status["result"]["copy_ids"][0]
    with new_client(tmp_path / "atelier") as client:
        client.get("/api/v1/health")
        replay = client.post(route, json=send)
        assert replay.json()["id"] == operation["id"]
        proof = client.get(f"/api/v1/imports/prepared/copies/{cid}/provenance?workspace=1").json()
        assert [(p["source_id"], p["page_source"]) for p in proof["pages"]] == [("F1", 3), ("F2", 2), ("F1", 1)]
        assert len(client.get(f"/api/v1/assessments/{aid}").json()["copies"]) == 1


def test_changed_prepared_bytes_refuse_all_publication(tmp_path, monkeypatch):
    intake = tmp_path / "entrees"
    folder = ready_lot(intake)
    monkeypatch.setenv("ATELIER_INTAKE", str(intake))
    monkeypatch.setenv("ATELIER_INTAKE_WORKSPACE", "1")
    with new_client(tmp_path / "atelier") as client:
        assessment_id = assessment(client)
        client.get("/api/v1/health")
        path = "/api/v1/imports/prepared/LOT-FICTIF"
        args = {"workspace": 1, "assessment": assessment_id, "copies": [{"copy_id": "C1"}]}
        token = client.post(path + "/preview", json=args).json()["token"]
        assert client.post(path, json={**args, "token": token}).status_code == 202
        (folder / "copies_preparees/C1.pdf").write_bytes(b"Fichier falsifie")
        store = client.app.state.store
        with store.transaction(write=True) as conn:
            operation = claim(conn)
        process(store, operation)
        state = client.get(f"/api/v1/jobs/{operation['id']}").json()
        assert state["state"] == "failed"
        assert not list(store.blobs.iterdir())


def test_prepared_origin_dissociation_retains_source_and_removes_dossier_metadata(tmp_path, monkeypatch):
    import io
    from reportlab.pdfgen.canvas import Canvas
    from atelier.privacy import DissociationConfirmation, _remove_dossier, purge_impact
    from atelier.store import load

    intake = tmp_path / "entrees"
    folder = ready_lot(intake)
    scan = io.BytesIO()
    book = Canvas(scan)
    for page in range(3):
        book.drawString(90, 700, f"TEMOIN FICTIF DISTINCT {page}")
        book.showPage()
    book.save()
    original = scan.getvalue()
    original_sha = sha256(original).hexdigest()
    record_path = folder / "manifestes" / "lot.json"
    manifest = load(record_path.read_text())
    for source in manifest["sources"]:
        (folder / source["chemin_relatif"]).write_bytes(original)
        source.update(sha256=original_sha, taille_octets=len(original))
    prepared = manifest["copies"][0]
    prepared["decisions"] = ["DÉCISION FICTIVE PRIVÉE À RETIRER"]
    record_path.write_text(dump(manifest))
    index = load((intake / "remise-v1.json").read_text())
    index["lots"][0].update(sha256=sha256(record_path.read_bytes()).hexdigest(), taille_octets=record_path.stat().st_size)
    (intake / "remise-v1.json").write_text(dump(index))
    monkeypatch.setenv("ATELIER_INTAKE", str(intake))
    monkeypatch.setenv("ATELIER_INTAKE_WORKSPACE", "1")
    monkeypatch.setenv("ATELIER_PURGE_REGISTRY", str(tmp_path / "registre"))
    with new_client(tmp_path / "atelier") as client:
        client.post("/api/v1/students/import", json={"year": "2026-2027",
            "csv": "student_id;nom;prenom;classe\n001;Atelier;Fictif;Fictif"})
        aid = assessment(client)
        route = "/api/v1/imports/prepared/LOT-FICTIF"
        client.get("/api/v1/health")
        selected = {"workspace": 1, "assessment": aid, "copies": [{"copy_id": "C1", "student": 1}]}
        token = client.post(route + "/preview", json=selected).json()["token"]
        assert client.post(route, json={**selected, "token": token}).status_code == 202
        store = client.app.state.store
        with store.transaction(write=True) as conn:
            operation = claim(conn)
        process(store, operation)
        with store.transaction() as conn:
            report = purge_impact(conn, 1)
            assert not report["deletion_available"] and report["dissociation_available"]
            assert not report["shared_purge"]
            assert {file["sha256"] for file in report["retained_files"]} == {original_sha}
        result = _remove_dossier(store, 1, DissociationConfirmation(
            preview_token=report["dissociation_token"], acknowledge_external=True, acknowledge_retained_source=True),
            dissociate=True)
        assert result["status"] == "dissocié"
        assert not (store.blobs / prepared["sha256"]).exists()
        assert (store.blobs / original_sha).read_bytes() == original
        with store.transaction() as conn:
            old = conn.execute("SELECT payload,result FROM job WHERE id=?", (operation["id"],)).fetchone()
            assert load(old["payload"])["copies"] == [] and load(old["result"])["copy_ids"] == []
            assert conn.execute("SELECT copy_id,decisions FROM prepared_copy").fetchone()["decisions"] == "{}"
        assert client.get("/api/v1/imports/prepared/copies/1/provenance?workspace=1").status_code == 404


def ready_split_lot(metadata, files):
    from atelier.store import load

    folder = ready_lot(metadata)
    files.mkdir(mode=0o700)
    category = files / "output/pdf/groupe-fictif"
    category.mkdir(parents=True)
    record = folder / "manifestes/lot.json"
    manifest = load(record.read_text())
    for original in manifest["sources"]:
        old = folder / original["chemin_relatif"]
        old.rename(files / old.name)
        original["chemin_relatif"] = old.name
    for prepared in manifest["copies"]:
        old = folder / prepared["chemin_relatif"]
        old.rename(category / old.name)
        prepared["chemin_relatif"] = (category / old.name).relative_to(files).as_posix()
    record.write_text(dump(manifest))
    index = load((metadata / "remise-v1.json").read_text())
    index["lots"][0].update(sha256=sha256(record.read_bytes()).hexdigest(), taille_octets=record.stat().st_size)
    (metadata / "remise-v1.json").write_text(dump(index))
    return category


def test_canonical_files_and_metadata_have_separate_bounded_roots(tmp_path, monkeypatch):
    metadata = tmp_path / "remise"
    files = tmp_path / "Copies"
    category = ready_split_lot(metadata, files)
    monkeypatch.setenv("ATELIER_INTAKE", str(metadata))
    monkeypatch.setenv("ATELIER_INTAKE_FILES", str(files))
    monkeypatch.setenv("ATELIER_INTAKE_WORKSPACE", "1")
    with new_client(tmp_path / "atelier") as client:
        aid = assessment(client)
        client.get("/api/v1/health")
        args = {"workspace": 1, "assessment": aid, "copies": [{"copy_id": "C1"}]}
        route = "/api/v1/imports/prepared/LOT-FICTIF"
        result = client.get(route + "/copies/C1/pdf?workspace=1")
        assert result.status_code == 200 and result.content.startswith(b"%PDF")
        quoted = client.post(route + "/preview", json=args)
        assert quoted.status_code == 200, quoted.text
        assert client.post(route, json={**args, "token": quoted.json()["token"]}).status_code == 202
        store = client.app.state.store
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
        assert client.get(f"/api/v1/jobs/{job['id']}").json()["state"] == "succeeded"
        assert client.get("/api/v1/imports/prepared?workspace=2").status_code == 403
        assert len(list(files.rglob("*.pdf"))) == 3 and not list(metadata.rglob("*.pdf"))
        original = category / "C1.pdf"
        outside = tmp_path / "hors-perimetre.pdf"
        original.rename(outside)
        original.symlink_to(outside)
        assert client.get(route + "/copies/C1/pdf?workspace=1").status_code == 409


def test_prepared_preflight_binds_the_identity_of_the_intake_directory(tmp_path, monkeypatch):
    import shutil

    intake = tmp_path / "entrees"
    ready_lot(intake)
    monkeypatch.setenv("ATELIER_INTAKE", str(intake))
    monkeypatch.setenv("ATELIER_INTAKE_WORKSPACE", "1")
    with new_client(tmp_path / "atelier") as client:
        aid = assessment(client)
        client.get("/api/v1/health")
        path = "/api/v1/imports/prepared/LOT-FICTIF"
        payload = {"workspace": 1, "assessment": aid, "copies": [{"copy_id": "C1"}]}
        preview = client.post(path + "/preview", json=payload).json()
        displaced = tmp_path / "ancienne-remise"
        intake.rename(displaced)
        shutil.copytree(displaced, intake)
        second = client.post(path, json={**payload, "token": preview["token"]})
        assert second.status_code == 409
        assert client.get("/api/v1/jobs").json() == []
        current = client.post(path + "/preview", json=payload).json()
        assert client.post(path, json={**payload, "token": current["token"]}).status_code == 202
        store = client.app.state.store
        with store.transaction(write=True) as conn:
            task = claim(conn)
        moved = tmp_path / "remise-deplacee"
        intake.rename(moved)
        shutil.copytree(moved, intake)
        process(store, task)
        result = client.get(f"/api/v1/jobs/{task['id']}").json()
        assert result["state"] == "failed" and "dossiers de remise" in result["error"]
        assert not list(store.blobs.iterdir())
