"""Valider une campagne alternée complète puis résumer les temps POST en Markdown."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median


CASES = {"historique": 1, "masque": 1, "lot": 3}
TREES = ("reference", "candidat", "essai")
HISTORICAL_SHA = "5ff9f204bc1027f6205d7690b83752ae0124f7f34a1deb217e1132567c8e2b17"


def summarize(path, repetitions):
    samples = defaultdict(dict)
    digests = {}
    trees = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        tree, case, rep, phase = (
            row[key] for key in ("tree", "case", "repetition", "phase")
        )
        trees.add(tree)
        if tree not in TREES or case not in CASES or phase not in ("cold", "warm"):
            raise ValueError("Mode ou scénario inconnu.")
        index = row["iteration"]
        if rep not in range(repetitions) or index not in (
            (0,) if phase == "cold" else (1, 2, 3)
        ):
            raise ValueError("Répétition ou itération inattendue.")
        key = (tree, case, phase, rep)
        if index in samples[key]:
            raise ValueError("Mesure dupliquée.")
        sha = tuple(row["sha256"])
        if (
            len(sha) != len(set(sha))
            or len(sha) != row["size"]
            or len(sha) != CASES[case]
        ):
            raise ValueError("Nombre ou unicité des pages incorrects.")
        if digests.setdefault(case, sha) != sha or row["dimensions"] != [2481, 3508]:
            raise ValueError(
                "Les pages diffèrent entre les versions ou les répétitions."
            )
        expected_renders = CASES[case] if tree != "reference" and phase == "cold" else 0
        if row["renders"] != expected_renders:
            raise ValueError("Nombre de rendus inattendu pour le prévol.")
        samples[key][index] = row["elapsed_ms"]

    if trees not in (set(TREES), set(TREES[:2])) or repetitions < 5:
        raise ValueError(
            "La campagne requiert deux ou trois versions et au moins cinq répétitions."
        )
    if (
        digests.get("historique") != (HISTORICAL_SHA,)
        or digests.get("masque") != digests.get("lot", ())[:1]
    ):
        raise ValueError("Les pages témoins et les pages du lot divergent.")

    versions = [name for name in TREES if name in trees]
    print("| Scénario | Passage | " + " | ".join(versions) + " |")
    print("|---|---|" + "---:|" * len(versions))
    for case in CASES:
        for phase, label in (("cold", "Premier prévol"), ("warm", "Suivants")):
            cells = []
            for tree in versions:
                values = []
                for rep in range(repetitions):
                    batch = samples[tree, case, phase, rep]
                    if len(batch) != (1 if phase == "cold" else 3):
                        raise ValueError("Campagne incomplète.")
                    values.append(median(batch.values()))
                cells.append(
                    f"{median(values):.1f} [{min(values):.1f}–{max(values):.1f}]"
                )
            print(f"| {case} | {label} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mesures", type=Path)
    parser.add_argument("--repetitions", type=int, default=6)
    args = parser.parse_args()
    summarize(args.mesures, args.repetitions)
