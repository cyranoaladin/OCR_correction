from collections import defaultdict
from decimal import Decimal
import re
from statistics import median, pstdev

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .assessment_routes import assessment_snapshots, download
from .feedback import PROTECTED_CONTEXT
from .grading import IDENTIFIER, blocked
from .store import all_rows, dump, load, one

router = APIRouter()


def anonymous_metadata(conn, workspace_id):
    identifiers = {term for row in conn.execute("SELECT nom,prenom,student_id FROM student WHERE workspace_id=?", (workspace_id,))
                   for term in row if term and term.strip()}
    names = "|".join(re.escape(term) for term in sorted(identifiers, key=len, reverse=True))
    pattern = re.compile(rf"(?<!\w)(?:{names})(?!\w)", re.IGNORECASE) if names else None

    def clean(value):
        words = value.replace("_", " ")
        if PROTECTED_CONTEXT.search(words) or "@" in value:
            return "[masqué]"
        if pattern and pattern.search(words):
            return "[masqué]"
        return value

    return clean


def observations(snapshots):
    for snapshot in snapshots:
        assessment = snapshot["assessment"]
        copy = snapshot["copy"]
        regions = {item["id"]: item for item in copy.get("regions", [])}
        references = assessment.get("question_references", {})
        for item in assessment["rubric"]:
            decision = copy["decisions"].get(item["id"], {})
            if decision.get("status") != "evalue" or decision.get("stale") or decision.get("points") is None:
                continue
            region = regions.get(decision.get("region_id"))
            proof = ({key: region.get(key) for key in ("id", "page_id", "box", "text")}
                     if region and region.get("validated") and not region.get("crossed_out") else None)
            oral = copy.get("oral_evidence", {}).get(item["id"])
            if oral and oral["version"] == decision.get("oral_evidence_version"):
                proof = {"kind": "oral", "text": oral["response"], "date": oral["observed_on"], "version": oral["version"]}
            yield {"snapshot_id": snapshot["id"], "copy_id": copy["id"], "assessment_id": assessment["id"],
                   "title": assessment["title"], "date": assessment["date"], "profile": assessment["profile"],
                   "variant": assessment["variant"], "assessment_version": assessment["version"],
                   "difficulty": references.get(item["question"], {}).get("difficulty"), "proof": proof,
                   "criterion_id": item["id"], "question": item["question"], "skill": item["skill"],
                   **({"objective_id": item["objective_id"]} if item.get("objective_id") else {}),
                   "label": item["label"], "points": decision["points"], "max": item["max"],
                   "motive": decision["motive"], "region_id": decision["region_id"],
                   "error_kind": decision.get("error_kind")}


def points_summary(items):
    points = sum((Decimal(item["points"]) for item in items), Decimal(0))
    maximum = sum((Decimal(item["max"]) for item in items), Decimal(0))
    fraction = format((100 * points / maximum).quantize(Decimal("0.01")), "f") if maximum else None
    return {"count": len(items), "total": format(points, "f"), "maximum": format(maximum, "f"), "rate": fraction}


def class_details(evidence):
    by_skill, by_copy_question, by_criterion = defaultdict(list), defaultdict(list), defaultdict(list)
    for item in evidence:
        if item["skill"]:
            by_skill[item["skill"], item["question"]].append(item)
        by_copy_question[item["copy_id"], item["question"]].append(item)
        if item["proof"] and Decimal(item["points"]) < Decimal(item["max"]):
            by_criterion[item["criterion_id"]].append(item)
    skill_matrix = [{"skill": skill, "question": question, **points_summary(items)}
                    for (skill, question), items in sorted(by_skill.items())]
    gaps = [{"criterion_id": key, "question": items[0]["question"], "label": items[0]["label"], "count": len(items)}
            for key, items in by_criterion.items() if len({item["copy_id"] for item in items}) >= 2]
    gaps.sort(key=lambda item: (-item["count"], item["criterion_id"]))
    shares = defaultdict(list)
    for (_, question), items in by_copy_question.items():
        earned = sum(Decimal(item["points"]) for item in items)
        available = sum(Decimal(item["max"]) for item in items)
        if available:
            shares[question].append(100 * earned / available)
    ranked = [{"question": question, "count": len(values),
               "spread": format((max(values) - min(values)).quantize(Decimal("0.01")), "f")}
              for question, values in shares.items() if len(values) >= 2 and min(values) != max(values)]
    ranked.sort(key=lambda item: (-Decimal(item["spread"]), item["question"]))
    plan = [{**row, "action": f"Reprendre {row['question']} avec une nouvelle production pour le critère « "
                             f"{row['label']} », puis la comparer au corrigé."} for row in gaps[:3]]
    return {"skill_matrix": skill_matrix, "recurring_gaps": gaps,
            "differentiating_questions": ranked, "class_review_plan": plan}


@router.get("/assessments/{identifier}/report")
def assessment_report(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        return class_report(conn, identifier)


def class_report(conn, identifier):
    assessment, snapshots = assessment_snapshots(conn, identifier)
    enrollments = all_rows(conn, """SELECT r.student_id,r.attendance,
        (SELECT data FROM submission s WHERE s.assessment_id=r.assessment_id AND s.student_id=r.student_id
         ORDER BY s.attempt DESC,s.id DESC LIMIT 1) AS latest FROM roster r WHERE r.assessment_id=?""", (identifier,))
    grades = [Decimal(snapshot["score"]["grade"]) for snapshot in snapshots]
    enrolled = {snapshot["student"]["id"] for snapshot in snapshots}
    exclusions = defaultdict(int)
    for row in enrollments:
        if row["student_id"] in enrolled:
            continue
        reason = row["attendance"]
        if reason == "present":
            reason = ("not_imported" if not row["latest"] else "incomplete" if not load(row["latest"])["complete"]
                      else "not_finalized")
        exclusions[reason] += 1
    by_question = defaultdict(list)
    evidence = list(observations(snapshots))
    for item in evidence:
        by_question[item["question"]].append(item)
    count = len(grades)
    average = str((sum(grades) / count).quantize(Decimal("0.01"))) if count else None
    return {"assessment": assessment, "count": count, "registered": len(enrollments), "average": average, "mean": average,
            "median": str(median(grades)) if grades else None,
            "dispersion": str(pstdev(grades).quantize(Decimal("0.01"))) if grades else None,
            "exclusions": dict(exclusions), "questions": {key: points_summary(items) for key, items in by_question.items()},
            "rows": [{"snapshot_id": snapshot["id"], "copy_id": snapshot["copy"]["id"],
                      "score": snapshot["score"]} for snapshot in snapshots],
            "observations": [{key: value for key, value in item.items()
                              if key not in {"motive", "copy_id", "region_id", "snapshot_id", "proof"}} for item in evidence],
            **class_details(evidence)}


@router.get("/assessments/{identifier}/report/class-export")
def class_export(request: Request, identifier: int):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "Ouvrez le bilan depuis l’Atelier local.")
    with request.app.state.store.transaction() as conn:
        report = class_report(conn, identifier)
        workspace = one(conn, "SELECT workspace_id FROM school_group WHERE id=?", (report["assessment"]["group_id"],))
        clean = anonymous_metadata(conn, workspace["workspace_id"])
    aggregate_keys = ("registered", "count", "average", "median", "dispersion", "exclusions", "questions",
                      "skill_matrix", "recurring_gaps", "differentiating_questions", "class_review_plan")
    public = {"evaluation": identifier, "version": report["assessment"]["version"],
              "variant": clean(report["assessment"]["variant"]), **{key: report[key] for key in aggregate_keys}}
    questions = {key: key if clean(key) == key else f"Question masquée {index}"
                 for index, key in enumerate(public["questions"], start=1)}
    criterion_ids = {item["id"]: item["id"] if clean(item["id"]) == item["id"] else f"Critère masqué {index}"
                     for index, item in enumerate(report["assessment"]["rubric"], start=1)}
    public["questions"] = {questions[key]: sample for key, sample in public["questions"].items()}
    for key in ("skill_matrix", "recurring_gaps", "class_review_plan", "differentiating_questions"):
        for item in public[key]:
            item["question"] = questions[item["question"]]
            if "criterion_id" in item:
                item["criterion_id"] = criterion_ids.get(item["criterion_id"], clean(item["criterion_id"]))
            for field in ("skill", "label", "action"):
                if field in item:
                    item[field] = clean(item[field])
    return download(dump(public), "application/json", f"bilan-classe-{identifier}.json")


class CriterionPair(BaseModel):
    left: str = Field(pattern=IDENTIFIER)
    right: str = Field(pattern=IDENTIFIER)


class VariantComparison(BaseModel):
    other_assessment_id: int = Field(ge=1)
    criteria: list[CriterionPair] = Field(min_length=1, max_length=200)


@router.post("/assessments/{identifier}/compare-variants")
def compare_variants(request: Request, identifier: int, payload: VariantComparison):
    with request.app.state.store.transaction() as conn:
        left, left_snapshots = assessment_snapshots(conn, identifier)
        right, right_snapshots = assessment_snapshots(conn, payload.other_assessment_id)
    if (left["group_id"], left["profile"]) != (right["group_id"], right["profile"]) or left["variant"] == right["variant"]:
        raise HTTPException(422, "Choisissez deux variantes distinctes du même groupe et du même profil.")
    ids_left, ids_right = ({item["id"] for item in assessment["rubric"]} for assessment in (left, right))
    mapped_left, mapped_right = {item.left for item in payload.criteria}, {item.right for item in payload.criteria}
    if (mapped_left - ids_left or mapped_right - ids_right
            or len(mapped_left) != len(payload.criteria) or len(mapped_right) != len(payload.criteria)):
        raise HTTPException(422, "Utilisez une correspondance explicite, sans critère inconnu ni répété.")
    groups_left, groups_right = defaultdict(list), defaultdict(list)
    for group, snapshots in ((groups_left, left_snapshots), (groups_right, right_snapshots)):
        for item in observations(snapshots):
            group[item["criterion_id"]].append(item)
    return {"left_variant": left["variant"], "right_variant": right["variant"], "criteria": [
        {"left_id": item.left, "right_id": item.right, "left": points_summary(groups_left[item.left]),
         "right": points_summary(groups_right[item.right])} for item in payload.criteria]}


def skill_summary(records, evidence, snapshots):
    observed = {(item["assessment_id"], item["criterion_id"]): item for item in evidence}
    skills = {}
    def for_skill(skill):
        return skills.setdefault(skill, {"skill": skill, "count": 0, "successes": 0,
                                          "not_evaluated": 0, "not_observable": 0})
    for record in records:
        assessment_id = record["assessment_id"]
        snapshot = snapshots.get(assessment_id)
        if snapshot:
            rubric, draft = snapshot["assessment"]["rubric"], snapshot["copy"]
        else:
            rubric = load(record["rubric"])
            draft = load(record["draft"]) if record["draft"] else None
        reviewable = record["attendance"] == "present" and draft is not None and draft["complete"]
        references = load(record["question_references"]) if record.get("question_references") else {}
        waiting = blocked({"rubric": rubric, "question_references": references}, draft) if reviewable and snapshot is None else set()
        for skill in record.get("not_solicited_skills", []):
            summary = for_skill(skill)
            summary["not_solicited"] = summary.get("not_solicited", 0) + 1
        for criterion in rubric:
            skill = criterion.get("skill")
            if not skill:
                continue
            summary = for_skill(skill)
            item = observed.get((assessment_id, criterion["id"]))
            if item:
                summary["count"] += 1
                summary["successes"] += Decimal(item["points"]) == Decimal(item["max"])
            elif not reviewable or criterion["id"] in waiting:
                summary["not_observable"] += 1
            else:
                summary["not_evaluated"] += 1
    for summary in skills.values():
        count = summary["count"]
        if count:
            summary["state"] = "maîtrisé" if count >= 2 and count == summary["successes"] else "en cours"
        elif summary["not_observable"] or summary["not_evaluated"]:
            summary["state"] = "non évalué" if summary["not_evaluated"] else "non observable"
        else:
            summary["state"] = "non sollicité"
    return list(skills.values())


def interview_details(evidence):
    ordered = sorted(evidence, key=lambda item: (item["date"], item["assessment_id"]), reverse=True)
    successes, gaps = [], defaultdict(list)
    contextual = defaultdict(list)
    for item in ordered:
        full = Decimal(item["points"]) == Decimal(item["max"])
        if full and item["proof"]:
            successes.append(item)
        if item["skill"] and item["proof"]:
            group = (item["skill"], item.get("objective_id"), item.get("profile"), item.get("variant"))
            contextual[*group, item.get("difficulty")].append(item)
            if not full:
                gaps[*group, item.get("error_kind")].append(item)
    recurring = [{"skill": skill, "error_kind": key, "observations": items}
                 for (skill, _, _, _, key), items in gaps.items() if len({item["assessment_id"] for item in items}) >= 2]
    contrasts = []
    for (skill, _, _, _, difficulty), items in contextual.items():
        full = next((item for item in items if Decimal(item["points"]) == Decimal(item["max"])), None)
        if not full:
            continue
        partial = next((item for item in items if item["assessment_id"] != full["assessment_id"]
                        and Decimal(item["points"]) < Decimal(item["max"])), None)
        if partial:
            contrasts.append({"skill": skill, "difficulty": difficulty, "observations": [full, partial]})
    plan = []
    for item in recurring[:3]:
        by_assessment = {}
        for observation in item["observations"]:
            by_assessment.setdefault(observation["assessment_id"], observation)
        plan.append({"skill": item["skill"], "error_kind": item["error_kind"],
                     "observations": list(by_assessment.values())[:2],
                     "action": f"Reprendre « {item['skill']} » sur les deux copies indiquées, comparer les démarches "
                               "aux décisions retenues puis refaire la tâche avec le barème."})
    return {"recent_successes": successes[:3], "recurring_gaps": recurring, "contrasts": contrasts, "review_plan": plan}


@router.get("/students/{identifier}/history")
def student_history(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        return student_report(conn, identifier)


def student_report(conn, identifier):
    student = one(conn, "SELECT * FROM student WHERE id=?", (identifier,))
    records = all_rows(conn, """SELECT r.assessment_id,r.attendance,a.title,a.date,a.profile,a.rubric,a.variant,
        a.version AS evaluation_version, r.condition_version,
        json_extract(ar.data,'$.question_references') AS question_references,
        submission.data AS draft, submission.attempt AS latest_attempt
        FROM roster r JOIN assessment a ON a.id=r.assessment_id
        LEFT JOIN assessment_revision ar ON ar.assessment_id=a.id AND ar.version=a.version
        LEFT JOIN submission ON submission.id=(
            SELECT d.id FROM submission d WHERE d.assessment_id=r.assessment_id AND d.student_id=r.student_id
            ORDER BY d.attempt DESC,d.id DESC LIMIT 1)
        WHERE r.student_id=? ORDER BY a.date,a.id""", (identifier,))
    snapshots = [load(row["data"]) for row in all_rows(conn, """SELECT p.data FROM snapshot p
        JOIN submission s ON s.final_id=p.id JOIN assessment a ON a.id=s.assessment_id
        JOIN roster r ON r.assessment_id=s.assessment_id AND r.student_id=s.student_id
        WHERE s.student_id=? AND r.attendance='present' AND s.attempt=(SELECT max(t.attempt) FROM submission t
                WHERE t.assessment_id=s.assessment_id AND t.student_id=s.student_id AND t.final_id IS NOT NULL)
        ORDER BY a.date,a.id,s.attempt""", (identifier,))]
    current_snapshots = {item["assessment"]["id"]: item for item in snapshots}
    for record in records:
        snapshot = current_snapshots.get(record["assessment_id"])
        variant_conditions(conn, identifier, record, snapshot)
        record["has_newer_attempt"] = bool(snapshot and record["latest_attempt"] > snapshot["copy"]["attempt"])
    grades = {key: item["score"]["grade"] for key, item in current_snapshots.items()}
    evidence = list(observations(snapshots))
    return {"student": student, "evaluations": [
                {**{key: value for key, value in item.items()
                    if key not in {"rubric", "draft", "question_references", "not_solicited_skills"}},
                 "grade": grades.get(item["assessment_id"])} for item in records],
            "history": [{"assessment": item["assessment"], "score": item["score"], "copy_id": item["copy"]["id"],
                         "snapshot_id": item["id"]} for item in snapshots],
            "observations": evidence, "skills": skill_summary(records, evidence, current_snapshots),
            "interview": interview_details(evidence),
            "rule": ("Chaque occasion correspond à un critère du barème. Maîtrisé après au moins deux "
                     "observations validées, avec tous les points sur chacune. "
                     "Un critère neutralisé ou sur une copie complète sans résultat validé est non évalué. "
                     "Une absence, une copie incomplète ou une lecture bloquante rend le critère non observable. "
                     "Les questions retirées d’une variante adaptée indiquent les compétences non sollicitées. "
                     "Ces occasions restent hors des résultats observés.")}


def variant_conditions(conn, student_id, record, snapshot):
    if snapshot and not snapshot.get("pap_application_version"):
        return
    version = snapshot["pap_application_version"] if snapshot else None
    row = conn.execute("""SELECT data FROM pap_application
        WHERE student_id=? AND assessment_id=? AND (? IS NULL OR version=?)
        ORDER BY version DESC LIMIT 1""", (student_id, record["assessment_id"], version, version)).fetchone()
    application = load(row["data"]) if row else {}
    base = application.get("base")
    if not base:
        return
    record["adaptation"] = {"variant": application["variant"], "reference_variant": base["variant"],
                            "questions_not_asked": base["questions"]}
    reference = conn.execute("SELECT data FROM assessment_revision WHERE assessment_id=? AND version=?",
                             (base["id"], base["version"])).fetchone()
    if reference:
        record["not_solicited_skills"] = sorted({item["skill"] for item in load(reference["data"])["rubric"]
                                                if item["question"] in base["questions"] and item.get("skill")})
