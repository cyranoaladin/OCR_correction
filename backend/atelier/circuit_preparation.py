"""Préparer le dossier local figé qui relie une évaluation au circuit enseignant."""

import fcntl
import hashlib
import io
import json
import os
import re
import tempfile
from collections import Counter
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from .assistance import safe_fields
from .circuit_runtime import charger_module, verrou_espace
from .copies import conditions_for, get_assessment, get_copy, page_records
from .documents import DocumentError, masked_page
from .grading import decimal
from .rubric_coherence import rubric_coherence
from .store import all_rows, dump, load, one

router = APIRouter()
URL = "/assessments/{identifier}/circuit"
DOSSIER = "dossier_circuit.json"
LIAISON = "atelier_liaison.json"
BAREME = "bareme_valide.json"
IDENTITE = "circuit_evaluation.json"
REFERENCES = "00_references"
INTENTION_AJOUT = ".intention_ajout"
MAX_INSTRUCTIONS_BYTES = 64 * 1024
DIGEST = re.compile(r"[0-9a-f]{64}")
LEGACY_ASSISTANCE = ("read", "read_local", "grade", "verify", "feedback")


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    excluded: list[str] = Field(default_factory=list)


class AjoutCopie(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submission_id: int = Field(ge=1)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _read_instructions(file):
    raw = file.file.read(MAX_INSTRUCTIONS_BYTES + 1)
    if len(raw) > MAX_INSTRUCTIONS_BYTES:
        raise HTTPException(413, "Le JSON de consignes doit tenir dans 64 Kio.")
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
        if (not isinstance(value, dict) or value.keys() != {"version", "instructions"}
                or type(value["version"]) is not int or value["version"] != 1):
            raise ValueError
        instructions = value["instructions"]
        if not isinstance(instructions, list) or not 1 <= len(instructions) <= 100:
            raise ValueError
        if any(not isinstance(item, str) or not 1 <= len(item.strip()) <= 5_000
               or any(ord(char) < 32 and char not in "\t\n\r" or 0xD800 <= ord(char) <= 0xDFFF for char in item)
               for item in instructions):
            raise ValueError
    except (ValueError, RecursionError):
        raise HTTPException(422, "Consignes JSON attendues : version 1 et liste de textes non vides.") from None
    return {"version": 1, "instructions": [item.strip() for item in instructions]}


def _registry(conn, identifier):
    row = conn.execute("SELECT link_id, instructions FROM circuit_preparation WHERE assessment_id=?",
                       (identifier,)).fetchone()
    return (row["link_id"], load(row["instructions"])) if row else (None, None)


def circuit_actif(conn, assessment_id):
    return conn.execute("SELECT 1 FROM circuit_preparation WHERE assessment_id=? AND started=1",
                        (assessment_id,)).fetchone() is not None


def assert_circuit_non_actif(conn, assessment_id):
    if circuit_actif(conn, assessment_id):
        raise HTTPException(409, "Cette évaluation se corrige dans le circuit enseignant.")


def assert_ancienne_copie(conn, copy_id):
    assessment_id = one(conn, "SELECT assessment_id FROM submission WHERE id=?", (copy_id,))["assessment_id"]
    assert_circuit_non_actif(conn, assessment_id)


def _legacy_assistance_running(conn, identifier):
    return conn.execute("""
        SELECT 1 FROM job j JOIN submission s ON s.id=j.target
        WHERE s.assessment_id=? AND j.kind IN (SELECT value FROM json_each(?))
        AND j.state IN ('queued','running','paused','pausing','cancelling') LIMIT 1""",
                        (identifier, dump(LEGACY_ASSISTANCE))).fetchone() is not None


def _contains_identity(conn, identifier, data):
    people = conn.execute("SELECT identity FROM roster WHERE assessment_id=?", (identifier,))
    return any(safe_fields(data, load(row["identity"])) != data for row in people)


def _blob(store, digest):
    return store.blobs / digest


def _blob_exists(store, digest):
    if not DIGEST.fullmatch(digest):
        return False
    source = _blob(store, digest)
    return source.is_file() and not source.is_symlink()


def _directory(store, identifier):
    return store.root / "circuits" / str(identifier)


def _assessment_exists(conn, identifier):
    one(conn, "SELECT id FROM assessment WHERE id=?", (identifier,), "Évaluation introuvable.")


def _local_file(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError
    return path.read_bytes()


def _json_file(path, digest=None):
    raw = _local_file(path)
    if digest is not None and _sha(raw) != digest:
        raise ValueError
    value = load(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError
    return value


def _mapped_copies(conn, identifier):
    return {row["code"]: row["submission_id"] for row in all_rows(conn, """
        SELECT c.code, c.submission_id FROM circuit_copy_source c JOIN submission s
        ON s.id=c.submission_id AND s.assessment_id=c.assessment_id AND s.student_id=c.student_id
        WHERE c.assessment_id=?""", (identifier,))}


def _active_circuit(store, conn, identifier, link_id):
    base = _directory(store, identifier)
    if base.parent.is_symlink() or base.is_symlink():
        raise HTTPException(409, "Dossier du circuit incohérent.")
    if not base.exists():
        return None
    initialiser = charger_module("initialiser")
    try:
        references = base / REFERENCES
        if references.is_symlink() or not link_id:
            raise ValueError
        proofs = one(conn, """SELECT dossier_sha256,bareme_sha256 FROM circuit_preparation
                               WHERE assessment_id=? AND started=1""", (identifier,))
        if not all(isinstance(proofs[key], str) and DIGEST.fullmatch(proofs[key]) for key in proofs):
            raise ValueError
        mapping = _json_file(references / LIAISON)
        if (references / IDENTITE).is_symlink() or _sha(_local_file(references / BAREME)) != proofs["bareme_sha256"]:
            raise ValueError
        identity = initialiser.lire_identite(base)
        dossier = _json_file(references / DOSSIER, proofs["dossier_sha256"])
        copies = _mapped_copies(conn, identifier)
        expected = {"version": 1, "atelier_assessment_id": identifier, "link_id": link_id, "copies": copies}
        if (mapping != expected or not copies or not identity or dossier["version"] != 1
                or dossier["evaluation_id"] != identity["evaluation_id"]
                or not DIGEST.fullmatch(dossier["source_revision"])
                or set(dossier["copies"]) != copies.keys()):
            raise ValueError
    except (initialiser.Refus, HTTPException, OSError, ValueError, KeyError, TypeError, RecursionError):
        raise HTTPException(409, "Le dossier du circuit et les liaisons de cette évaluation ne concordent plus.") from None
    return dossier


def circuit_base(store, assessment_id: int, *, conn=None) -> Path:
    """Résoudre un dossier actif. Avec conn, le verrou d’espace et la reprise sont à la charge de l’appelant."""
    if type(assessment_id) is not int or assessment_id < 1:
        raise HTTPException(404, "Évaluation introuvable.")
    if conn is None:
        with verrou_espace(store):
            reprendre_publication(store, assessment_id)
            with store.transaction() as lecture:
                return circuit_base(store, assessment_id, conn=lecture)
    _assessment_exists(conn, assessment_id)
    link_id, _ = _registry(conn, assessment_id)
    if _active_circuit(store, conn, assessment_id, link_id) is None:
        raise HTTPException(404, "Circuit enseignant non ouvert pour cette évaluation.")
    return _directory(store, assessment_id)


def _references(assessment, signaler):
    sources = assessment["reference_sources"]
    questions = assessment.get("question_references", {})
    structured = assessment.get("structured_rubric") or {}
    texts = {}
    for name, label, part in (("subject", "sujet", "statement"), ("reference", "corrigé", "reference")):
        reviewed = [f"{code} : {item[part].strip()}" for code, item in questions.items() if item.get(part, "").strip()]
        main = assessment[name].strip()
        texts[name] = "\n\n".join(filter(None, [main, *reviewed]))
        if not texts[name] or not any(item["kind"] == name for item in sources):
            cible = "sujet" if name == "subject" else "corrige"
            signaler(f"Déposez le {label} et enregistrez son texte relu.", f"documents?cible={cible}")
    for code, item in questions.items():
        if item.get("dependencies") or item.get("figure_ids"):
            signaler(f"Les dépendances ou figures de la question {code} nécessitent une adaptation du circuit.", "documents?cible=references-questions")
        elif item.get("instructions"):
            texts["subject"] += f"\n\nConsigne {code} : {item['instructions']}"
        if item.get("variants"):
            texts["reference"] += f"\n\nRéponses admises {code} : {item['variants']}"
    if structured:
        if not structured.get("confirmed_at") or structured.get("blocked_questions"):
            signaler("Terminez la revue et les arbitrages du barème JSON structuré.", "documents?cible=bareme")
        if structured.get("allow_cross_question_evidence"):
            signaler("Le barème prévoit des preuves croisées entre questions.", "documents?cible=bareme")
        if structured.get("data"):
            texts["subject"] += "\n\nDonnées du barème : " + dump(structured["data"])
    else:
        for warning in rubric_coherence(assessment):
            if warning["code"] in {"announced_total", "source_totals", "numeric_reference", "missing_reference"}:
                signaler(warning["message"], "documents?cible=bareme")
    return texts, sources


def _rubric(assessment, issues):
    items = assessment["rubric"]
    if not items:
        issues.append("Enregistrez le barème de l’évaluation.")
        return None
    unit = decimal((assessment.get("structured_rubric") or {}).get("unit", assessment["rounding"]))
    questions = {}
    if unit <= 0 or unit % Decimal("0.25"):
        issues.append("Le pas du barème doit être un multiple positif d’un quart de point.")
        return None
    for item in items:
        identifier, question = item["id"], item["question"]
        maximum = decimal(item["max"]) / unit
        values = [decimal(value) / unit for value in item["values"]]
        if (maximum != maximum.to_integral_value() or decimal(item["step"]) != unit
                or any(value != value.to_integral_value() or not 0 <= value <= maximum for value in values)
                or any(item.get(flag) for flag in ("dependencies", "incompatible", "bonus", "pap_spelling", "evidence_mode"))):
            issues.append(f"Le barème du critère {identifier} contient des crédits ou règles incompatibles avec le circuit.")
            continue
        entry = questions.setdefault(question, {"id": question, "max_unites": 0, "criteres": []})
        criterion = {"id": identifier, "max_unites": int(maximum), "attendu": item["label"], "consignes": item["rules"]}
        if values:
            criterion["valeurs_unites"] = sorted(int(value) for value in values)
        entry["criteres"].append(criterion)
        entry["max_unites"] += int(maximum)
    total = sum(item["max_unites"] for item in questions.values())
    expected = assessment.get("expected_maximum")
    if expected is not None and decimal(expected) != unit * total:
        issues.append("Le barème retenu ne préserve pas le maximum de l’évaluation.")
    if len(questions) != len({item["question"] for item in items}) or any(
            not item["max_unites"] for item in questions.values()):
        issues.append("Chaque question du barème doit conserver un maximum positif.")
    return {"titre": assessment["title"], "unite_en_points": float(unit), "max_unites": total,
            "questions": list(questions.values())}


def _copies(store, conn, assessment, *, ouvertes=None, exclues=None):
    identifier = assessment["id"]
    ouvertes = ouvertes or {}
    exclues = exclues or {}
    reserves = {code: row["submission_id"] for code, row in exclues.items()} | ouvertes
    codes = {submission: code for code, submission in reserves.items()}
    premier_libre = max((int(code[1:]) for code in reserves), default=0) + 1
    existing = all_rows(conn, "SELECT id FROM submission WHERE assessment_id=? ORDER BY id", (identifier,))
    copies = [get_copy(conn, row["id"]) for row in existing]
    present = [copy for copy in copies if copy["attendance"] == "present"]
    repeated = Counter(copy["student_id"] for copy in present)
    inscrits = {row["student_id"] for row in conn.execute(
        "SELECT student_id FROM circuit_copy_source WHERE assessment_id=?", (identifier,))} if ouvertes else set()
    prepared, excluded, reparations = {}, {}, {}
    for copy in copies:
        code = codes.get(copy["id"])
        if code in ouvertes or (code is None and copy["attendance"] != "present"):
            continue
        if code is None:
            code = f"C{premier_libre:03}"
            premier_libre += 1
        pages = page_records(conn, copy["id"])
        masks = {mask["page_id"]: mask["boxes"] for mask in copy["masks"] if mask["approved"]}
        conditions = conditions_for(conn, identifier, copy["student_id"])
        reparer = f"/copies/{copy['id']}/lecture?cible=assemblage"
        if copy["attendance"] != "present":
            raison = "Vérifiez la présence de cette copie dans l’Atelier."
        elif copy["student_id"] is None or repeated[copy["student_id"]] > 1 or copy["student_id"] in inscrits:
            raison = "Vérifiez l’attribution et les tentatives concurrentes."
        elif conditions["accommodations"]:
            raison = "Les aménagements de cette copie sont à traiter."
            reparer = f"/evaluations/{identifier}/conditions?eleve={copy['student_id']}"
        elif conditions.get("variant_review") or conditions["expected_variant"] not in {None, assessment["variant"]}:
            raison = "La variante de cette copie est à traiter."
            reparer = f"/evaluations/{identifier}/conditions?eleve={copy['student_id']}"
        elif (not copy["complete"] or copy["pagination_gaps"] or not 1 <= len(pages) <= 99
              or any(item.get("status", "open") == "open" for item in copy.get("rescan_requests", []))):
            raison = "Vérifiez la complétude, les demandes de nouveau scan et la limite de 99 pages."
        elif any(page["id"] not in masks for page in pages):
            raison = "Confirmez le masquage de toutes les pages."
            page = next(page["id"] for page in pages if page["id"] not in masks)
            reparer = f"/copies/{copy['id']}/lecture?cible=masquage&page={page}&pseudonyme=1"
        elif any(page["assessment_id"] != identifier or page["kind"] != "scan"
                 or not _blob_exists(store, page["digest"]) for page in pages):
            raison = "Une page est indisponible."
        elif copy["final_id"] or copy["decisions"] or copy["proposals"] or conn.execute(
                "SELECT 1 FROM snapshot WHERE copy_id=? LIMIT 1", (copy["id"],)).fetchone():
            raison = "Une correction Atelier existe déjà pour cette copie."
            reparer = f"/copies/{copy['id']}/validation"
        else:
            prepared[code] = {"submission_id": copy["id"], "student_id": copy["student_id"], "version": copy["version"], "pages": [
                {"id": page["id"], "digest": page["digest"], "rotation": page["rotation"], "boxes": masks[page["id"]]}
                for page in pages]}
            continue
        excluded[code] = {"submission_id": copy["id"], "reason": raison, "version": copy["version"]}
        reparations[code] = reparer
    return prepared, excluded, reparations


def _preparation(store, conn, identifier, link_id, instructions):
    assessment = get_assessment(conn, identifier)
    liens = {}

    def signaler(message, destination):
        liens.setdefault(message, f"/evaluations/{identifier}/{destination}")

    texts, sources = _references(assessment, signaler)
    if any(not _blob_exists(store, source["digest"]) for source in sources):
        signaler("Une pièce source de l’évaluation est indisponible.", "documents?cible=pieces")
    if instructions is None:
        signaler("Ajoutez les consignes de vérification.", "circuit?cible=consignes")
    if _legacy_assistance_running(conn, identifier):
        liens["Terminez ou annulez les traitements de l’ancien parcours avant d’ouvrir le circuit."] = "/parametres/taches"
    copies, excluded, reparations = _copies(store, conn, assessment)
    if not copies:
        signaler("Préparez au moins une copie présente et complète.", "copies")
    issues_bareme = []
    bareme = _rubric(assessment, issues_bareme)
    for message in issues_bareme:
        signaler(message, "documents?cible=bareme")
    prepared = {
        "identifier": identifier, "link_id": link_id, "version": assessment["version"],
        "variant": assessment["variant"],
        "texts": texts, "sources": sources, "bareme": bareme,
        "instructions": instructions, "rules": (assessment.get("structured_rubric") or {}).get("rules", []),
        "copies": copies, "excluded": excluded,
    }
    if _contains_identity(conn, identifier, [prepared[key] for key in ("texts", "bareme", "instructions", "rules")]):
        for kind, destination in (("texts", "documents?cible=sujet"), ("bareme", "documents?cible=bareme"),
                                  ("instructions", "circuit?cible=consignes"), ("rules", "documents?cible=bareme")):
            if _contains_identity(conn, identifier, [prepared[kind]]):
                signaler("Retirez les identités des élèves des textes, consignes et critères avant l’ouverture.", destination)
    if prepared["bareme"] and not liens:
        initialiser = charger_module("initialiser")
        try:
            initialiser.valider_bareme(prepared["bareme"])
        except initialiser.Refus as exc:
            signaler(str(exc), "documents?cible=bareme")
    readiness = {"ready": not liens, "issues": list(liens), "issue_links": liens, "copies": len(prepared["copies"]),
                 "total_copies": _nombre_copies(conn, identifier)}
    if excluded:
        readiness["excluded"] = [{"code": code, "submission_id": item["submission_id"], "reason": item["reason"],
                                  "repair_link": reparations[code]}
                                 for code, item in excluded.items()]
    revision = _sha(dump(prepared).encode())
    return prepared, {"revision": revision, "readiness": readiness}


def _late_copies(store, conn, identifier, dossier):
    assessment = get_assessment(conn, identifier)
    assessment["variant"] = dossier.get("assessment_variant", assessment["variant"])
    ouvertes = _mapped_copies(conn, identifier)
    copies, excluded, reparations = _copies(store, conn, assessment, ouvertes=ouvertes, exclues=dossier.get("copies_exclues"))
    # Les ajouts renouvellent l’empreinte du dossier, tandis que la révision d’origine reste liée aux copies déjà vérifiées.
    attestation = _sha(dump(dossier).encode())
    return copies, [{"code": code, "submission_id": row["submission_id"], "reason": row.get("reason"), "repair_link": reparations.get(code),
                     "revision": _sha(dump([attestation, code, row]).encode()) if code in copies else None}
                    for code, row in sorted((copies | excluded).items())]


def _nombre_copies(conn, identifier):
    return conn.execute("SELECT count(*) FROM submission WHERE assessment_id=?", (identifier,)).fetchone()[0]


def _active_status(store, conn, identifier, dossier, instructions):
    _, candidates = _late_copies(store, conn, identifier, dossier)
    return {"active": True, "url": f"/circuit/{identifier}/",
            "readiness": {"ready": True, "issues": [], "issue_links": {}, "copies": len(dossier["copies"]),
                          "total_copies": _nombre_copies(conn, identifier)},
            "instructions": instructions, "source_revision": dossier["source_revision"], "copies_to_add": candidates}


def _status(store, conn, identifier, *, preview=False):
    _assessment_exists(conn, identifier)
    link_id, instructions = _registry(conn, identifier)
    active = _active_circuit(store, conn, identifier, link_id)
    if active:
        status = _active_status(store, conn, identifier, active, instructions)
        if preview:
            status["revision"] = active["source_revision"]
        return status
    _, result = _preparation(store, conn, identifier, link_id, instructions)
    if not preview:
        result.pop("revision")
    return {"active": False, "url": None, "instructions": instructions, **result}


@router.get(URL)
def status(request: Request, identifier: int):
    return _lire_statut(request.app.state.store, identifier)


@router.post(URL + "/preview")
def preview(request: Request, identifier: int):
    return _lire_statut(request.app.state.store, identifier, preview=True)


def _lire_statut(store, identifier, *, preview=False):
    with verrou_espace(store):
        reprendre_publication(store, identifier)
        with store.transaction() as conn:
            return _status(store, conn, identifier, preview=preview)


@router.put(URL + "/instructions")
def save_instructions(request: Request, identifier: int, file: UploadFile = File(...)):
    instructions = _read_instructions(file)
    store = request.app.state.store
    with verrou_espace(store):
        reprendre_publication(store, identifier)
        with store.transaction(write=True) as conn:
            _assessment_exists(conn, identifier)
            link_id, previous = _registry(conn, identifier)
            if _active_circuit(store, conn, identifier, link_id):
                raise HTTPException(409, "Les consignes du circuit ouvert sont figées.")
            if _contains_identity(conn, identifier, instructions):
                raise HTTPException(422, "Retirez les identités des élèves du fichier de consignes.")
            if instructions != previous:
                conn.execute("""INSERT INTO circuit_preparation(assessment_id, link_id, instructions) VALUES (?,?,?)
                    ON CONFLICT(assessment_id) DO UPDATE SET instructions=excluded.instructions""",
                             (identifier, link_id or uuid4().hex, dump(instructions)))
            return _status(store, conn, identifier)


def _write(path, data):
    with path.open("xb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def _write_json(path, value):
    _write(path, (dump(value) + "\n").encode())


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_page(store, page):
    raw = _blob(store, page["digest"]).read_bytes()
    if _sha(raw) != page["digest"]:
        raise ValueError
    image = masked_page(raw, page["boxes"])
    if not page["rotation"]:
        return image
    with Image.open(io.BytesIO(image)) as decoded:
        rotated = decoded.rotate(-page["rotation"], expand=True)
        output = io.BytesIO()
        rotated.save(output, "JPEG", quality=94)
        return output.getvalue()


def _stage_copy(store, directory, copy):
    directory.mkdir(mode=0o700)
    pages = {}
    for index, page in enumerate(copy["pages"], 1):
        name = f"p{index:02}_vue.jpg"
        image = _read_page(store, page)
        _write(directory / name, image)
        pages[name] = _sha(image)
    _sync_directory(directory)
    return {"pages": pages}


def _stage(store, temporary, prepared, revision):
    initialiser = charger_module("initialiser")
    bareme = temporary / "bareme.json"
    base = temporary / "evaluation"
    _write_json(bareme, prepared["bareme"])
    identity = initialiser.initialiser_evaluation(base, bareme)
    dossier = {"version": 1, "evaluation_id": identity["evaluation_id"], "source_revision": revision,
               "assessment_variant": prepared["variant"], "copies_exclues": prepared["excluded"],
               "subject": prepared["texts"]["subject"], "correction": prepared["texts"]["reference"],
               "instructions": [*prepared["instructions"]["instructions"], *prepared["rules"]], "copies": {}}
    mapping = {"version": 1, "atelier_assessment_id": prepared["identifier"], "link_id": prepared["link_id"], "copies": {}}
    for code, copy in prepared["copies"].items():
        dossier["copies"][code] = _stage_copy(store, base / "01_pages" / code, copy)
        mapping["copies"][code] = copy["submission_id"]
    for source in prepared["sources"]:
        with _blob(store, source["digest"]).open("rb") as content:
            if hashlib.file_digest(content, "sha256").hexdigest() != source["digest"]:
                raise ValueError
    _write_json(base / REFERENCES / DOSSIER, dossier)
    _write_json(base / REFERENCES / LIAISON, mapping)
    for directory in (base / REFERENCES, base / "01_pages", base / "prive", base):
        _sync_directory(directory)
    return base, dossier, mapping["copies"]


def _check_excluded(expected, confirmed):
    if sorted(expected) != sorted(confirmed):
        raise HTTPException(409, "Confirmez individuellement chacune des copies laissées à traiter dans cet aperçu.")


def _check_revision(result, expected, confirmed):
    if result["revision"] != expected:
        raise HTTPException(409, "La préparation a changé. Reprenez l’aperçu.")
    if not result["readiness"]["ready"]:
        raise HTTPException(409, "Résolvez les éléments signalés dans l’aperçu.")
    _check_excluded([row["code"] for row in result["readiness"].get("excluded", [])], confirmed)


def _already_active(store, conn, identifier, revision, excluded):
    _assessment_exists(conn, identifier)
    link_id, instructions = _registry(conn, identifier)
    active = _active_circuit(store, conn, identifier, link_id)
    if active is None:
        return link_id, instructions, None
    if active["source_revision"] != revision:
        raise HTTPException(409, "Un circuit est déjà ouvert pour cette évaluation.")
    _check_excluded(active.get("copies_exclues", {}), excluded)
    return link_id, instructions, _active_status(store, conn, identifier, active, instructions)


@contextmanager
def _verrou_confirmation(store, identifier):
    path = store.config / f".verrou_preparation_circuit_{identifier}"
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags, 0o600), "rb+") as flux:
        fcntl.flock(flux, fcntl.LOCK_EX)
        yield


@router.post(URL + "/confirm")
def confirm(request: Request, identifier: int, payload: Confirmation):
    return ouvrir_preparation(request.app.state.store, identifier, payload.revision, payload.excluded)


def ouvrir_preparation(store, identifier, revision, excluded):
    # Vérifier l'existence avant de créer un verrou dont le nom dépend de la route.
    with store.transaction() as conn:
        _assessment_exists(conn, identifier)
    with verrou_espace(store), _verrou_confirmation(store, identifier):
        _reprendre_ajout(store, identifier)
        return _confirm(store, identifier, revision, excluded)


def _confirm(store, identifier, revision, excluded):
    with store.transaction() as conn:
        link_id, instructions, active = _already_active(store, conn, identifier, revision, excluded)
        if active:
            return active
        prepared, result = _preparation(store, conn, identifier, link_id, instructions)
        _check_revision(result, revision, excluded)
    target = _directory(store, identifier)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    initialiser = charger_module("initialiser")
    with tempfile.TemporaryDirectory(prefix=".preparation-", dir=target.parent) as temporary:
        try:
            base, dossier, copies = _stage(store, Path(temporary), prepared, revision)
            attestation = tuple(_sha(_local_file(base / REFERENCES / name)) for name in (DOSSIER, BAREME))
        except (initialiser.Refus, DocumentError, OSError, ValueError) as exc:
            raise HTTPException(409, "Une pièce ou une image n’a pas pu être préparée. Contrôlez les sources.") from exc
        with store.transaction(write=True) as conn:
            link_id, instructions, active = _already_active(store, conn, identifier, revision, excluded)
            if active:
                return active
            _, latest = _preparation(store, conn, identifier, link_id, instructions)
            _check_revision(latest, revision, excluded)
            conn.execute("""UPDATE circuit_preparation SET started=1,dossier_sha256=?,bareme_sha256=?
                            WHERE assessment_id=?""", (*attestation, identifier))
            conn.execute("DELETE FROM circuit_copy_source WHERE assessment_id=?", (identifier,))
            conn.executemany("INSERT INTO circuit_copy_source(assessment_id,code,submission_id,student_id) VALUES (?,?,?,?)",
                             ((identifier, code, copy["submission_id"], copy["student_id"])
                              for code, copy in prepared["copies"].items()))
        # Les liaisons sont durables avant le renommage. Une interruption avant celui-ci
        # laisse une préparation rejouable. La seconde transaction tient la source stable
        # jusqu'à la publication et départage aussi les confirmations concurrentes.
        with store.transaction(write=True) as conn:
            link_id, instructions, active = _already_active(store, conn, identifier, revision, excluded)
            if active:
                return active
            _, latest = _preparation(store, conn, identifier, link_id, instructions)
            _check_revision(latest, revision, excluded)
            if _mapped_copies(conn, identifier) != copies:
                raise HTTPException(409, "Les liaisons des copies ont changé. Reprenez l’aperçu.")
            base.rename(target)
            _sync_directory(target.parent)
            return _active_status(store, conn, identifier, dossier, instructions)


def _late_candidate(store, conn, identifier, payload):
    _assessment_exists(conn, identifier)
    link_id, instructions = _registry(conn, identifier)
    dossier = _active_circuit(store, conn, identifier, link_id)
    if dossier is None:
        raise HTTPException(409, "Ouvrez le poste avant d’ajouter une copie.")
    copies, candidates = _late_copies(store, conn, identifier, dossier)
    candidate = next((row for row in candidates if row["submission_id"] == payload.submission_id), None)
    if not candidate:
        raise HTTPException(409, "La copie est déjà ouverte ou n’est pas dans la file de cette évaluation.")
    if candidate["reason"]:
        raise HTTPException(409, candidate["reason"])
    if candidate["revision"] != payload.revision:
        raise HTTPException(409, "La copie ou le dossier a changé. Actualisez les contrôles.")
    code = candidate["code"]
    return code, copies[code], dossier, link_id, instructions


@router.post(URL + "/copies")
def ajouter_copie(request: Request, identifier: int, payload: AjoutCopie):
    store = request.app.state.store
    with verrou_espace(store):
        reprendre_publication(store, identifier)
        with store.transaction() as conn:
            code, copy, _, _, _ = _late_candidate(store, conn, identifier, payload)
    target = _directory(store, identifier)
    with tempfile.TemporaryDirectory(prefix=".ajout-", dir=target.parent) as temporary:
        stage = Path(temporary)
        try:
            projection = _stage_copy(store, stage / code, copy)
            with verrou_espace(store, exclusif=True), _verrou_confirmation(store, identifier):
                _reprendre_ajout(store, identifier)
                return _publier_ajout(store, identifier, payload, stage, target, projection)
        except (DocumentError, OSError, ValueError) as exc:
            raise HTTPException(409, "La copie n’a pas pu être ajoutée. Contrôlez ses pages et réessayez.") from exc


def _publier_ajout(store, identifier, payload, stage, target, projection):
    references = target / REFERENCES
    marqueur = references / INTENTION_AJOUT
    try:
        with store.transaction(write=True) as conn:
            code, copy, dossier, link_id, instructions = _late_candidate(store, conn, identifier, payload)
            pages = target / "01_pages"
            destination = pages / code
            if pages.is_symlink() or destination.exists() or destination.is_symlink():
                raise ValueError
            dossier["copies"][code] = projection
            mapping = {"version": 1, "atelier_assessment_id": identifier, "link_id": link_id,
                       "copies": {**_mapped_copies(conn, identifier), code: copy["submission_id"]}}
            intention = {"code": code, "avant": {}, "apres": {}}
            for name, data in ((DOSSIER, dossier), (LIAISON, mapping)):
                avant, apres = _local_file(references / name), (dump(data) + "\n").encode()
                for version, raw in (("avant", avant), ("apres", apres)):
                    _write(stage / f"{name}.{version}", raw)
                    intention[version][name] = _sha(raw)
            _write_json(stage / "intention.json", intention)
            _sync_directory(stage)
            stage.rename(marqueur)
            _sync_directory(references)
            _sync_directory(target.parent)
            _appliquer_intention(marqueur, code, "apres", _fichiers_intention(marqueur, intention, "apres"))
            conn.execute("INSERT INTO circuit_copy_source(assessment_id,code,submission_id,student_id) VALUES (?,?,?,?)",
                         (identifier, code, copy["submission_id"], copy["student_id"]))
            conn.execute("UPDATE circuit_preparation SET dossier_sha256=? WHERE assessment_id=?",
                         (intention["apres"][DOSSIER], identifier))
            reponse = {**_active_status(store, conn, identifier, dossier, instructions), "copy_added": code}
    except BaseException:
        _reprendre_ajout(store, identifier)
        raise
    _retirer_intention(marqueur)
    return reponse


def _fichiers_intention(marqueur, intention, version):
    fichiers = {name: _local_file(marqueur / f"{name}.{version}") for name in (LIAISON, DOSSIER)}
    if any(intention[version][name] != _sha(raw) for name, raw in fichiers.items()):
        raise ValueError
    return fichiers


def _appliquer_intention(marqueur, code, version, fichiers):
    references = marqueur.parent
    pages = references.parent / "01_pages"
    staging, destination = marqueur / code, pages / code
    presents = [path for path in (staging, destination) if path.exists()]
    if any(path.is_symlink() for path in (pages, staging, destination)) or len(presents) != 1 or not presents[0].is_dir():
        raise ValueError
    origine, cible = (staging, destination) if version == "apres" else (destination, staging)
    if origine.exists():
        origine.rename(cible)
    for name, raw in fichiers.items():
        emplacement = references / name
        if emplacement.is_symlink():
            raise ValueError
        if emplacement.exists() and _local_file(emplacement) == raw:
            continue
        temporaire = marqueur / ".remplacement"
        temporaire.unlink(missing_ok=True)
        _write(temporaire, raw)
        os.replace(temporaire, emplacement)
    for repertoire in (pages, marqueur, references):
        _sync_directory(repertoire)


def _retirer_intention(marqueur):
    # Retirer le marqueur par renommage. Un autre arrêt pendant le nettoyage ne laisse pas d’intention à moitié lisible.
    with tempfile.TemporaryDirectory(prefix=".ajout-termine-", dir=marqueur.parents[2]) as temporary:
        marqueur.rename(Path(temporary) / "intention")
        _sync_directory(marqueur.parent)


def _marqueur_ajout(store, identifier):
    return _directory(store, identifier) / REFERENCES / INTENTION_AJOUT


def _reprendre_ajout(store, identifier):
    marqueur = _marqueur_ajout(store, identifier)
    if not marqueur.exists() and not marqueur.is_symlink():
        return
    try:
        if marqueur.resolve() != marqueur.absolute() or not marqueur.is_dir():
            raise ValueError
        intention = _json_file(marqueur / "intention.json")
        code = intention["code"]
        if not isinstance(code, str) or not re.fullmatch(r"C[0-9]{3,15}", code):
            raise ValueError
        with store.transaction() as conn:
            inscrit = one(conn, "SELECT link_id,dossier_sha256 FROM circuit_preparation WHERE assessment_id=? AND started=1",
                          (identifier,))
            preuves = [version for version in ("avant", "apres") if intention[version][DOSSIER] == inscrit["dossier_sha256"]]
            if len(preuves) != 1:
                raise ValueError
            version, = preuves
            copies = _mapped_copies(conn, identifier)
        if (code in copies) != (version == "apres"):
            raise ValueError
        fichiers = _fichiers_intention(marqueur, intention, version)
        liaison = load(fichiers[LIAISON].decode())
        if liaison != {"version": 1, "atelier_assessment_id": identifier, "link_id": inscrit["link_id"], "copies": copies}:
            raise ValueError
        _appliquer_intention(marqueur, code, version, fichiers)
        _retirer_intention(marqueur)
    except (HTTPException, OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise HTTPException(409, "La publication interrompue de la copie ne peut pas être reprise. Vérifiez le dossier du poste.") from exc


def reprendre_publication(store, identifier):
    """Sous le verrou de l’espace et avant toute transaction SQLite, reprendre un ajout interrompu."""
    marqueur = _marqueur_ajout(store, identifier)
    if marqueur.exists() or marqueur.is_symlink():
        with _verrou_confirmation(store, identifier):
            _reprendre_ajout(store, identifier)


def reprendre_publications(store):
    """La sauvegarde a déjà pris le verrou exclusif de l’espace."""
    racine = store.root / "circuits"
    if racine.is_dir() and not racine.is_symlink():
        for dossier in racine.iterdir():
            if re.fullmatch(r"[1-9][0-9]{0,18}", dossier.name):
                reprendre_publication(store, int(dossier.name))
