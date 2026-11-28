import os
from pathlib import Path
import sys

import pytest

from atelier import launcher


@pytest.fixture
def projet(tmp_path):
    frontend = tmp_path / "frontend"
    (frontend / "src").mkdir(parents=True)
    (frontend / "src/app.ts").write_text("document.body.textContent = 'Copie fictive';\n")
    (frontend / "index.html").write_text('<script type="module" src="/src/app.ts"></script>')
    (frontend / "package.json").write_text('{"type":"module"}')
    (frontend / "package-lock.json").write_text('{}')
    (frontend / "tsconfig.json").write_text('{"compilerOptions":{"noEmit":true},"include":["src"]}')
    (frontend / "node_modules").symlink_to(Path(__file__).resolve().parents[1] / "frontend/node_modules")
    theme = tmp_path / "circuit/static/theme-poste.css"
    theme.parent.mkdir(parents=True)
    theme.write_text(":root { color: green; }\n")
    return tmp_path


def test_demarrage_et_redemarrage_refusent_le_vieux_build_avant_de_toucher_aux_donnees(projet, monkeypatch):
    dist = projet / "frontend/dist"
    dist.mkdir()
    (dist / "index.html").write_text("Ancien écran fictif")
    monkeypatch.setattr(launcher, "ROOT", projet)

    def interdit(*args, **kwargs):
        pytest.fail("Le contrôle du build doit précéder l’accès aux données et au service.")

    monkeypatch.setattr(launcher, "Store", interdit)
    monkeypatch.setattr(launcher, "stop", interdit)
    for commande in ("start", "restart", "supervise"):
        monkeypatch.setattr(sys, "argv", ["atelier", commande])
        with pytest.raises(SystemExit, match="npm --prefix frontend run build"):
            launcher.main()


def test_build_verifie_sources_css_et_actifs_meme_sans_changement_de_date(projet):
    from atelier.frontend_build import BuildError, construire, verifier

    construire(projet)
    dist = projet / "frontend/dist"
    assert verifier(projet) == verifier(projet, dist)
    assert list((dist / "assets").glob("*.js"))

    for fichier in (projet / "frontend/src/app.ts", projet / "circuit/static/theme-poste.css", dist / "index.html"):
        avant = fichier.read_bytes()
        dates = fichier.stat()
        fichier.write_bytes(avant + b"\n")
        os.utime(fichier, ns=(dates.st_atime_ns, dates.st_mtime_ns))
        with pytest.raises(BuildError, match="npm --prefix frontend run build"):
            verifier(projet)
        fichier.write_bytes(avant)
        assert verifier(projet)
