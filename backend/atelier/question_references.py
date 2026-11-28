from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .store import dump


QuestionId = Annotated[str, StringConstraints(min_length=1, max_length=180)]
PageId = Annotated[int, Field(strict=True, ge=1)]


class QuestionReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exercise: str = Field(pattern=r"^[\w.-]{1,120}$")
    statement: str = Field(min_length=1, max_length=100_000)
    instructions: str = Field(default="", max_length=20_000)
    reference: str = Field(default="", max_length=100_000)
    variants: str = Field(default="", max_length=20_000)
    dependencies: list[QuestionId] = Field(default_factory=list, max_length=40)
    figure_ids: list[PageId] = Field(default_factory=list, max_length=40)
    difficulty: Literal["repérage", "standard", "approfondissement"] | None = Field(
        default=None, exclude_if=lambda value: value is None)


def validate_question_references(conn, assessment_id, rubric, references, *, linked_files=()):
    if not references:
        return
    questions = {item["question"] for item in rubric}
    if references.keys() - questions:
        raise HTTPException(422, "Une référence désigne une question absente du barème.")
    figures = set()
    for item in references.values():
        targets = set(item["dependencies"])
        linked = set(item["figure_ids"])
        if not item["statement"].strip():
            raise HTTPException(422, "Renseignez l’énoncé de chaque question structurée.")
        if targets - questions or len(targets) != len(item["dependencies"]):
            raise HTTPException(422, "Une dépendance de question est inconnue ou apparaît deux fois.")
        if len(linked) != len(item["figure_ids"]):
            raise HTTPException(422, "Une figure apparaît deux fois dans la question.")
        figures.update(linked)
    dependencies = {
        item["id"]: set(item.get("dependencies", ())).union(
            other["id"] for other in rubric
            if other["question"] in references.get(item["question"], {}).get("dependencies", ()))
        for item in rubric
    }
    while dependencies:
        ready = {key for key, targets in dependencies.items() if not targets.intersection(dependencies)}
        if not ready:
            raise HTTPException(422, "Les dépendances des questions et des critères contiennent un cycle.")
        dependencies = {key: targets for key, targets in dependencies.items() if key not in ready}
    if figures:
        allowed = {row[0] for row in conn.execute("""SELECT p.id FROM source_page p JOIN source_file f ON f.id=p.file_id
            WHERE f.assessment_id=? AND (f.kind IN ('subject','reference') OR
                (f.kind='rubric' AND f.id IN (SELECT value FROM json_each(?))))""",
            (assessment_id, dump(list(linked_files))))}
        if figures - allowed:
            raise HTTPException(422, "Une figure doit être une page du sujet ou du corrigé de cette évaluation.")


def required_questions(assessment, rubric):
    references = assessment.get("question_references", {})
    by_id = {item["id"]: item for item in assessment["rubric"]}
    questions = set()
    visited = set()
    pending = list(rubric)
    while pending:
        item = pending.pop()
        if item["id"] in visited:
            continue
        visited.add(item["id"])
        pending.extend(by_id[key] for key in item.get("dependencies", ()))
        if item["question"] not in questions:
            questions.add(item["question"])
            dependencies = references.get(item["question"], {}).get("dependencies", ())
            pending.extend(other for other in assessment["rubric"] if other["question"] in dependencies)
    return questions
