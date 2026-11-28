"""Modifications d'assemblage et conditions de correction propres à la liste figée."""

import re
import unicodedata
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .copies import (CopyInput, accommodation_changes, changed_region_ids, check_attribution, check_new_duplicates,
                     conditions_for, create_copy, current, get_assessment, get_copy, insert_placements, invalidate,
                     page_record, page_records, persist, remove_orphaned_continuations)
from .idempotency import Mutation, MutationKey, record_many, replay_many
from .grading import anchored_criteria, criterion, dependent, region_criteria, validate_region_links
from .store import all_rows, audit, dump, load, require_version

router = APIRouter()
ASSEMBLY_REVISION = "modification d’assemblage"


class DraftPage(BaseModel):
    page_id: int = Field(ge=1)
    role: Literal["answer", "continuation", "annex", "blank"] = "answer"
    printed_number: int | None = Field(default=None, ge=1, le=500)


class PagePlacement(DraftPage):
    note: str = Field(default="", max_length=300)


class CopyPlacement(BaseModel):
    copy_id: int | None = Field(default=None, ge=1)
    version: int | None = Field(default=None, ge=1)
    student_id: int | None = Field(default=None, ge=1)
    pages: list[PagePlacement] = Field(max_length=100)


class AssemblyInput(BaseModel):
    placements: list[CopyPlacement] = Field(min_length=1, max_length=50)
    duplicate_reason: str = Field(default="", max_length=1000)


class DraftStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_id: int = Field(ge=1)
    method: Literal["count", "separators"]
    pages_per_copy: int | None = Field(default=None, ge=1, le=100)
    separators_after: list[int] = Field(default_factory=list, max_length=999)


class DraftVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    version: int = Field(ge=1)


class DraftEdit(DraftVersion):
    groups: list[Annotated[list[DraftPage], Field(min_length=1, max_length=100)]] = Field(min_length=1, max_length=1000)


class DraftConfirm(DraftVersion):
    duplicate_reason: str = Field(default="", max_length=1000)


class Accommodation(BaseModel):
    criterion_id: str = Field(min_length=1, max_length=100)
    instruction: str = Field(min_length=1, max_length=1000)


class ConditionsInput(BaseModel):
    version: int = Field(ge=1)
    expected_variant: str | None = Field(default=None, min_length=1, max_length=30)
    accommodations: list[Accommodation] = Field(default_factory=list, max_length=80)


def former_assignments(conn, assessment_id, placements, *, batch=False):
    provided = [placement.copy_id for placement in placements if not batch or placement.copy_id is not None]
    if len(provided) != len(set(provided)):
        raise HTTPException(422, "Fournissez chaque copie une seule fois et créez au plus une copie par opération.")
    copies, pages = {}, {}
    for placement in placements:
        identifier = placement.copy_id
        if identifier is None:
            if placement.version is not None or not placement.pages:
                raise HTTPException(422, "Une nouvelle copie doit recevoir au moins une page et ne possède pas encore de version.")
            continue
        if placement.student_id is not None:
            raise HTTPException(422, "Modifiez l’attribution d’une copie existante dans sa fiche.")
        copy = get_copy(conn, identifier)
        if copy["assessment_id"] != assessment_id:
            raise HTTPException(409, "Une copie appartient à une autre évaluation.")
        require_version(copy, placement.version)
        copies[identifier] = copy
        pages[identifier] = page_records(conn, identifier)
    return copies, pages


def requested_pages(conn, assessment_id, placements, affected):
    result = {}
    for placement in placements:
        for desired in placement.pages:
            identifier = desired.page_id
            if identifier in result:
                raise HTTPException(422, "Une page ne peut apparaître qu’une fois dans l’assemblage.")
            page = page_record(conn, identifier)
            if page["assessment_id"] != assessment_id or page["kind"] != "scan":
                raise HTTPException(409, f"La page {identifier} ne peut pas être assemblée dans cette évaluation.")
            if page["copy_id"] is not None and page["copy_id"] not in affected:
                raise HTTPException(409, f"Ajoutez la copie qui possède déjà la page {identifier} et sa version courante.")
            fields = desired.model_dump(exclude_unset=True, exclude={"page_id"})
            if "note" in fields:
                fields["note"] = fields["note"].strip()
            result[identifier] = {**page, **fields, "role": fields.get("role", page["role"] or "answer"),
                                  "note": fields.get("note", page["note"] or "")}
    return result


def transferred_regions(old_copy, wanted, page_owners, other_copies):
    existing = [region for region in old_copy["regions"] if region["page_id"] in wanted]
    used = {region["id"] for region in existing}
    imported = {}
    for page in wanted:
        origin = page_owners.get(page)
        if origin is not None and origin != old_copy["id"]:
            for region in other_copies[origin]["regions"]:
                if region["page_id"] != page:
                    continue
                identifier = region["id"] if region["id"] not in used else f"R-{uuid4().hex}"
                imported[(origin, region["id"])] = {**region, "id": identifier, "resolution": ""}
                used.add(identifier)
    for (origin, _), region in imported.items():
        source_target = region.get("continuation")
        target = imported.get((origin, source_target))
        region["continuation"] = target["id"] if target else None
    # Remove an old link before adding imported IDs, which may have the same name.
    return remove_orphaned_continuations(existing) + list(imported.values())


def assess_page_changes(conn, assessment, copy, old_pages, new_pages, page_owners, other_copies):
    old_ids, new_ids = {page["id"] for page in old_pages}, {page["id"] for page in new_pages}
    if old_ids != new_ids:
        current_regions = copy["regions"]
        resulting = transferred_regions(copy, [page["id"] for page in new_pages], page_owners, other_copies)
        validate_region_links(assessment, resulting)
        if len(resulting) > 500:
            raise HTTPException(422, "Cet assemblage dépasserait la limite de régions par copie.")
        changed = changed_region_ids(current_regions, resulting)
        region_ids = {region["id"] for region in resulting}
        keys = {key for key, record in copy["decisions"].items() if not record.get("region_id")}
        keys.update(anchored_criteria(assessment, copy, changed))
        for region in [*current_regions, *resulting]:
            if region["id"] in changed:
                keys.update(region_criteria(assessment, region))
        copy["complete"] = False
        copy["feedback_needs_review"] = bool(copy["feedback"])
        copy["regions"] = resulting
        copy["masks"] = [mask for mask in copy["masks"] if mask["page_id"] in new_ids]
        # A scan's reading follows the scan. Feedback and marks belong to the original copy.
        retained_ids = {region["id"] for region in current_regions if region["page_id"] in new_ids}
        copy["annotations"] = [item for item in copy["annotations"]
                               if item["region_id"] in retained_ids & region_ids]
        for item in copy["annotations"]:
            if item["region_id"] in changed:
                item["needs_review"] = True
        invalidate(copy, dependent(assessment, keys))
    persist(conn, copy, ASSEMBLY_REVISION)


def assemble(conn, assessment_id, requested, duplicate_reason, *, batch=False):
    assessment = get_assessment(conn, assessment_id)
    old_copies, old_pages = former_assignments(conn, assessment_id, requested, batch=batch)
    planned = requested_pages(conn, assessment_id, requested, old_copies)
    page_owners = {page["id"]: identifier for identifier, pages in old_pages.items() for page in pages}
    duplicates = check_new_duplicates(conn, assessment_id, page_owners, planned, duplicate_reason)

    def signature(pages):
        return [(page["id"], page["role"], page["printed_number"], page["note"]) for page in pages]

    placements = []
    for placement in requested:
        identifier = placement.copy_id
        if identifier is None:
            copy = create_copy(conn, assessment_id, CopyInput(student_id=placement.student_id))
            identifier = copy["id"]
            old_copies[identifier] = copy
            old_pages[identifier] = []
        new_pages = [planned[page.page_id] for page in placement.pages]
        if signature(old_pages[identifier]) != signature(new_pages):
            placements.append((identifier, new_pages))

    if placements:
        conn.executemany("DELETE FROM assignment WHERE copy_id=?", [(item[0],) for item in placements])
        for identifier, pages in placements:
            insert_placements(conn, identifier, pages)
        for identifier, pages in placements:
            # Read a fresh mutable copy so later operations still see the original regions for transfers.
            copy = get_copy(conn, identifier)
            assess_page_changes(conn, assessment, copy, old_pages[identifier], pages, page_owners, old_copies)
    if duplicates:
        audit(conn, "conservation de doublon", assessment_id, {"pages": duplicates, "reason": duplicate_reason.strip()})
    return [current(conn, identifier, history=False)["copy"] for identifier in old_copies]


@router.post("/assessments/{identifier}/assembly")
def save_assembly(request: Request, identifier: int, payload: AssemblyInput, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["assembly", identifier], payload.model_dump(), "copy_set")
    with request.app.state.store.transaction(write=True) as conn:
        previous = replay_many(conn, mutation)
        if previous is not None:
            return {"copies": [current(conn, copy_id, history=False)["copy"] for copy_id in previous]}
        copies = assemble(conn, identifier, payload.placements, payload.duplicate_reason)
        record_many(conn, mutation, copies)
        return {"copies": copies}


def draft_key(assessment_id):
    return f"assembly.draft:{assessment_id}"


def read_draft(conn, assessment_id):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (draft_key(assessment_id),)).fetchone()
    return load(row["value"]) if row else None


def save_draft(conn, assessment_id, draft):
    conn.execute("""INSERT INTO settings(key,value) VALUES (?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (draft_key(assessment_id), dump(draft)))


def available_pdf(conn, assessment_id, file_id):
    source = conn.execute("SELECT name,digest FROM source_file WHERE id=? AND assessment_id=? AND kind='scan'",
                          (file_id, assessment_id)).fetchone()
    if not source or Path(source["name"]).suffix.lower() != ".pdf":
        return None
    pages = all_rows(conn, """SELECT p.id,p.number,p.digest,p.rotation,p.blank,a.copy_id FROM source_page p
        LEFT JOIN assignment a ON a.page_id=p.id WHERE p.file_id=? ORDER BY p.number""", (file_id,))
    if len(pages) < 2 or any(page["copy_id"] is not None for page in pages):
        return None
    fingerprint = sha256(dump([source["digest"], pages]).encode()).hexdigest()
    return {"pages": [page["id"] for page in pages], "sha256": source["digest"], "fingerprint": fingerprint}


def split_pages(payload, pages):
    if payload.method == "count":
        if payload.separators_after or payload.pages_per_copy is None:
            raise HTTPException(422, "Indiquez un nombre de pages par copie.")
        size = payload.pages_per_copy
        return [pages[offset:offset + size] for offset in range(0, len(pages), size)]
    separators = set(payload.separators_after)
    if (payload.pages_per_copy is not None or not separators or len(separators) != len(payload.separators_after)
            or separators - set(pages[:-1])):
        raise HTTPException(422, "Choisissez des coupures entre deux pages de ce PDF.")
    ends = [index + 1 for index, page in enumerate(pages) if page in separators] + [len(pages)]
    groups = [pages[start:end] for start, end in zip([0, *ends], ends)]
    if any(len(group) > 100 for group in groups):
        raise HTTPException(422, "Ajoutez des coupures pour obtenir au plus 100 pages par copie.")
    return groups


def draft_is_current(conn, assessment_id, draft):
    source = available_pdf(conn, assessment_id, draft["file_id"])
    return bool(source and source["fingerprint"] == draft["source_fingerprint"])


def draft_view(conn, assessment_id, draft):
    result = {key: draft[key] for key in ("draft_id", "version", "file_id", "method", "pages_per_copy", "separators_after")}
    result["stale"] = not draft_is_current(conn, assessment_id, draft)
    result["groups"] = [] if result["stale"] else draft["groups"]
    return result


def matching_draft(conn, assessment_id, payload, *, confirm_source=True):
    draft = read_draft(conn, assessment_id)
    if not draft or draft["draft_id"] != payload.draft_id or draft["version"] != payload.version:
        raise HTTPException(409, "Le brouillon a changé. Rechargez-le avant de continuer.")
    if confirm_source and not draft_is_current(conn, assessment_id, draft):
        raise HTTPException(409, "Les pages du PDF ont changé ou ont été attribuées. Annulez ce brouillon avant de recommencer.")
    return draft


@router.get("/assessments/{identifier}/assembly/draft")
def get_split_draft(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        draft = read_draft(conn, identifier)
        return draft_view(conn, identifier, draft) if draft else None


@router.post("/assessments/{identifier}/assembly/draft")
def create_split_draft(request: Request, identifier: int, payload: DraftStart, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["assembly-draft", identifier], payload.model_dump(), "draft")
    with request.app.state.store.transaction(write=True) as conn:
        previous = mutation.replay(conn)
        active = read_draft(conn, identifier)
        if previous is not None:
            if not active or active["draft_id"] != previous.hex():
                raise HTTPException(410, "Le brouillon ouvert par cette opération n’est plus actif.")
            return draft_view(conn, identifier, active)
        if active:
            raise HTTPException(409, "Reprenez ou annulez le brouillon déjà enregistré.")
        source = available_pdf(conn, identifier, payload.file_id)
        if not source:
            raise HTTPException(409, "Le découpage demande un PDF avec plusieurs pages encore disponibles dans cette évaluation.")
        groups = split_pages(payload, source["pages"])
        draft = {**payload.model_dump(), "draft_id": uuid4().hex, "version": 1, "initial_groups": groups,
                 "source_fingerprint": source["fingerprint"], "source_sha256": source["sha256"],
                 "groups": [[DraftPage(page_id=page).model_dump() for page in group] for group in groups]}
        save_draft(conn, identifier, draft)
        mutation.record(conn, bytes.fromhex(draft["draft_id"]))
        return draft_view(conn, identifier, draft)


@router.put("/assessments/{identifier}/assembly/draft")
def edit_split_draft(request: Request, identifier: int, payload: DraftEdit):
    with request.app.state.store.transaction(write=True) as conn:
        draft = matching_draft(conn, identifier, payload)
        expected = sorted(page for group in draft["initial_groups"] for page in group)
        actual = sorted(page.page_id for group in payload.groups for page in group)
        if actual != expected:
            raise HTTPException(422, "Le découpage doit conserver une fois chaque page du PDF.")
        draft["version"] += 1
        draft["groups"] = payload.model_dump()["groups"]
        save_draft(conn, identifier, draft)
        return draft_view(conn, identifier, draft)


@router.delete("/assessments/{identifier}/assembly/draft")
def cancel_split_draft(request: Request, identifier: int, payload: DraftVersion):
    with request.app.state.store.transaction(write=True) as conn:
        matching_draft(conn, identifier, payload, confirm_source=False)
        conn.execute("DELETE FROM settings WHERE key=?", (draft_key(identifier),))
        return {"cancelled": True}


@router.post("/assessments/{identifier}/assembly/draft/confirm")
def confirm_split_draft(request: Request, identifier: int, payload: DraftConfirm, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["assembly-confirm", identifier], payload.model_dump(), "copy_set")
    with request.app.state.store.transaction(write=True) as conn:
        previous = replay_many(conn, mutation)
        if previous is not None:
            return {"copies": [current(conn, copy_id, history=False)["copy"] for copy_id in previous]}
        draft = matching_draft(conn, identifier, payload)
        placements = [CopyPlacement(pages=group) for group in draft["groups"]]
        copies = assemble(conn, identifier, placements, payload.duplicate_reason, batch=True)
        initial_positions = {page: index for index, group in enumerate(draft["initial_groups"], start=1) for page in group}
        for copy, group in zip(copies, draft["groups"], strict=True):
            # The provenance stays on its copy's assembly revision so dossier purge removes it with that copy.
            details = {"draft_id": draft["draft_id"], "revision": draft["version"], "method": draft["method"],
                       "file_id": draft["file_id"], "source_sha256": draft["source_sha256"],
                       "pages": [{**page, "initial_group": initial_positions[page["page_id"]],
                                  "separator_after": page["page_id"] in draft["separators_after"]} for page in group]}
            conn.execute("""UPDATE audit SET data=json_set(data,'$.split',json(?)) WHERE id=(
                SELECT max(id) FROM audit WHERE kind=? AND entity=?)""",
                         (dump(details), ASSEMBLY_REVISION, copy["id"]))
        audit(conn, "découpage assisté", identifier, {"draft_id": draft["draft_id"], "method": draft["method"],
                                                    "copies": len(copies), "pages": len(initial_positions)})
        conn.execute("DELETE FROM settings WHERE key=?", (draft_key(identifier),))
        record_many(conn, mutation, copies)
        return {"copies": copies}


@router.get("/assessments/{identifier}/roster/{student}/conditions")
def get_conditions(request: Request, identifier: int, student: int):
    with request.app.state.store.transaction() as conn:
        return conditions_for(conn, identifier, student)


@router.put("/assessments/{identifier}/roster/{student}/conditions")
def change_conditions(request: Request, identifier: int, student: int, payload: ConditionsInput):
    with request.app.state.store.transaction(write=True) as conn:
        assessment = get_assessment(conn, identifier)
        previous = conditions_for(conn, identifier, student, include_pap=False)
        effective = conditions_for(conn, identifier, student)
        require_version(previous, payload.version)
        variant = payload.expected_variant.strip() if payload.expected_variant else None
        if payload.expected_variant is not None and not variant:
            raise HTTPException(422, "La variante attendue doit être renseignée.")
        rules = [{"criterion_id": entry.criterion_id, "instruction": entry.instruction.strip()}
                 for entry in payload.accommodations]
        if len({item["criterion_id"] for item in rules}) != len(rules) or any(not item["instruction"] for item in rules):
            raise HTTPException(422, "Donnez une consigne unique et non vide par critère.")
        legacy_ids = {item["criterion_id"] for item in previous["accommodations"]}
        application_ids = {item["criterion_id"] for item in effective["accommodations"]} - legacy_ids
        if application_ids.intersection(item["criterion_id"] for item in rules):
            raise HTTPException(409, "Un critère est déjà régi par les aménagements confirmés de l’évaluation.")
        for item in rules:
            criterion(assessment, item["criterion_id"])
        rules.sort(key=lambda entry: entry["criterion_id"])
        update = {"version": payload.version + 1, "expected_variant": variant, "accommodations": rules}
        copies = all_rows(conn, "SELECT id FROM submission WHERE assessment_id=? AND student_id=?", (identifier, student))
        if copies:
            check_attribution(assessment, update)
        changed = accommodation_changes(previous["accommodations"], rules)
        if not changed and variant == previous["expected_variant"]:
            return previous
        conn.execute("""UPDATE roster SET condition_version=?,expected_variant=?,accommodations=?
                         WHERE assessment_id=? AND student_id=?""",
                     (update["version"], variant, dump(rules), identifier, student))
        for row in copies:
            copy = get_copy(conn, row["id"])
            invalidate(copy, dependent(assessment, changed))
            persist(conn, copy, "changement des conditions de correction", invalidate_snapshot=bool(changed))
        audit(conn, "conditions de correction", identifier, {"student_id": student, "version": update["version"]})
        return update


def words(value):
    characters = unicodedata.normalize("NFKD", value.casefold())
    return re.findall(r"[^\W_]+", "".join(char for char in characters if not unicodedata.combining(char)))


def filename_matches(pages, roster):
    student_words = [(item["id"], words(item["student_id"]), words(item["nom"]), words(item["prenom"])) for item in roster]
    for page in pages:
        tokens = words(Path(page["name"]).stem)
        haystack = " " + " ".join(tokens) + " "
        def contains(parts):
            return bool(parts and (" " + " ".join(parts) + " ") in haystack)
        page["suggested_students"] = [identifier for identifier, code, last, first in student_words
                                      if (contains(code) and (len("".join(code)) >= 2 or code == tokens)) or
                                      (contains(last) and contains(first))]
