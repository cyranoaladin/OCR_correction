import pytest

from atelier.grading import check_proposal, score


@pytest.mark.parametrize("case,rows", [
    ("REC-10", [("M", "x² = 9 donc abs(x) = 3", "1"), ("R", "x = −3 ou x = 3", "1")]),
    ("REC-11", [("M", "f′(x) = 2x − 4", "0"), ("R", "négatif pour x < 2 et positif pour x > 2", "1")]),
    ("REC-12", [("M", "donc x = 9 ou x = −9", "0"), ("R", "Les solutions sont −3 et 3", "1")]),
    ("REC-14A", [("F", "l’adresse numérique qui correspond au nom du site", "1")]),
    ("REC-14B", [("F", "DNS et IP sont des navigateurs", "0")]),
])
def test_disciplinary_evidence_and_manual_points_remain_separate(case, rows):
    """Vérifie le contrat local avec une décision humaine de référence, sans simuler un jugement du modèle."""
    rubric = [{"id": key, "question": "Q1", "max": "1", "step": "0.25"} for key, _, _ in rows]
    assessment = {"rubric": rubric, "rounding": "0.25"}
    copy = {"complete": True, "attendance": "present", "student_id": 1,
            "regions": [{"id": f"R{key}", "question": "Q1", "criterion_ids": [key], "text": text,
                         "validated": True} for key, text, _ in rows], "decisions": {}}
    for key, text, points in rows:
        proposal = {"criterion_id": key, "points": points, "region_id": f"R{key}", "quote": text,
                    "observation": "Ce fragment est à examiner selon le critère."}
        assert check_proposal(assessment, copy, proposal)["points"] == points
        assert copy["decisions"].get(key) is None
        copy["decisions"][key] = {"points": points, "status": "evalue"}
    assert score(assessment, copy)["total"] == str(sum(int(points) for _, _, points in rows))
