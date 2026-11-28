"""Teacher-confirmed PAP sources, measures and applications to an assessment."""

from datetime import date
import hashlib
import hmac
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .grading import IDENTIFIER, dependent, valid_box
from .store import all_rows, dump, load, now, one, require_version


DocumentKind = Literal["pap", "former_pap", "review_note", "administrative", "exam_decision"]
Category = Literal["time_extension", "equipment", "support", "spelling", "withdrawn_question", "oral", "other"]
Level = Literal["seconde", "premiere", "terminale", "outside_columns"]
SOURCE_COLUMNS = """id AS internal_id,reference AS id,workspace_id,candidate_id,student_id,kind,digest,name,
                    provenance,document_date,review_date,replaces_id,version,reading_confirmed,author,reviewed_at,created_at"""
PROFILE_SCOPE = {
    "Première EDS mathématiques": ("premiere", "mathematiques"),
    "Terminale EDS mathématiques": ("terminale", "mathematiques"),
    "Terminale mathématiques expertes": ("terminale", "mathematiques"),
    "Première EDS NSI": ("premiere", "nsi"),
    "Seconde SNT": ("seconde", "snt"),
}
SPELLING_RULE = ("Exclure uniquement l’orthographe de la langue naturelle de ce critère. "
                 "Évaluer les signes mathématiques, la syntaxe, les identifiants et l’indentation selon le barème.")


class RestrictedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SourceReview(RestrictedModel):
    version: int = Field(ge=1)
    student_id: int | None = Field(default=None, ge=1)
    identity_confirmed: bool = False
    reading_confirmed: bool = False
    previous_document: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")

    @model_validator(mode="after")
    def check_review(self):
        if self.identity_confirmed and self.student_id is None:
            raise ValueError("Sélectionnez l’élève dont l’identité a été contrôlée.")
        if (self.reading_confirmed or self.previous_document) and not self.identity_confirmed:
            raise ValueError("Confirmez d’abord l’identité.")
        return self


class Measure(RestrictedModel):
    source_version: int = Field(ge=1)
    state: Literal["proposed", "confirmed", "to_review", "replaced"] = "proposed"
    category: Category
    wording: str = Field(min_length=1, max_length=1500)
    condition: str = Field(default="", max_length=1000)
    page: int = Field(ge=1)
    box: list[float] = Field(min_length=4, max_length=4)
    case: Literal["checked", "unchecked", "crossed_out", "ambiguous", "added"]
    column: Level
    column_confirmed: bool = False
    discipline: Literal["all", "mathematiques", "nsi", "snt"]
    situation: Literal["classroom", "official_exam"]
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("box")
    @classmethod
    def check_box(cls, value):
        if not valid_box(value):
            raise ValueError("Le repère doit se trouver dans la page source.")
        return value

    @model_validator(mode="after")
    def check_measure(self):
        if self.state == "confirmed" and (self.case not in {"checked", "added"} or not self.column_confirmed):
            raise ValueError("Une case clairement cochée ou une mention ajoutée et sa colonne doivent être confirmées.")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("La période indiquée dans la pièce doit être revue.")
        return self


class MeasureRevision(Measure):
    version: int = Field(ge=1)


class ApplicationItem(RestrictedModel):
    measure_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    measure_version: int = Field(ge=1)
    actual: Literal["applied", "not_applied", "unknown"]
    criterion_id: str | None = Field(default=None, pattern=IDENTIFIER)
    question: str | None = Field(default=None, min_length=1, max_length=180)
    arbitration: str = Field(default="", max_length=1000)


class Application(RestrictedModel):
    version: int = Field(ge=0)
    status: Literal["no_applicable", "confirmed"]
    variant: str = Field(min_length=1, max_length=30)
    situation: Literal["classroom", "official_exam"] = "classroom"
    items: list[ApplicationItem] = Field(default_factory=list, max_length=40)
    base_assessment_id: int | None = Field(default=None, ge=1)
    reason: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def check_application(self):
        if (self.status == "confirmed") != bool(self.items):
            raise ValueError("Listez les mesures prévues ou confirmez l’absence de mesure applicable.")
        if self.status == "no_applicable" and not self.reason:
            raise ValueError("Précisez pourquoi aucune mesure ne s’applique.")
        if len({item.measure_id for item in self.items}) != len(self.items):
            raise ValueError("Une mesure ne peut être renseignée qu’une fois.")
        return self


class ConfirmedApplication(Application):
    token: str = Field(pattern=r"^[0-9a-f]{64}$")


def student_in_workspace(conn, workspace_id, student_id):
    return one(conn, "SELECT id FROM student WHERE workspace_id=? AND id=?", (workspace_id, student_id),
               "Élève absent de l’espace de travail.")


def source_by_reference(conn, workspace_id, reference):
    return one(conn, f"SELECT {SOURCE_COLUMNS} FROM pap_document WHERE workspace_id=? AND reference=?",
               (workspace_id, reference), "Document introuvable dans cet espace.")


def public_source(conn, row):
    metadata = {key: value for key, value in row.items() if key not in {"internal_id", "replaces_id"}}
    metadata["association"] = "confirmed" if row["student_id"] else "uncertain"
    metadata["reading_confirmed"] = bool(row["reading_confirmed"])
    metadata["pages"] = all_rows(conn, "SELECT number,width,height FROM pap_page WHERE document_id=? ORDER BY number",
                                 (row["internal_id"],))
    if row["replaces_id"]:
        previous = conn.execute("SELECT reference FROM pap_document WHERE id=?", (row["replaces_id"],)).fetchone()
        metadata["previous_document"] = previous["reference"] if previous else None
    return metadata


def basic_source_status(sources, measures):
    if not sources:
        return "document_not_provided"
    if any(not source["student_id"] for source in sources):
        return "association_uncertain"
    if any(not source["reading_confirmed"] for source in sources):
        return "document_to_read"
    if not any(item["state"] == "confirmed" for item in measures):
        return "measure_to_confirm"
    return "measure_confirmed"


def sources_for(conn, workspace_id, student_id):
    return all_rows(conn, f"""SELECT {SOURCE_COLUMNS} FROM pap_document
        WHERE workspace_id=? AND (student_id=? OR (student_id IS NULL AND candidate_id=?))
        ORDER BY id DESC""", (workspace_id, student_id, student_id))


def measures_for(conn, workspace_id, student_id):
    rows = all_rows(conn, """SELECT m.reference AS id,m.version,d.reference AS source,d.kind,m.data,
                                    m.author,m.created_at,d.id AS source_id
        FROM pap_measure m JOIN pap_document d ON d.id=m.document_id
        WHERE d.workspace_id=? AND d.student_id=? AND m.version=(
            SELECT max(other.version) FROM pap_measure other WHERE other.reference=m.reference)
        ORDER BY m.reference""", (workspace_id, student_id))
    return [decode_measure(row) for row in rows]


def decode_measure(row):
    data = load(row.pop("data"))
    return {**row, **data}


def measure_history(conn, source_id):
    rows = all_rows(conn, """SELECT reference AS id,version,data,author,created_at FROM pap_measure
                          WHERE document_id=? ORDER BY reference,version DESC""", (source_id,))
    return [decode_measure(row) for row in rows]


def revise_source(conn, workspace_id, reference, payload, author):
    source = source_by_reference(conn, workspace_id, reference)
    require_version(source, payload.version)
    if payload.student_id is not None:
        student_in_workspace(conn, workspace_id, payload.student_id)
    student_id = payload.student_id if payload.identity_confirmed else None
    reassigned = source["student_id"] is not None and source["student_id"] != student_id
    if reassigned:
        used = conn.execute("""SELECT 1 FROM pap_application, json_each(data,'$.items') AS item
            WHERE student_id=? AND json_extract(item.value,'$.source')=? LIMIT 1""",
                            (source["student_id"], reference)).fetchone()
        if used:
            raise HTTPException(409, "Une application historique cite cette source. L’association nécessite un arbitrage conservant cette provenance.")
    if source["reading_confirmed"] and not payload.reading_confirmed and not reassigned:
        if conn.execute("SELECT 1 FROM pap_measure WHERE document_id=? LIMIT 1", (source["internal_id"],)).fetchone():
            raise HTTPException(409, "Révisez les versions des mesures avant de rouvrir la lecture de cette source.")
    replaces_id = None if reassigned else source["replaces_id"]
    if payload.previous_document is not None:
        previous = source_by_reference(conn, workspace_id, payload.previous_document)
        if previous["id"] == reference or previous["student_id"] != student_id or previous["kind"] != source["kind"]:
            raise HTTPException(422, "La version précédente doit être un autre document du même élève et du même type.")
        cursor = previous["replaces_id"]
        while cursor is not None:
            if cursor == source["internal_id"]:
                raise HTTPException(422, "Les versions du document ne peuvent pas former une boucle.")
            cursor = conn.execute("SELECT replaces_id FROM pap_document WHERE id=?", (cursor,)).fetchone()["replaces_id"]
        replaces_id = previous["internal_id"]
    conn.execute("""UPDATE pap_document SET candidate_id=?,student_id=?,reading_confirmed=?,replaces_id=?,
                    author=?,reviewed_at=?,version=version+1 WHERE id=?""",
                 (payload.student_id, student_id, payload.reading_confirmed, replaces_id, author, now(), source["internal_id"]))
    if reassigned:
        reopen_measures(conn, source, author)
    return public_source(conn, source_by_reference(conn, workspace_id, reference))


def reopen_measures(conn, source, author):
    newest = all_rows(conn, """SELECT m.reference,m.version,m.data FROM pap_measure m
        WHERE m.document_id=? AND m.version=(SELECT max(other.version) FROM pap_measure other
                                            WHERE other.reference=m.reference)""", (source["internal_id"],))
    for item in newest:
        data = {**load(item["data"]), "state": "to_review", "source_version": source["version"] + 1}
        conn.execute("INSERT INTO pap_measure(reference,version,document_id,data,author,created_at) VALUES(?,?,?,?,?,?)", (
            item["reference"], item["version"] + 1, source["internal_id"], dump(data), author, now(),
        ))


def revise_measure(conn, source, payload, author, reference=None):
    require_version(source, payload.source_version)
    if source["student_id"] is None or not source["reading_confirmed"]:
        raise HTTPException(409, "Confirmez l’identité et la lecture de la source avant d’enregistrer une mesure.")
    if not conn.execute("SELECT 1 FROM pap_page WHERE document_id=? AND number=?",
                        (source["internal_id"], payload.page)).fetchone():
        raise HTTPException(422, "Le repère désigne une page absente de la source.")
    if payload.state == "confirmed" and (
        source["kind"] not in {"pap", "exam_decision"} or
        (source["kind"] == "exam_decision") != (payload.situation == "official_exam")
    ):
        raise HTTPException(422, "Cette pièce ne justifie pas une mesure confirmée dans cette situation.")
    version = 1
    if reference is not None:
        previous = one(conn, """SELECT version FROM pap_measure WHERE document_id=? AND reference=?
                               ORDER BY version DESC LIMIT 1""", (source["internal_id"], reference))
        require_version(previous, payload.version)
        version = payload.version + 1
    else:
        reference = uuid4().hex
    data = payload.model_dump(mode="json", exclude={"version"})
    stamp = now()
    return one(conn, """INSERT INTO pap_measure(reference,version,document_id,data,author,created_at)
                       VALUES(?,?,?,?,?,?) RETURNING id""",
               (reference, version, source["internal_id"], dump(data), author, stamp))["id"]


def latest_application(conn, assessment_id, student_id):
    row = conn.execute("""SELECT version,data,author,created_at FROM pap_application
                          WHERE assessment_id=? AND student_id=? ORDER BY version DESC LIMIT 1""",
                       (assessment_id, student_id)).fetchone()
    if row is None:
        return {"version": 0, "rules": [], "items": []}
    row = dict(row)
    data = load(row.pop("data"))
    return {**row, **data}


def scope(conn, workspace_id, assessment_id, student_id):
    from .copies import get_assessment

    one(conn, """SELECT a.id FROM assessment a JOIN school_group g ON a.group_id=g.id
        JOIN roster r ON r.assessment_id=a.id JOIN student s ON s.id=r.student_id
        WHERE a.id=? AND g.workspace_id=? AND s.workspace_id=? AND r.student_id=?""",
        (assessment_id, workspace_id, workspace_id, student_id), "Élève absent de cette évaluation dans l’espace de travail.")
    return get_assessment(conn, assessment_id)


def measure_applicable(measure, assessment, situation):
    level, discipline = PROFILE_SCOPE.get(assessment["profile"], (None, None))
    value = assessment["date"]
    return (measure["state"] == "confirmed" and measure["kind"] == ("pap" if situation == "classroom" else "exam_decision")
            and measure["situation"] == situation and measure["column"] in {"outside_columns", level}
            and measure["discipline"] in {"all", discipline}
            and (not measure["start_date"] or measure["start_date"] <= value)
            and (not measure["end_date"] or value <= measure["end_date"]))


def available_measures(conn, workspace_id, student_id, assessment, situation):
    measures = measures_for(conn, workspace_id, student_id)
    replaced = {row["replaces_id"] for row in sources_for(conn, workspace_id, student_id)
                if row["student_id"] and row["reading_confirmed"] and row["replaces_id"]}
    return [row for row in measures if row["source_id"] not in replaced and measure_applicable(row, assessment, situation)]


def _withdrawn_reference(conn, workspace_id, student_id, assessment, payload, questions):
    if not questions:
        if payload.base_assessment_id is not None:
            raise HTTPException(422, "La variante de référence sert à détailler les questions retirées.")
        return None
    if payload.base_assessment_id is None:
        raise HTTPException(422, "Choisissez l’évaluation de référence pour les questions non demandées.")
    base = scope(conn, workspace_id, payload.base_assessment_id, student_id)
    if ((base["group_id"], base["profile"]) != (assessment["group_id"], assessment["profile"])
            or base["variant"] == assessment["variant"]):
        raise HTTPException(422, "Les deux variantes doivent correspondre au même groupe et au même enseignement.")
    original = {item["question"] for item in base["rubric"]}
    retained = {item["question"] for item in assessment["rubric"]}
    if not questions <= original - retained:
        raise HTTPException(422, "Une question non demandée doit figurer dans le barème de référence et être absente du barème adapté.")
    return {"id": base["id"], "version": base["version"], "variant": base["variant"], "questions": sorted(questions)}


def application_preview(conn, workspace_id, assessment_id, student_id, payload):
    from .copies import accommodation_changes, conditions_for, get_copy

    assessment = scope(conn, workspace_id, assessment_id, student_id)
    prior = latest_application(conn, assessment_id, student_id)
    require_version(prior, payload.version)
    if payload.variant != assessment["variant"]:
        raise HTTPException(409, "Choisissez le barème de la variante effectivement passée.")
    conditions = conditions_for(conn, assessment_id, student_id, include_pap=False)
    if conditions["expected_variant"] not in (None, payload.variant):
        raise HTTPException(409, "La variante attendue dans les conditions existantes doit être arbitrée.")
    available = available_measures(conn, workspace_id, student_id, assessment, payload.situation)
    possible = {item["id"]: item for item in available}
    cards = {item["id"]: item for item in assessment["rubric"]}
    legacy = {item["criterion_id"] for item in conditions["accommodations"]}
    rules, applied, withdrawn = {}, [], set()
    for item in payload.items:
        measure = possible.get(item.measure_id)
        if measure is None:
            raise HTTPException(422, "Une mesure choisie est hors période, niveau, enseignement ou situation, ou reste à revoir.")
        if item.measure_version != measure["version"]:
            raise HTTPException(409, "La version d’une mesure a changé. Relisez-la avant de confirmer.")
        category = measure["category"]
        if item.actual == "not_applied" and not item.arbitration:
            raise HTTPException(422, "Indiquez la décision pédagogique pour une mesure prévue et non réalisée.")
        if item.criterion_id:
            if category != "spelling" or not cards.get(item.criterion_id, {}).get("pap_spelling"):
                raise HTTPException(422, "Sélectionnez un critère explicitement prévu pour l’orthographe de la langue naturelle.")
            if item.criterion_id in legacy:
                raise HTTPException(409, "Une autre règle de correction vise déjà ce critère. Arbitrez les conditions existantes.")
            if item.actual == "applied":
                rules[item.criterion_id] = SPELLING_RULE
        elif category == "spelling" and item.actual == "applied":
            raise HTTPException(422, "Désignez le critère d’orthographe de la langue naturelle concerné.")
        if item.question:
            if category != "withdrawn_question":
                raise HTTPException(422, "La question non demandée doit être reliée à la mesure qui prévoit son retrait.")
            if item.actual == "applied":
                withdrawn.add(item.question)
        elif category == "withdrawn_question" and item.actual == "applied":
            raise HTTPException(422, "Désignez la question non demandée dans la variante adaptée.")
        applied.append({**item.model_dump(), "category": category, "source": measure["source"]})
    conflicts = sorted(category for category in {row["category"] for row in available}
                       if len({row["source"] for row in available if row["category"] == category}) > 1)
    if conflicts and not payload.reason:
        raise HTTPException(422, "Plusieurs pièces de même portée se recoupent. Indiquez l’arbitrage retenu.")
    base = _withdrawn_reference(conn, workspace_id, student_id, assessment, payload, withdrawn)
    rules = [{"criterion_id": key, "instruction": instruction} for key, instruction in sorted(rules.items())]
    changed = dependent(assessment, accommodation_changes(prior["rules"], rules))
    copies = []
    for row in all_rows(conn, "SELECT id FROM submission WHERE assessment_id=? AND student_id=? ORDER BY id",
                        (assessment_id, student_id)):
        copy = get_copy(conn, row["id"])
        copies.append({"id": copy["id"], "version": copy["version"],
                       "decisions_to_review": sorted(changed & copy["decisions"].keys()),
                       "annotations_to_review": [item["id"] for item in copy["annotations"]
                                                 if item.get("criterion_id") in changed],
                       "feedback_to_review": bool(changed and copy["feedback"]),
                       "export_obsolete": bool(changed and copy["final_id"])})
    data = {"assessment_version": assessment["version"], "variant": payload.variant, "situation": payload.situation,
            "status": payload.status, "items": applied, "rules": rules, "base": base, "reason": payload.reason,
            "conflicts": conflicts}
    token_basis = [workspace_id, assessment_id, student_id, prior["version"], conditions["version"], data, copies]
    token = hashlib.sha256(dump(token_basis).encode()).hexdigest()
    return {"token": token, "affected_criteria": sorted(changed), "copies": copies, "application": data}


def confirm_application(conn, workspace_id, assessment_id, student_id, payload, author):
    from .copies import get_copy, invalidate, persist

    preview = application_preview(conn, workspace_id, assessment_id, student_id, payload)
    if not hmac.compare_digest(preview["token"], payload.token):
        raise HTTPException(409, "L’évaluation, la copie ou une mesure a changé. Préparez un nouvel aperçu des effets.")
    identifier = one(conn, """INSERT INTO pap_application(assessment_id,student_id,version,data,author,created_at)
                              VALUES(?,?,?,?,?,?) RETURNING id""",
                     (assessment_id, student_id, payload.version + 1, dump(preview["application"]), author, now()))["id"]
    conn.execute("UPDATE roster SET condition_version=condition_version+1 WHERE assessment_id=? AND student_id=?",
                 (assessment_id, student_id))
    if preview["affected_criteria"]:
        for row in preview["copies"]:
            copy = get_copy(conn, row["id"])
            invalidate(copy, preview["affected_criteria"])
            persist(conn, copy, "réexamen des conditions de correction", author=author)
    return identifier


class GroupEntry(RestrictedModel):
    student_id: int = Field(ge=1)
    version: int = Field(ge=1)


class PracticalGroup(RestrictedModel):
    entries: list[GroupEntry] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_distinct(self):
        if len({entry.student_id for entry in self.entries}) != len(self.entries):
            raise ValueError("Sélectionnez chaque élève une seule fois.")
        return self


class ConfirmedGroup(PracticalGroup):
    token: str = Field(pattern=r"^[0-9a-f]{64}$")
    verified_realization: Literal[True]


def practical_application(saved):
    if (saved.get("status") != "confirmed" or saved.get("conflicts") or not saved["items"]
            or not any(item["actual"] == "unknown" for item in saved["items"])
            or any(item["category"] not in {"time_extension", "equipment", "support"}
                   or item["actual"] not in {"applied", "unknown"} for item in saved["items"])):
        return None
    items = [ApplicationItem.model_validate({key: value for key, value in item.items()
                                             if key not in {"category", "source"}}).model_copy(update={"actual": "applied"})
             for item in saved["items"]]
    return Application(version=saved["version"], status="confirmed", variant=saved["variant"],
                       situation=saved["situation"], reason=saved["reason"], items=items)


def practical_group_preview(conn, workspace_id, assessment_id, payload):
    scopes = []
    for entry in sorted(payload.entries, key=lambda item: item.student_id):
        saved = latest_application(conn, assessment_id, entry.student_id)
        require_version(saved, entry.version)
        candidate = practical_application(saved)
        if candidate is None:
            raise HTTPException(422, "Une situation choisie demande une confirmation individuelle.")
        preview = application_preview(conn, workspace_id, assessment_id, entry.student_id, candidate)
        if preview["affected_criteria"] or preview["application"]["conflicts"]:
            raise HTTPException(409, "Un écart demande un arbitrage individuel avant cette confirmation groupée.")
        scopes.append((entry.student_id, candidate, preview["token"]))
    token = hashlib.sha256(dump([workspace_id, assessment_id, [(student, stamp) for student, _, stamp in scopes]]).encode()).hexdigest()
    return token, scopes
