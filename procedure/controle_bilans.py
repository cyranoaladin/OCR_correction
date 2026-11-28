#!/usr/bin/env python3
"""Contrôle automatique des bilans rédigés par profil, avant la relecture du professeur.

Un bilan est refusé s'il ne correspond pas exactement à son profil, s'il juge la personne plutôt que
la production, s'il infère une émotion, s'il cite une note ou des points, s'il mentionne un
aménagement ou une information de santé, ou s'il contient une adresse électronique.

Usage : python3 controle_bilans.py envoi.json bilans.json
"""
import json
import re
import sys
from pathlib import Path


class ErreurBilan(ValueError):
    pass


INTERDITS = {
    "jugement de la personne": re.compile(
        r"\b(tu es|tu n['’]es|vous êtes|vous n['’]êtes|cet élève|cette élève|l['’]élève est|paresseu\w*|fainéant\w*|brillant\w*|surdoué\w*|doué\w*|"
        r"nul|nulle|faible en|négligent\w*|inattenti\w*|immature\w*|bavard\w*|manque de (?:sérieux|travail|motivation|volonté))\b", re.I),
    "inférence émotionnelle": re.compile(
        r"(stress|anxi|angoiss|démotiv|motivation|confiance en (?:soi|lui|elle|toi|vous)|émoti|frustr|\bpeur\b|trist|panique|décourag|énerv|timide)", re.I),
    "note ou points": re.compile(r"\d+(?:[.,]\d+)?\s*(?:/\s*20|sur\s*20\b|points?\b|pts\b)", re.I),
    "santé ou aménagement": re.compile(
        r"(\bPAP\b|\bPPS\b|\bPAI\b|\bMDPH\b|dys(?:lex|prax|calcul|orthograph|phas)|tiers[- ]temps|aménagement|handicap|médic|trouble|diagnostic)", re.I),
    "adresse électronique": re.compile(r"@"),
}
CLES_BILAN = {"profil", "synthese", "reussites", "priorites"}


def _textes(bilan):
    yield bilan["synthese"]
    for r in bilan["reussites"]:
        yield r["texte"]
    for p in bilan["priorites"]:
        yield p["constat"]
        yield p["action"]


def controler(envoi, bilans):
    profils = {p["profil"]: p["resultats"] for p in envoi["profils"]}
    if set(bilans) != {"version", "bilans"} or bilans["version"] != 1 or not bilans["bilans"]:
        raise ErreurBilan("Structure inattendue ou ensemble vide")
    vus = set()
    for b in bilans["bilans"]:
        if set(b) != CLES_BILAN:
            raise ErreurBilan("Champs inattendus dans un bilan")
        nom = b["profil"]
        if nom not in profils or nom in vus:
            raise ErreurBilan(f"Profil inconnu ou en double : {nom}")
        vus.add(nom)
        res = profils[nom]
        if not isinstance(b["synthese"], str) or not 40 <= len(b["synthese"]) <= 900:
            raise ErreurBilan(f"{nom} : synthèse de longueur inattendue")
        for r in b["reussites"]:
            if set(r) != {"critere", "texte"} or res.get(r["critere"]) != "A":
                raise ErreurBilan(f"{nom} : réussite sur un critère non acquis ou absent du profil")
        for p in b["priorites"]:
            if set(p) != {"critere", "constat", "action"} or res.get(p["critere"]) not in {"P", "N", "NT"}:
                raise ErreurBilan(f"{nom} : priorité sur un critère acquis ou absent du profil")
        for t in _textes(b):
            if not isinstance(t, str) or not t.strip() or len(t) > 900:
                raise ErreurBilan(f"{nom} : texte vide ou trop long")
            for motif, regle in INTERDITS.items():
                if regle.search(t):
                    raise ErreurBilan(f"{nom} : {motif}")
    if vus != set(profils):
        raise ErreurBilan("Chaque profil doit avoir exactement un bilan")
    return len(vus)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    n = controler(*(json.loads(Path(a).read_text(encoding="utf-8")) for a in sys.argv[1:]))
    print(f"{n} bilans conformes au contrôle automatique. Relecture du professeur requise avant publication.")
