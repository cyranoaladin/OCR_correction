"""La démonstration est reproductible depuis le seul dossier circuit."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from modele import Circuit


def test_demo_synthetique_sans_dossier_des_copies(tmp_path):
    circuit_isole = tmp_path / "circuit"
    projet = Path(__file__).resolve().parent
    shutil.copytree(projet, circuit_isole, ignore=shutil.ignore_patterns("__pycache__"))
    environnement = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    environnement["PYTHONDONTWRITEBYTECODE"] = "1"
    evaluation = tmp_path / "demo"
    generation = subprocess.run(
        [sys.executable, str(circuit_isole / "creer_demo.py"), str(evaluation), "--etapes"],
        cwd=tmp_path, env=environnement, capture_output=True, text=True, check=False,
    )
    assert generation.returncode == 0, generation.stderr

    circuit = Circuit(evaluation)
    fixture = circuit_isole / "fixtures" / "bareme_demo.json"
    assert circuit.bareme == json.loads(fixture.read_text(encoding="utf-8"))
    assert circuit.max_unites == 80
    codes = ["D01", "D02", "D03", "D04", "D05", "D06"]
    assert sorted(p.name for p in (evaluation / "01_pages").iterdir()) == codes
    correspondance = json.loads((evaluation / "prive/correspondance.json").read_text(encoding="utf-8"))["copies"]
    assert len({correspondance[code]["nom"] for code in codes}) == len(codes)
    assert circuit.saisie("D01") is None
    assert circuit.est_verrouillee("D02") and circuit.confrontation("D02") is None
    assert "2.2" not in circuit.arbitrages("D03")
    assert circuit.etat_verification("D05")["code"] == "disponible"
    assert circuit.confrontation("D05") is None
    assert circuit.lecture_bilan("D06")["bilan"] is not None
    assert circuit.lecture_bilan("D06")["trace"]["validation_bilan"] is None

    verification = evaluation / "03_corrections" / "D03" / "decisions_finales.json"
    correction = json.loads(verification.read_text(encoding="utf-8"))
    fiche = circuit.fiche_verification("D03")
    assert all(correction[champ] == valeur for champ, valeur in fiche.items())
    preuve = next(critere for critere in correction["criteres"] if critere["id"] == "2.2.8")
    assert preuve["unites"] > 0 and preuve["page_pdf"] == 2

    fichier = evaluation / "04_bilans" / "D04" / "bilan.json"
    bilan = json.loads(fichier.read_text(encoding="utf-8"))
    assert bilan["evaluation_id"] == fiche["evaluation_id"]
    assert bilan["annotations"][0]["critere"] == "3.3.1"
    assert circuit.note_finale("D04")["note_sur_20"] == 17.50
    assert circuit.tracabilite("D04")["complet"]
