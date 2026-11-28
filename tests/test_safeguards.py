import pytest
from fastapi import HTTPException

from atelier.grading import Region, blocked, corroborate


def test_contradiction_survives_typing_and_blocks_current_reading():
    region = Region.model_validate({"id": "R1", "page_id": 1, "box": [0, 0, 1, 1], "text": "x − 2",
                                    "question": "Q1", "validated": True, "contradiction": True}).model_dump()
    rubric = {"rubric": [{"id": "C1", "question": "Q1"}]}
    assert region["text"] == "x − 2"
    assert blocked(rubric, {"regions": [region]}) == {"C1"}


def test_absence_not_assessed_when_question_has_a_visible_region():
    item = {"id": "C1", "question": "Q1"}
    region = {"id": "R1", "question": "Q1", "validated": True, "text": "Une tentative", "kind": "text"}
    with pytest.raises(HTTPException):
        corroborate({"regions": [region], "complete": True}, item, "0", None, motive="Absence de réponse")
