from io import BytesIO

from PIL import Image

from test_assisted_workflow import assigned_copy
from test_circuit_preparation import _confirm, _evaluation, _instructions, _preview
from test_receipts import browser
from atelier.store import Store, one


def test_images_atelier_se_revalident_selon_la_representation(tmp_path):
    raw = BytesIO()
    Image.new("RGB", (2400, 1200), "white").save(raw, format="PDF", resolution=300)
    store, copie, page = assigned_copy(tmp_path, raw=raw.getvalue())
    chemin = f"/api/v1/pages/{page}/image"
    with store.transaction() as conn:
        digest = one(conn, "SELECT digest FROM source_page WHERE id=?", (page,))["digest"]
    with browser(store) as client:
        source = client.get(chemin)
        vignette = client.get(chemin + "?w=1600")
        assert source.content == (store.blobs / digest).read_bytes()
        assert Image.open(BytesIO(vignette.content)).size == (1600, 800)
        assert max(Image.open(BytesIO(client.get(chemin + "?thumbnail=true").content)).size) <= 440
        assert source.headers["etag"] != vignette.headers["etag"]
        for url, rep in ((chemin, source), (chemin + "?w=1600", vignette)):
            assert rep.headers["cache-control"] == "private, no-cache"
            hit = client.get(url, headers={"If-None-Match": "W/" + rep.headers["etag"]})
            assert hit.status_code == 304 and not hit.content
            assert hit.headers["cache-control"] == "private, no-cache"
        mask = client.get(f"/api/v1/copies/{copie}/masked/{page}", headers={"If-None-Match": "*"})
        assert mask.status_code != 304 and mask.headers["cache-control"] == "no-store"
        (store.blobs / digest).unlink()
        absent = client.get(chemin, headers={"If-None-Match": source.headers["etag"]})
        assert absent.status_code == 404 and absent.headers["cache-control"] == "no-store"


def test_le_montage_atelier_preserve_le_cache_prive_de_flask(tmp_path):
    store = Store(tmp_path)
    store.init()
    numero, _, _ = _evaluation(store)
    with browser(store) as client:
        client.get("/")
        assert _instructions(client, numero).status_code == 200
        ouvert = _confirm(client, numero, _preview(client, numero)["revision"])
        assert ouvert.status_code == 200, ouvert.text
        chemin = f"/circuit/{numero}/page/C001/p01_vue.jpg?w=1600"
        initial = client.get(chemin)
        assert initial.status_code == 200, initial.text
        assert initial.headers["cache-control"] == "private, no-cache"
        suite = client.get(chemin, headers={"If-None-Match": initial.headers["etag"]})
        assert suite.status_code == 304 and suite.headers["cache-control"] == "private, no-cache"
        assert client.get(f"/circuit/{numero}/copie/C001").headers["cache-control"] == "no-store"
