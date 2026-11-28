from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .copies import current, get_assessment
from .grading import IDENTIFIER, criterion, decimal
from .store import audit, dump, load, require_version

router = APIRouter()


class Activity(BaseModel):
    id: str = Field(pattern=IDENTIFIER)
    criterion_id: str = Field(pattern=IDENTIFIER)
    title: str = Field(min_length=1, max_length=180)
    instructions: str = Field(min_length=1, max_length=3000)
    solution: str = Field(min_length=1, max_length=4000)
    validated: bool = False


class Bank(BaseModel):
    version: int = Field(ge=1)
    activities: list[Activity] = Field(max_length=80)


def bank(conn, assessment_id):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (f"remediation:{assessment_id}",)).fetchone()
    return load(row["value"]) if row else {"version": 1, "activities": []}


@router.get("/assessments/{identifier}/remediation")
def get_bank(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        get_assessment(conn, identifier)
        return bank(conn, identifier)


@router.put("/assessments/{identifier}/remediation")
def save_bank(request: Request, identifier: int, payload: Bank):
    with request.app.state.store.transaction(write=True) as conn:
        assessment = get_assessment(conn, identifier)
        require_version(bank(conn, identifier), payload.version)
        if len({activity.id for activity in payload.activities}) != len(payload.activities):
            raise HTTPException(422, "Un identifiant d’activité est répété.")
        for activity in payload.activities:
            criterion(assessment, activity.criterion_id)
            if not all(value.strip() for value in (activity.title, activity.instructions, activity.solution)):
                raise HTTPException(422, "Renseignez le titre, la consigne et la solution.")
        result = {"version": payload.version + 1, "activities": [activity.model_dump() for activity in payload.activities]}
        conn.execute("""INSERT INTO settings(key,value) VALUES (?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (f"remediation:{identifier}", dump(result)))
        audit(conn, "banque d’activités", identifier, {"version": result["version"]})
        return result


@router.get("/copies/{identifier}/remediation")
def suggestions(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        view = current(conn, identifier, history=False)
        assessment, copy = view["assessment"], view["copy"]
        activities = bank(conn, assessment["id"])["activities"]
    priorities = set()
    for item in assessment["rubric"]:
        decision = copy["decisions"].get(item["id"], {})
        if (decision.get("status") == "evalue" and decision.get("points") is not None
                and item["id"] not in copy["score"]["blocked"]
                and decimal(decision["points"]) < decimal(item["max"])):
            priorities.add(item["id"])
    return {"activities": [item for item in activities if item["validated"] and item["criterion_id"] in priorities][:3]}
