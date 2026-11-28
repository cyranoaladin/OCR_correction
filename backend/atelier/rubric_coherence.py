"""Contrôles des totaux explicitement annoncés et des libellés du barème."""

import re
from collections import defaultdict
from decimal import Decimal
from itertools import combinations

from .grading import decimal, display
from .question_references import required_questions


TOTAL_LINE = re.compile(r"(?P<label>sous-total|total(?:\s+(?:général|du\s+sujet|du\s+corrigé|de\s+la\s+question))?)\s*:\s*"
                        r"(?P<points>[0-9]{1,6}(?:[.,][0-9]{1,6})?)\s*(?:points?|pts?)\s*\.?",
                        re.IGNORECASE)


NUMBER = r"[+−-]?\d{1,8}(?:[.,]\d{1,6})?"
NUMERIC_EQUALITY = re.compile(
    rf"(?:Résultat\s+attendu\s*:\s*)?({NUMBER})\s*([+−×÷*\-/])\s*({NUMBER})\s*=\s*({NUMBER})\s*\.?",
    re.IGNORECASE,
)


def numeric_equality_holds(line):
    match = NUMERIC_EQUALITY.fullmatch(line.strip())
    if match is None:
        return None
    left, operator, right, total = match.groups()
    a, b, expected = (Decimal(value.replace("−", "-").replace(",", ".")) for value in (left, right, total))
    return {"+": a + b == expected, "−": a - b == expected, "-": a - b == expected,
            "×": a * b == expected, "*": a * b == expected,
            "÷": b != 0 and a == b * expected, "/": b != 0 and a == b * expected}[operator]


def inspect_arithmetic(question, subject, reference, criteria):
    for source, text in (("Sujet", subject), ("Corrigé", reference)):
        for index, line in enumerate(text.splitlines(), 1):
            if numeric_equality_holds(line) is False:
                yield {"code": "numeric_reference", "question": question, "source": source,
                       "criteria": [item["id"] for item in criteria], "source_line": index,
                       "message": f"Égalité numérique à vérifier ligne {index}. Vérifiez la référence avant de noter."}

def announced_totals(text, general):
    declared = defaultdict(list)
    for line in text.splitlines():
        if match := TOTAL_LINE.fullmatch(line.strip()):
            declared[" ".join(match["label"].casefold().split())].append(decimal(match["points"]))
    if not general:
        return {value for label in ("total", "sous-total", "total de la question") for value in declared[label]}
    explicit = {value for label in ("total général", "total du sujet", "total du corrigé") for value in declared[label]}
    return explicit or (set(declared["total"]) if len(declared["total"]) == 1 else set())


def inspect_totals(question, subject, reference, criteria):
    scope = {"question": question, "criteria": [item["id"] for item in criteria]}
    maximum = sum((decimal(item["max"]) for item in criteria if not item["bonus"]), Decimal(0))
    totals = {"Sujet": announced_totals(subject, question is None),
              "Corrigé": announced_totals(reference, question is None)}
    for source, values in totals.items():
        for value in sorted(values - {maximum}):
            yield {"code": "announced_total", **scope, "source": source,
                   "announced": display(value.normalize()), "computed": display(maximum.normalize()),
                   "message": f"Total annoncé de {display(value.normalize())} point(s) pour "
                              f"{display(maximum.normalize())} au barème, hors bonus."}
    if totals["Sujet"] and totals["Corrigé"] and totals["Sujet"] != totals["Corrigé"]:
        yield {"code": "source_totals", **scope, "source": "Sujet et corrigé",
               "message": "Les annonces de total du sujet et du corrigé diffèrent."}


def missing_sources(assessment, question):
    structured = assessment.get("question_references", {})
    if structured or assessment.get("structured_rubric"):
        source = structured.get(question, {})
        subject, reference = source.get("statement", ""), source.get("reference", "")
    else:
        subject, reference = assessment["subject"], assessment["reference"]
    return [label for label, value in (("Sujet", subject), ("Corrigé", reference)) if not value.strip()]


def reference_status(assessment):
    rubric = assessment["rubric"]
    by_question = defaultdict(list)
    for criterion in rubric:
        by_question[criterion["question"]].append(criterion)

    def total(items, *, bonus):
        return display(sum((decimal(item["max"]) for item in items if item.get("bonus", False) == bonus), Decimal(0)).normalize())

    questions = []
    blocked_questions = set(assessment.get("structured_rubric", {}).get("blocked_questions", []))
    for question, criteria in by_question.items():
        dependencies = sorted(required_questions(assessment, criteria))
        missing = [{"question": key, "fields": fields} for key in dependencies
                   if (fields := missing_sources(assessment, key) or
                       (["Arbitrage des références"] if key in blocked_questions else []))]
        questions.append({"question": question, "criteria": [item["id"] for item in criteria],
                          "maximum": total(criteria, bonus=False), "bonus": total(criteria, bonus=True),
                          "dependencies": [key for key in dependencies if key != question], "missing": missing})
    return {"version": assessment["version"], "variant": assessment["variant"], "rounding": assessment["rounding"],
            "mode": "questions" if assessment.get("question_references") or assessment.get("structured_rubric") else "global", "rubric": bool(rubric),
            "maximum": total(rubric, bonus=False), "bonus": total(rubric, bonus=True),
            "declared_maximum": assessment.get("expected_maximum"),
            "questions": questions, "warnings": rubric_coherence(assessment)}


def rubric_coherence(assessment):
    rubric = assessment["rubric"]
    warnings = list(inspect_totals(None, assessment["subject"], assessment["reference"], rubric))
    warnings.extend(inspect_arithmetic(None, assessment["subject"], assessment["reference"], rubric))
    references = assessment.get("question_references", {})
    by_question, by_label = defaultdict(list), defaultdict(list)
    for item in rubric:
        by_question[item["question"]].append(item)
        label = " ".join(item["label"].split()).casefold()
        if label:
            by_label[item["question"], label].append(item)
    if references:
        for question, criteria in by_question.items():
            source = references.get(question)
            if source:
                warnings.extend(inspect_totals(question, source["statement"], source["reference"], criteria))
                warnings.extend(inspect_arithmetic(question, source["statement"], source["reference"], criteria))
                for field in missing_sources(assessment, question):
                    warnings.append({"code": "missing_reference", "question": question, "source": field,
                                     "criteria": [item["id"] for item in criteria],
                                     "message": f"{field} à compléter avant la correction assistée de cette question."})
            else:
                warnings.append({"code": "missing_reference", "question": question, "source": "Barème",
                                 "criteria": [item["id"] for item in criteria],
                                 "message": "Complétez les références de cette question avant sa correction assistée."})
    for (question, _), criteria in by_label.items():
        overlapping = {key for left, right in combinations(criteria, 2)
                       if right["id"] not in left["incompatible"] and left["id"] not in right["incompatible"]
                       for key in (left["id"], right["id"])}
        if overlapping:
            warnings.append({"code": "duplicate_label", "question": question, "source": "Barème",
                             "criteria": sorted(overlapping),
                             "message": "Des critères portent le même intitulé sans incompatibilité déclarée. "
                                        "Vérifiez qu’ils ne créditent pas deux fois le même élément."})
    return warnings
