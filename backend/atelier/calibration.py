from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .assessment_routes import rubric_impact, update_rubric
from .copies import get_assessment, get_copy, page_records
from .grading import RubricInput, criterion
from .store import all_rows, audit, require_version

router = APIRouter()


class CalibrationInput(BaseModel):
    version: int
    criterion_id: str
    copy_ids: list[int] = Field(min_length=3, max_length=5)
    rule: str = Field(min_length=1, max_length=1200)
    reason: str = Field(min_length=1, max_length=3000)


def calibration_plan(conn, identifier, payload):
    assessment = get_assessment(conn, identifier)
    require_version(assessment, payload.version)
    if len(set(payload.copy_ids)) != len(payload.copy_ids):
        raise HTTPException(422, "Sélectionnez trois à cinq copies différentes.")
    for copy_id in payload.copy_ids:
        copy = get_copy(conn, copy_id)
        if copy["assessment_id"] != identifier or not page_records(conn, copy_id):
            raise HTTPException(422, "Choisissez des copies numérisées de cette évaluation.")
    rule = payload.rule.strip()
    if not rule or not payload.reason.strip():
        raise HTTPException(422, "Renseignez la règle et le motif de calibration.")
    item = criterion(assessment, payload.criterion_id)
    prior = item["rules"].strip()
    if rule in prior.splitlines():
        raise HTTPException(422, "Cette règle figure déjà dans le barème.")
    new_rules = "\n".join(filter(None, (prior, rule)))
    if len(new_rules) > 5000:
        raise HTTPException(422, "Raccourcissez les règles existantes dans l’éditeur avant d’en ajouter.")
    grid = [{**entry, "rules": new_rules} if entry["id"] == item["id"] else entry for entry in assessment["rubric"]]
    return assessment, RubricInput(version=payload.version, subject=assessment["subject"], reference=assessment["reference"],
                                   rounding=assessment["rounding"], rubric=grid)


@router.post("/assessments/{identifier}/calibration/preview")
def preview(request: Request, identifier: int, payload: CalibrationInput):
    with request.app.state.store.transaction() as conn:
        assessment, rubric = calibration_plan(conn, identifier, payload)
        _, criteria, _ = rubric_impact(conn, assessment, rubric)
        copies = all_rows(conn, "SELECT id,final_id FROM submission WHERE assessment_id=? ORDER BY id", (identifier,))
    return {"criteria": criteria, "copies": copies, "participants": payload.copy_ids, "rule": payload.rule}


@router.post("/assessments/{identifier}/calibration")
def apply(request: Request, identifier: int, payload: CalibrationInput):
    with request.app.state.store.transaction(write=True) as conn:
        _, rubric = calibration_plan(conn, identifier, payload)
        result = update_rubric(conn, identifier, rubric)
        audit(conn, "calibration de barème", identifier,
              {"version": result["version"], "participants": payload.copy_ids, "criterion_id": payload.criterion_id,
               "reason": payload.reason})
        return result
