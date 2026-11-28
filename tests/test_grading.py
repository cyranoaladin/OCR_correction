import pytest
from fastapi import HTTPException


def engine():
    try:
        from atelier import grading
    except ImportError as exc:
        raise AssertionError("Le moteur de notation doit être disponible") from exc
    return grading


def assessment():
    return {"rounding": "0.25", "rubric": [
        {"id": "Q1-A", "question": "Q1", "label": "Signe", "max": "1.5", "step": "0.25"},
        {"id": "Q2-A", "question": "Q2", "label": "Démarche cohérente après erreur propagée",
         "max": "2", "step": "0.25", "dependencies": ["Q1-A"], "rules": "Créditer la suite cohérente"},
        {"id": "Q3-A", "question": "Q3", "label": "Autre méthode équivalente", "max": "1", "step": "0.25"},
    ]}


def test_exact_score_and_genuinely_propagated_error():
    grading = engine()
    copy = {"student_id": 1, "complete": True, "attendance": "present", "regions": [],
            "decisions": {key: {"points": value, "status": "evalue"} for key, value in
                          {"Q1-A": "0.00", "Q2-A": "2.00", "Q3-A": "1.00"}.items()}}
    assert grading.score(assessment(), copy)["grade"] == "13.25"
    copy["decisions"]["Q1-A"]["points"] = None
    assert grading.score(assessment(), copy)["grade"] is None


def test_critical_ambiguity_only_blocks_dependents():
    grading = engine()
    copy = {"regions": [{"id": "R1", "question": "Q1", "issue": "signe", "impact": 2, "validated": False}]}
    assert grading.blocked(assessment(), copy) == {"Q1-A", "Q2-A"}
    copy["regions"][0]["validated"] = True
    assert grading.blocked(assessment(), copy) == set()


@pytest.mark.parametrize("points,region", [("2", None), ("0.12", None), ("0", "absent"), ("1", None)])
def test_reject_invalid_model_points_or_proof(points, region):
    grading = engine()
    with pytest.raises(HTTPException):
        grading.check_proposal(assessment(), {"regions": [], "complete": False},
                              {"criterion_id": "Q1-A", "points": points, "region_id": region, "quote": ""})


def test_explicit_absence_in_complete_present_copy_can_be_proposed_as_zero():
    grading = engine()
    copy = {"regions": [], "complete": True, "attendance": "present", "pagination_gaps": []}
    proposal = {"criterion_id": "Q1-A", "points": "0", "region_id": None, "quote": None,
                "observation": "Aucune réponse à Q1 sur la copie complète."}
    assert grading.check_proposal(assessment(), copy, proposal)["points"] == "0"
    for incomplete in ({**copy, "complete": False}, {**copy, "attendance": "absent"}):
        with pytest.raises(HTTPException):
            grading.check_proposal(assessment(), incomplete, proposal)
