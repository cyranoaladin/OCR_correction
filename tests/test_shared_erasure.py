import hashlib
from contextlib import closing

import pytest
from pypdfium2 import PdfDocument

from atelier.backup import BackupError, create_backup, restore_backup
from atelier.copies import current
from atelier.store import Store, load

from test_purge import api, keys
from test_shared_purge import shared_source


def rendered_pages(response):
    assert response.status_code == 200
    with PdfDocument(response.content) as document:
        pages = []
        for index in range(len(document)):
            with closing(document[index]) as page, closing(page.render(scale=1)) as bitmap:
                pages.append(hashlib.sha256(bitmap.to_pil().tobytes()).hexdigest())
        return pages


def test_erasure_separates_shared_sources_and_preserves_neighbor(shared_source, tmp_path):
    store, assessment, left, right, pages, cut, kept, original, raw = shared_source
    identity, recipient = keys(tmp_path)
    old = tmp_path / "avant.age"
    create_backup(store, recipient, old)
    old_archive_sha256 = hashlib.sha256(old.read_bytes()).hexdigest()

    client = api(store)
    path = f"/api/v1/students/{left}/privacy"
    kept_id = kept["copy"]["id"]
    neighbor = f"/api/v1/copies/{kept_id}"
    before_image = client.get(f"/api/v1/pages/{pages[1]}/image").content
    before_copy = client.get(neighbor).json()
    before_pdf = rendered_pages(client.get(neighbor + "/export"))
    with store.transaction() as conn:
        removed_images = conn.execute("SELECT digest,thumbnail FROM source_page WHERE id=?", (pages[0],)).fetchone()
        kept_source = current(conn, kept_id)["pages"][0]

    impact = client.get(path + "/impact").json()
    assert impact["shared_purge"]["preview_token"]
    assert impact["shared_purge"]["retired_sources"] == [original]
    assert impact["shared_purge"]["retained_page_ids"] == [pages[1]]
    is_pdf = raw.startswith(b"%PDF")
    rasterized = impact["shared_purge"]["rasterized_page_ids"]
    assert rasterized == ([pages[1]] if is_pdf else [])
    body = {"preview_token": impact["shared_purge"]["preview_token"], "acknowledge_external": True}
    assert client.post(path + "/purge-shared", json=body).status_code == 422
    result = client.post(path + "/purge-shared", json={**body, "acknowledge_source_changes": True})
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "supprimé"
    assert not result.json()["cleanup_pending"]

    assert not (store.blobs / original).exists()
    assert all(not (store.blobs / digest).exists() for digest in removed_images)
    assert client.get(path + "/export").status_code == 404
    assert client.get(f"/api/v1/copies/{cut['copy']['id']}/export").status_code == 404
    assert client.get(f"/api/v1/pages/{pages[0]}/image").status_code == 404
    after_copy = client.get(neighbor).json()
    assert all(after_copy[key] == before_copy[key] for key in before_copy if key != "pages")
    assert client.get(f"/api/v1/pages/{pages[1]}/image").content == before_image
    assert rendered_pages(client.get(neighbor + "/export")) == before_pdf
    assert client.get(f"/api/v1/students/{right}/privacy/impact").json()["deletion_available"]

    with store.transaction() as conn:
        survived = current(conn, kept_id)["pages"][0]
        assert survived["id"] == kept_source["id"]
        source_bytes = client.get(f"/api/v1/documents/{survived['file_id']}/original").content
        if is_pdf:
            assert survived["original_digest"] == kept_source["digest"]
            assert source_bytes == before_image
        else:
            assert survived["original_digest"] == kept_source["original_digest"]
            assert source_bytes == (store.blobs / kept_source["original_digest"]).read_bytes()
        snapshot = load(conn.execute("SELECT data FROM snapshot WHERE id=?", (kept["id"],)).fetchone()[0])
        expected = {**kept, "copy": {**kept["copy"], "pages": [survived]}}
        assert snapshot == expected
        revisions = conn.execute("SELECT data FROM copy_revision WHERE copy_id=?", (kept_id,)).fetchall()
        assert all(load(row[0])["pages"][0]["original_digest"] == survived["original_digest"] for row in revisions)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert client.post(f"/api/v1/assessments/{assessment}/upload",
                       files={"file": ("renomme.pdf" if is_pdf else "renomme.zip", raw)}).status_code == 409
    assert client.post(f"/api/v1/assessments/{assessment}/documents", data={"kind": "subject"},
                       files={"file": ("renomme.pdf" if is_pdf else "renomme.zip", raw)}).status_code == 409
    with pytest.raises(BackupError, match="suppression"):
        restore_backup(old, identity, tmp_path / "interdite")
    assert hashlib.sha256(old.read_bytes()).hexdigest() == old_archive_sha256
    fresh = tmp_path / "apres.age"
    create_backup(store, recipient, fresh)
    target = tmp_path / "restauree"
    restore_backup(fresh, identity, target)
    assert not (Store(target).blobs / original).exists()
    assert rendered_pages(api(Store(target)).get(neighbor + "/export")) == before_pdf


def test_shared_erasure_refuses_an_unassigned_neighbor(shared_source):
    store, _, left, _, pages, _, _, original, raw = shared_source
    with store.transaction(write=True) as conn:
        conn.execute("DELETE FROM assignment WHERE page_id=?", (pages[1],))
    client = api(store)
    path = f"/api/v1/students/{left}/privacy"
    assert client.get(path + "/impact").json()["shared_purge"] is None
    outcome = client.post(path + "/purge-shared", json={
        "preview_token": "a" * 64, "acknowledge_external": True, "acknowledge_source_changes": True,
    })
    assert outcome.status_code == 409
    assert (store.blobs / original).read_bytes() == raw


def test_shared_erasure_rolls_back_with_missing_replacement_source(shared_source):
    store, _, left, _, pages, _, _, original, raw = shared_source
    client = api(store)
    path = f"/api/v1/students/{left}/privacy"
    impact = client.get(path + "/impact").json()["shared_purge"]
    with store.transaction() as conn:
        source = conn.execute("""SELECT p.digest,f.digest FROM source_page p JOIN source_file f ON f.id=p.file_id
            WHERE p.id=?""", (pages[1],)).fetchone()
    replacement = store.blobs / source[0 if impact["rasterized_page_ids"] else 1]
    replacement.rename(replacement.with_name("page-panne-fictive"))
    outcome = client.post(path + "/purge-shared", json={"preview_token": impact["preview_token"],
        "acknowledge_external": True, "acknowledge_source_changes": True})
    assert outcome.status_code == 409
    assert "empreinte" in outcome.json()["detail"]
    assert client.get(path + "/export").status_code == 200
    assert (store.blobs / original).read_bytes() == raw
