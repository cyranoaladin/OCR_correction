"""Reconstruit la couverture depuis les exigences et les résultats de recette."""
import csv
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = (ROOT / "Cahier_des_charges_Codex_Atelier_de_correction.txt").read_text()
groups = [
    (5, "Installation et référentiels", "34,36"),
    (14, "Moteur métier", "05,06,15,17,20,32"),
    (21, "Fournisseurs", "23,24,35"),
    (27, "Interface", "09,19,36"),
    (30, "Scolarité", "01,04,33"),
    (35, "Références et barème", "10,11,12,18"),
    (41, "Documents et assemblage", "02,03,04,25,31"),
    (54, "Lecture et incertitudes", "05,06,07,08,09,17"),
    (60, "Correction mathématique", "10,11,12,15,26"),
    (68, "Correction NSI et SNT", "07,13,14,26"),
    (76, "Notation et instantanés", "11,15,17,18,20,32"),
    (83, "Annotations et exports", "19,31,32"),
    (93, "Appréciations et suivi", "16,32,33"),
    (97, "Chaîne assistée", "15,17,20,27,35"),
    (105, "Persistance et versions", "17,18,19,21,32"),
    (110, "Architecture", "22,34,36"),
    (119, "File et budget", "22,23,24,35"),
    (128, "Confidentialité et sécurité", "25,27,28,29"),
    (132, "Confinement", "13,26"),
    (139, "Exploitation", "30,34,36"),
    (145, "Qualité et performance", "15,32,36"),
    (150, "Corpus et qualification", "35,36"),
    (154, "Remise", "34,35,36"),
]
docs = ROOT / "docs"
tracking = docs / "preuves.tsv"
with tracking.open() as file:
    evidence = {}
    for row in csv.DictReader(file, delimiter="\t"):
        assert row["ID"] not in evidence, f"Disposition en double : {row['ID']}"
        evidence[row["ID"]] = row

expected = {f"{prefix}-{i:02}" for prefix, end in [("REQ", 154), ("REC", 36)] for i in range(1, end + 1)}
assert set(evidence) == expected, f"Dispositions manquantes : {expected - set(evidence)}"
extra = ["Parcours", "Nature", "Environnement", "Version", "Données"]
with (docs / "MATRICE.tsv").open("w", newline="") as file:
    writer = csv.writer(file, delimiter="\t")
    writer.writerow(["ID", "Texte de référence", "Composant", "Recette", "État", "Preuve", "Limite", *extra])
    for prefix, end in [("REQ", 154), ("REC", 36)]:
        matches = re.findall(rf"^({prefix}-(\d+)) — (.+)$", spec, re.M)
        assert [int(i) for _, i, _ in matches] == list(range(1, end + 1))
        for key, number, description in matches:
            if prefix == "REQ":
                _, component, cases = next(group for group in groups if int(number) <= group[0])
                recipes = ", ".join(f"REC-{number}" for number in cases.split(","))
            else:
                component = ", ".join(dict.fromkeys(group[1] for group in groups if number in group[2].split(",")))
                recipes = key
            row = evidence[key]
            writer.writerow([key, description, row.get("Composants") or component, recipes, row["État"],
                             row["Preuve"], row["Limite"], *(row[name] for name in extra)])
