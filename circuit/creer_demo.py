#!/usr/bin/env python3
"""Évaluation fictive pour montrer le circuit, avec son propre barème et des scans inventés.

Les six copies sont à une étape différente :
- D01 : à noter ;
- D02 : notée et verrouillée par le professeur, en attente de la vérification IA ;
- D03 : vérifiée par l'IA, une hausse attend la décision du professeur ;
- D04 : circuit complet, avec une hausse acceptée et le bilan validé.
- D05 : résultat de la vérification disponible, comparaison à faire.
- D06 : comparaison terminée, bilan à relire.

Usage : python circuit/creer_demo.py <dossier vide> [--etapes]
Sans --etapes, les six copies restent à noter.
"""
import json
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).parent))
from initialiser import initialiser_evaluation  # noqa: E402
from modele import Circuit  # noqa: E402

BAREME_DEMO = Path(__file__).with_name("fixtures") / "bareme_demo.json"
POLICE = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"
NOMS = {"D01": "Amel", "D02": "Yassine", "D03": "Lina", "D04": "Sami", "D05": "Nour", "D06": "Meriem"}
PAGES = [
    ["Exercice 1", "1) f'(x) = -e^(-x) - 1", "   e^(-x) > 0 donc f'(x) < 0 : f est strictement décroissante sur [0;1]",
     "   f(0) = 1 et f(1) = e^(-1) - 1 ≈ -0,63", "2) f continue et strictement décroissante, 0 ∈ [f(1) ; f(0)]",
     "   d'après le corollaire du TVI, f(x) = 0 a une unique solution β", "3) f(0,56) ≈ 0,011 > 0 et f(0,57) ≈ -0,004 < 0",
     "   donc 0,56 < β < 0,57"],
    ["Exercice 2", "1) p'(x) = 3x² - 3 = 3(x-1)(x+1)", "   p croissante sur ]-∞;-1], décroissante sur [-1;1], croissante sur [1;+∞[",
     "2) sur chaque intervalle, p est continue et strictement monotone", "   et 0 est dans l'image : une solution sur chacun, 3 en tout",
     "3) a. p(0,34) > 0 et p(0,35) < 0 donc 0,34 < α < 0,35",
     "3) b. Sur [−1;1], p décroît : positif avant α, négatif après.",
     "Exercice 3 · 1) g'(x) = 1/(x+2)² > 0 : g croissante sur [1;2]",
     "   g(1) = 5/3 et g(2) = 7/4, donc g([1;2]) ⊂ [1;2]", "2) récurrence : 1 ≤ u(n) ≤ u(n+1) ≤ 2", "3) u croissante et majorée : elle converge vers ℓ = √3"],
]


def page(texte, chemin, titre):
    im = Image.new("RGB", (1240, 1754), "white")
    dr = ImageDraw.Draw(im)
    for i in range(34):
        dr.line((70, 190 + i * 46, 1170, 190 + i * 46), fill=(205, 215, 235))
    dr.line((150, 120, 150, 1700), fill=(235, 170, 170), width=2)
    f, petit = ImageFont.truetype(POLICE, 30), ImageFont.truetype(POLICE, 24)
    dr.text((170, 110), titre, fill=(90, 90, 90), font=petit)
    for i, ligne in enumerate(texte):
        dr.text((170, 168 + i * 92), ligne, fill=(25, 45, 120), font=f)
    im.save(chemin, quality=82)


def correction_ia(circuit, copie, cible):
    """Correction IA fictive : chaque critère reçoit ses unités, avec l'attendu du barème comme justification."""
    criteres = []
    for q in circuit.bareme["questions"]:
        reste = cible[q["id"]]
        for c in q["criteres"]:
            u = min(c["max_unites"], reste)
            reste -= u
            preuve = {"id": c["id"], "unites": u, "preuve": "(copie fictive)",
                      "justification": f"{'Acquis' if u == c['max_unites'] else ('Partiel' if u else 'Non acquis')} : {c.get('attendu', '')}"}
            if c["id"] == "2.2.8" and u:
                preuve["page_pdf"] = 2
                preuve["preuve"] = "Sur chaque intervalle, p est continue et strictement monotone."
            criteres.append(preuve)
    d = circuit.base / "03_corrections" / copie
    d.mkdir(parents=True, exist_ok=True)
    donnees = {**circuit.fiche_verification(copie), "criteres": criteres}
    (d / "decisions_finales.json").write_text(json.dumps(donnees, ensure_ascii=False, indent=1), encoding="utf-8")


def main(dossier, etapes):
    d = Path(dossier)
    initialiser_evaluation(d, BAREME_DEMO)
    for c, nom in NOMS.items():
        (d / "01_pages" / c).mkdir(parents=True)
        for i, texte in enumerate(PAGES, 1):
            page(texte, d / "01_pages" / c / f"p{i:02d}_vue.jpg", f"Copie fictive {c} · {nom} · page {i}")
    (d / "prive" / "correspondance.json").write_text(json.dumps({"copies": {k: {"nom": v} for k, v in NOMS.items()}}, ensure_ascii=False))
    if etapes:
        ev = Circuit(d)
        prof = {"1.1": 5, "1.2": 6, "1.3": 4, "2.1": 8, "2.2": 12, "2.3a": 3, "2.3b": 4, "3.1": 8, "3.2": 8, "3.3": 10}
        com = {"1.1": "dérivée juste, signe bien justifié", "2.2": "unicité non justifiée sur la 3e branche", "3.3": "passage à la limite incomplet"}
        for c in ("D02", "D03", "D04", "D05", "D06"):
            ev.enregistrer_saisie(c, prof, com)
            ev.verrouiller(c)
        time.sleep(1.1)
        for c in ("D03", "D04"):
            correction_ia(ev, c, {**prof, "2.2": 14, "3.3": 9})   # l'IA trouve plus en 2.2, moins en 3.3
            ev.confronter(c)
        for c in ("D05", "D06"):
            correction_ia(ev, c, prof)
        ev.confronter("D06")
        bilan_a_relire = d / "04_bilans" / "D06" / "bilan.json"
        bilan_a_relire.parent.mkdir(parents=True)
        bilan_a_relire.write_text(json.dumps({
            "copie": "D06", "evaluation_id": ev.fiche_verification("D06")["evaluation_id"],
            "appreciation": "Vérifiez le retour sur le passage à la limite avant de valider le bilan.",
        }, ensure_ascii=False), encoding="utf-8")
        ev.arbitrer("D04", "2.2", True, "La copie invoque la stricte monotonie sur les trois branches. Le critère d’unicité reçoit un crédit supplémentaire.")
        b = d / "04_bilans" / "D04"
        b.mkdir(parents=True)
        (b / "bilan.json").write_text(json.dumps({
            "copie": "D04",
            "evaluation_id": ev.fiche_verification("D04")["evaluation_id"],
            "appreciation": "Copie fictive. Les études de fonctions sont rigoureuses et les théorèmes sont cités avec leurs hypothèses. "
                            "La priorité est le passage à la limite dans la suite récurrente : écrire la continuité de g en ℓ avant de conclure.",
            "questions": [{"id": "2.2", "retour": "Existence et unicité établies sur chaque branche, avec la stricte monotonie."},
                          {"id": "3.3", "retour": "La limite √3 est juste ; il manque la continuité de g en ℓ pour passer à la limite."}],
            "annotations": [{"page": 2, "y_pct": 62, "critere": "3.3.1", "ancre": "u croissante et majorée",
                             "texte": "Justifie la continuité de g avant de passer à la limite."}],
            "plan_de_travail": ["Rédige le passage à la limite en citant la continuité de g."],
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        ev.valider_bilan("D04")
    print(f"Évaluation fictive prête dans {d}")


if __name__ == "__main__":
    main(sys.argv[1], "--etapes" in sys.argv[2:])
