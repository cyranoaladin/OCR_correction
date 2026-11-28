import hashlib

from test_reading_impact import scored_copy
from test_receipts import browser


def test_export_id_binds_bytes_and_formats_are_repeatable(tmp_path):
    store, identifier, copy, _, snapshot = scored_copy(tmp_path)
    with browser(store) as client:
        source = client.get(f"/api/v1/copies/{identifier}").json()
        urls = [
            f"/api/v1/copies/{identifier}/export?snapshot={snapshot}",
            f"/api/v1/copies/{identifier}/export?snapshot={snapshot}&mode=dossier",
            *(f"/api/v1/assessments/{copy['assessment_id']}/export?format={mode}" for mode in ("csv", "json", "zip")),
        ]
        identifiers = set()
        for url in urls:
            first, second = client.get(url), client.get(url)
            assert first.status_code == second.status_code == 200
            assert first.content == second.content
            digest = hashlib.sha256(first.content).hexdigest()
            assert first.headers["X-Atelier-Artifact-ID"] == second.headers["X-Atelier-Artifact-ID"] == f"sha256:{digest}"
            identifiers.add(digest)
        assert len(identifiers) == len(urls)
        assert client.get(f"/api/v1/copies/{identifier}").json() == source
