from io import BytesIO

from PIL import Image

from test_app import env


def test_visionneuse_et_plein_format_ont_des_validateurs_prives_distincts(env):
    base, client = env
    fichier = base / "01_pages" / "C01" / "p01_vue.jpg"
    Image.new("RGB", (1200, 2400), "white").save(fichier)
    source = fichier.read_bytes()
    route = "/page/C01/p01_vue.jpg"
    vignette = route + "?w=1600"
    vue = client.get("/copie/C01")
    assert vue.headers["Cache-Control"] == "no-store"
    assert f'src="{vignette}"' in vue.text and f'href="{route}"' in vue.text
    grand = client.get(route)
    apercu = client.get(vignette)
    assert grand.data == source and Image.open(BytesIO(apercu.data)).size == (800, 1600)
    assert grand.headers["ETag"] != apercu.headers["ETag"]
    for url, reponse in ((route, grand), (vignette, apercu)):
        assert reponse.headers["Cache-Control"] == "private, no-cache"
        revue = client.get(url, headers={"If-None-Match": "W/" + reponse.headers["ETag"]})
        assert revue.status_code == 304 and not revue.data
        assert revue.headers["Cache-Control"] == "private, no-cache"
    Image.new("RGB", (1200, 2400), "black").save(fichier)
    anciens = {"If-None-Match": apercu.headers["ETag"]}
    modifie = client.get(vignette, headers=anciens)
    assert modifie.status_code == 200 and modifie.headers["ETag"] != apercu.headers["ETag"]
    fichier.unlink()
    disparu = client.get(vignette, headers=anciens)
    assert disparu.status_code == 404 and disparu.headers["Cache-Control"] == "no-store"
