"""Vérifie l'inventaire et la concordance du TXT et du DOCX sans les modifier."""

import re
import subprocess
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

root = Path(__file__).resolve().parents[1]
word = root / "Cahier_des_charges_Atelier_de_correction.docx"
plain = (root / "Cahier_des_charges_Codex_Atelier_de_correction.txt").read_text(encoding="utf-8")
markdown = subprocess.check_output(["pandoc", "-t", "gfm", "--wrap=none", str(word)], text=True)
with ZipFile(word) as source:
    tree = ElementTree.fromstring(source.read("word/document.xml"))
cover = [item.text for item in tree.iter() if item.tag.endswith("}t")][:2]
lines = plain.splitlines()
assert [line.casefold() for line in lines[:2]] == [title.casefold() for title in cover]
for name, text in [("TXT", plain), ("DOCX", markdown)]:
    chapters = [int(n) for n in re.findall(r"^#{1,2} (\d+) ", text, re.M)]
    assert chapters == list(range(1, 30))
    for prefix, maximum in (("REQ", 154), ("REC", 36)):
        identifiers = [int(n) for n in re.findall(rf"^(?:\*\*)?{prefix}-(\d+)(?:\*\*)? —", text, re.M)]
        assert identifiers == list(range(1, maximum + 1))
    print(f"{name} : 29 chapitres, 154 exigences et 36 recettes, dans l’ordre, sans doublon.")


def normalize(text):
    text = re.sub(r"(?m)^\|[ |:\-]+\|\s*$|^```.*$", "", text)
    text = re.sub(r"[\s\\*#<>|]+", " ", text)
    text = re.sub(r"(?<=\[)\s+|\s+(?=\])", "", text)
    return " ".join(text.split())


markdown = re.sub(r"(?ms)^# Sommaire\s*\n.*?(?=^# 1 Mission)", "", markdown)
assert normalize("\n".join(lines[2:])) == normalize(markdown)
print("Concordance du texte après retrait du sommaire Word et normalisation des différences éditoriales.")
