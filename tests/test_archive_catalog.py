from test_purge import keys
from test_receipts import browser

from atelier.backup import create_backup
from atelier.store import Store


def test_archive_catalog_lists_this_installation_without_paths_or_keys(tmp_path, monkeypatch):
    registry = tmp_path / "registre"
    monkeypatch.setenv("ATELIER_PURGE_REGISTRY", str(registry))
    identity, recipient = keys(tmp_path)
    store = Store(tmp_path / "premier")
    other = Store(tmp_path / "autre")
    store.init()
    other.init()
    first = tmp_path / "archives" / "courante.age"
    create_backup(store, recipient, first)
    create_backup(other, recipient, tmp_path / "archives" / "voisine.age")
    with browser(store) as client:
        response = client.get("/api/v1/backups")
        assert response.status_code == 200
        [entry] = response.json()["archives"]
        assert entry["name"] == "courante.age" and entry["available"]
        assert entry["bytes"] == first.stat().st_size
        assert str(first.parent) not in response.text and str(identity) not in response.text
        first.rename(first.with_name("deplacee.age"))
        [updated] = client.get("/api/v1/backups").json()["archives"]
        assert updated["name"] == "courante.age" and not updated["available"]
