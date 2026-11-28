"""Independent grading of one locked circuit copy through the Atelier API ledger."""

from contextlib import contextmanager
import hashlib
import hmac
from io import BytesIO
import json
import re
from secrets import token_hex

from fastapi import APIRouter, HTTPException, Request
from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import providers
from .api_pricing import api_cost, api_quote
from .circuit_runtime import charger_circuit, charger_module, verrou_espace
from .idempotency import Mutation, replay_job
from .jobs import budget, control, enqueue, held_for_preflight, job_public, micro, restored_provider_jobs, transition
from .operations import api_preflight_token, default_model, issued_api_preflight
from .provider_payload import CIRCUIT_VERIFY, contract_fingerprint, validate_payload
from .store import audit, load

router = APIRouter()
QUALIFICATION = "circuit_verify_qualification"
WITNESS_ID = "Q1-C1"
LIMIT_REFERENCES = 200_000
LIMIT_RESULT = providers.MAX_RESPONSE_BYTES
PAGE_NAME = re.compile(r"p([0-9]{2})_vue\.jpg")
SHA = re.compile(r"[a-f0-9]{64}")
BASE_ROUTE = "/assessments/{identifier}/circuit"
CANCEL_STATES = {"queued", "paused"}
ACTIVE_STATES = {"queued", "running", "paused", "cancelling", "pausing"}
DECIMAL_RESERVE = r"^(?:[0-9]{1,6}(?:\.[0-9]{1,6})?|\.[0-9]{1,6})$"


def circuit_base(store, identifier, *, conn=None):
    from .circuit_preparation import circuit_base as find_circuit

    return find_circuit(store, identifier, conn=conn)


@contextmanager
def transaction_verification(store, identifier, *, write=False):
    from .circuit_preparation import reprendre_publication

    with verrou_espace(store):
        reprendre_publication(store, identifier)
        with store.transaction(write=write) as conn:
            yield conn


@contextmanager
def circuit_depot(store, identifier, base):
    try:
        yield charger_circuit(store, identifier, base)
    except charger_module("modele").Refus as erreur:
        raise HTTPException(409, str(erreur)) from None


class QuoteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(pattern=r"^[A-Za-z0-9_.:/-]{1,160}$")

    @field_validator("estimate", "fallback_estimate", check_fields=False)
    @classmethod
    def normalize_estimate(cls, value):
        return "0" + value if value and value.startswith(".") else value


class Quote(QuoteModel):
    estimate: str = Field(pattern=DECIMAL_RESERVE)


class PreviewQuote(QuoteModel):
    estimate: str | None = Field(default=None, pattern=DECIMAL_RESERVE)
    fallback_estimate: str | None = Field(default=None, pattern=DECIMAL_RESERVE)


class Confirmation(Quote):
    preview_token: str = Field(pattern=r"^[a-f0-9]{96}$")


class JobSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    job_id: int = Field(ge=1)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    return charger_module("journal").octets_canoniques(value)


def read_private_path(path, maximum):
    journal = charger_module("journal")
    try:
        return journal.lire_fichier_prive(path, maximum)
    except journal.Refus as erreur:
        raise HTTPException(409, str(erreur)) from None


def masked_page(raw):
    try:
        with Image.open(BytesIO(raw), formats=["JPEG"]) as original:
            if original.width * original.height > 25_000_000:
                raise ValueError
            image = original.convert("RGB")
        output = BytesIO()
        image.save(output, format="JPEG", quality=95)
        return output.getvalue(), image.size
    except (ValueError, OSError, Image.DecompressionBombError):
        raise HTTPException(409, "Une page de la copie ne constitue pas un JPEG exploitable.") from None


def witness():
    image = Image.new("RGB", (480, 250), "white")
    ImageDraw.Draw(image).text((40, 74), "x + 3 = 5\nx = 2", fill="black", font_size=28)
    output = BytesIO()
    image.save(output, "JPEG")
    raw = output.getvalue()
    payload = {"subject": "Résoudre x + 3 = 5.", "correction": "x = 2.",
               "instructions": ["Attribuer le maximum si la bonne valeur est visible sur la copie."],
               "questions": [{"id": "Q1", "max_unites": 4,
                              "criteres": [{"id": WITNESS_ID, "max_unites": 4, "attendu": "x = 2"}]}],
               "unite_en_points": 0.25, "page_numbers": [1]}
    return {"payload": payload, "images": [raw], "sizes": [image.size],
            "pages": [{"name": "temoin-fictif.jpg", "page_pdf": 1, "sha256": digest(raw)}],
            "references": {}, "scope": {"temoin": digest(canonical([digest(raw), payload]))}}


def rules(bareme):
    questions = []
    for question in bareme["questions"]:
        clean = {"id": question["id"], "max_unites": question["max_unites"], "criteres": []}
        for critere in question["criteres"]:
            attendu = critere.get("attendu", "")
            consignes = critere.get("consignes", "")
            if not isinstance(attendu, str) or not isinstance(consignes, str):
                raise ValueError
            el = {"id": critere["id"], "max_unites": critere["max_unites"], "attendu": attendu}
            if consignes:
                el["consignes"] = consignes
            if "valeurs_unites" in critere:
                el["valeurs_unites"] = critere["valeurs_unites"]
            clean["criteres"].append(el)
        questions.append(clean)
    return questions


def locked_copy(store, identifier, copy, *, circuit=None, base=None, fiche=None):
    modele = charger_module("modele")
    if not modele.COPIE.fullmatch(copy):
        raise HTTPException(404, "Cette copie n’existe pas.")
    try:
        if circuit is None:
            if base is None:
                base = circuit_base(store, identifier)
            circuit = charger_circuit(store, identifier, base)
        base = circuit.base
        if fiche is None:
            fiche = circuit.fiche_verification(copy)
    except modele.Refus as erreur:
        raise HTTPException(409, str(erreur)) from None
    except (OSError, KeyError, ValueError):
        raise HTTPException(409, "Les données de notation sont illisibles. Vérifiez l’évaluation.") from None
    try:
        manifeste = json.loads(read_private_path(base / "00_references" / "dossier_circuit.json", LIMIT_REFERENCES))
        if (not isinstance(manifeste, dict) or type(manifeste["version"]) is not int or manifeste["version"] != 1
                or manifeste["evaluation_id"] != fiche["evaluation_id"] or not SHA.fullmatch(manifeste["source_revision"])):
            raise ValueError
        page_digests = manifeste["copies"][copy]["pages"]
        if not isinstance(page_digests, dict) or not 1 <= len(page_digests) <= providers.MAX_IMAGES:
            raise ValueError
        if not all(PAGE_NAME.fullmatch(name) and SHA.fullmatch(revision) for name, revision in page_digests.items()):
            raise ValueError
        if not all(isinstance(manifeste[key], str) and manifeste[key].strip() for key in ("subject", "correction")):
            raise ValueError
        instructions = manifeste["instructions"]
        if not isinstance(instructions, list) or not all(isinstance(entry, str) for entry in instructions):
            raise ValueError
        questions = rules(circuit.bareme)
        if len(circuit.criteres) > 500 or any(len(code) > 140 for code in circuit.criteres):
            raise ValueError
    except (ValueError, TypeError, KeyError, RecursionError):
        raise HTTPException(409, "Le manifeste des pièces, des pages masquées ou du barème est incohérent.") from None

    pages, images, sizes = [], [], []
    byte_count = 0
    for name, expected in sorted(page_digests.items()):
        page = int(PAGE_NAME.fullmatch(name)[1])
        raw = read_private_path(base / "01_pages" / copy / name, providers.MAX_IMAGE_BYTES)
        if digest(raw) != expected or not page:
            raise HTTPException(409, "Une page masquée a changé depuis la préparation.")
        image, size = masked_page(raw)
        byte_count += len(image)
        if byte_count > providers.MAX_IMAGE_BYTES:
            raise HTTPException(409, "Les images masquées dépassent la taille d’un appel.")
        images.append(image)
        sizes.append(size)
        pages.append({"name": name, "sha256": expected, "page_pdf": page})
    payload = {"subject": manifeste["subject"], "correction": manifeste["correction"],
               "instructions": instructions, "questions": questions,
               "unite_en_points": circuit.bareme["unite_en_points"], "page_numbers": [page["page_pdf"] for page in pages]}
    try:
        validate_payload(CIRCUIT_VERIFY, payload)
        if len(canonical(payload)) > LIMIT_REFERENCES:
            raise ValueError
    except (providers.ProviderError, ValueError):
        raise HTTPException(409, "Les références ne constituent pas un contexte de vérification admissible.") from None
    references = {name: digest(canonical(value)) for name, value in (
        ("subject", payload["subject"]), ("correction", payload["correction"]), ("instructions", instructions),
        ("bareme", circuit.bareme))}
    scope = {"fiche": fiche, "version": manifeste["source_revision"], "payload": digest(canonical(payload)),
             "pages": pages, "images": [digest(image) for image in images]}
    return {"payload": payload, "images": images, "sizes": sizes, "pages": pages,
            "references": references, "scope": scope}


def context(store, identifier, copy, *, base=None):
    return witness() if copy is None else locked_copy(store, identifier, copy, base=base)


def account_for(store):
    try:
        profile = providers.provider_account_preview(store.config, "openai")
        identity = providers.provider_identity(store.config, "openai")
        if identity and providers.account_stamp(identity) != profile["stamp"]:
            raise providers.ProviderError("auth", "La connexion OpenAI a changé.")
        project = profile["label"].split(" · ")[0].removeprefix("Projet ") if profile["label"].startswith("Projet ") else None
        return {**profile, "configured": identity is not None, "project": project}, identity
    except providers.ProviderError:
        return {"label": "Connexion API indisponible", "stamp": None, "configured": False, "project": None}, None


def qualified_models(conn, identity):
    if identity is None:
        return []
    rows = conn.execute("""SELECT DISTINCT model FROM job WHERE kind=? AND state='succeeded'
        AND json_extract(payload,'$.identity')=? AND json_extract(payload,'$.contract')=?
        AND json_extract(result,'$.qualified')=1 ORDER BY model""", (QUALIFICATION, identity, contract_fingerprint(CIRCUIT_VERIFY)))
    return [row["model"] for row in rows]


def public_job(conn, row, base, *, resultat_ecarte=False):
    event = conn.execute("""SELECT data FROM audit WHERE kind='provider_attempt' AND entity=?
                         ORDER BY id DESC LIMIT 1""", (row["id"],)).fetchone()
    public = job_public(dict(row))
    cancellable = row["state"] in CANCEL_STATES
    return {**{key: public[key] for key in ("id", "model", "state", "estimate", "calculated_cost_usd",
                                           "consumption_unknown", "error")},
            "cost_estimate": (public.get("pricing") or {}).get("cost_usd"),
            "receipt": load(event["data"]) if event else None, "deposit_pending": not resultat_ecarte and pending(base, row),
            "late_response": isinstance(public["result"], dict) and public["result"].get("late_response") is True,
            "resultat_ecarte": resultat_ecarte,
            "can_cancel": cancellable,
            "restored_provider_hold": cancellable and held_for_preflight(row, restored_provider_jobs(conn))}


def latest(conn, identifier, copy):
    return conn.execute("""SELECT * FROM job WHERE kind=? AND json_extract(payload,'$.assessment_id')=?
        AND json_extract(payload,'$.copy') IS ? ORDER BY id DESC LIMIT 1""",
        (QUALIFICATION if copy is None else CIRCUIT_VERIFY, identifier, copy)).fetchone()


def check_session(request):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "Ouvrez le poste enseignant depuis l’Atelier local.")
    return request.app.state.store


def state(request, identifier, copy):
    store = check_session(request)
    account, identity = account_for(store)
    with transaction_verification(store, identifier) as conn:
        home = circuit_base(store, identifier, conn=conn)
        reason = None
        fiche = None
        evaluation_id = None
        if copy is not None:
            try:
                circuit = charger_circuit(store, identifier, home)
                evaluation_id = circuit.identite["evaluation_id"]
                fiche = circuit.fiche_verification(copy)
            except charger_module("modele").Refus as error:
                reason = str(error)
        model = default_model(conn, "openai", "verify")["model"]
        qualified = qualified_models(conn, identity)
        job = latest(conn, identifier, copy)
        ecarte = bool(job and fiche and load(job["payload"])["scope"]["fiche"] != fiche)
        return {"provider": "openai", "account": account, "model": model, "models": sorted(set([model] if model else []) | set(qualified)),
                "qualified_models": qualified, "budget": budget(conn), "available": reason is None, "reason": reason,
                "evaluation_id": evaluation_id,
                "job": public_job(conn, job, home, resultat_ecarte=ecarte) if job else None}


@router.get(BASE_ROUTE + "/verification-queue")
def verification_queue(request: Request, identifier: int):
    store = check_session(request)
    with transaction_verification(store, identifier) as conn:
        home = circuit_base(store, identifier, conn=conn)
        with circuit_depot(store, identifier, home) as circuit, circuit.lecture_coherente():
            circuit.exiger_journal_valide()
            dossier = json.loads(read_private_path(home / "00_references" / "dossier_circuit.json", LIMIT_REFERENCES))
            codes = []
            for copy in sorted(dossier["copies"]):
                try:
                    fiche = circuit.fiche_verification(copy)
                    if circuit.confrontation(copy) is not None or circuit.resultat_ia_a_preserver(copy):
                        continue
                except charger_module("modele").Refus:
                    continue
                job = latest(conn, identifier, copy)
                if job and (job["state"] in ACTIVE_STATES
                            or (load(job["payload"])["scope"]["fiche"] == fiche
                                and (pending(home, job) or job["state"] in {"succeeded", "outcome_unknown"}))):
                    continue
                codes.append(copy)
            return {"evaluation_id": circuit.identite["evaluation_id"], "codes": codes}


def preflight(request, identifier, copy, proposal, *, confirmation=False):
    store = check_session(request)
    with transaction_verification(store, identifier, write=True) as conn:
        home = circuit_base(store, identifier, conn=conn)
        replay = None
        if confirmation:
            replay = Mutation.for_request(proposal.preview_token, ["circuit-verify", identifier, copy], proposal.model_dump(), "job")
            previous = replay_job(conn, replay)
            if previous is not None:
                row = conn.execute("SELECT * FROM job WHERE id=?", (previous["id"],)).fetchone()
                return public_job(conn, row, home)
        support = context(store, identifier, copy, base=home)
        if copy is not None:
            modele = charger_module("modele")
            try:
                charger_circuit(store, identifier, home).reconcilier(copy)
            except modele.Refus as erreur:
                raise HTTPException(409, str(erreur)) from None
        account, identity = account_for(store)
        figures = budget(conn)
        pricing = api_quote(proposal.model, CIRCUIT_VERIFY, support["payload"], support["sizes"])
        cost = pricing["cost_usd"]
        estimate = proposal.estimate
        if estimate is None:
            estimate = cost or proposal.fallback_estimate
            if estimate is None:
                raise HTTPException(422, "Le chiffrage est indisponible pour ce modèle. Indiquez le budget à réserver pour cet envoi.")
        last = latest(conn, identifier, copy)
        courant = last is not None and load(last["payload"])["scope"] == support["scope"]
        blocker = None
        if not identity:
            blocker = "Configurez un projet API commercial dans les paramètres."
        elif copy is not None and proposal.model not in qualified_models(conn, identity):
            blocker = "Qualifiez ce modèle pour la vérification à l’aveugle sur le témoin fictif."
        elif last is not None and (last["state"] in ACTIVE_STATES
                                   or (copy is not None and last["state"] == "succeeded" and courant)):
            blocker = "Une tâche est déjà en cours ou un résultat courant a déjà été déposé."
        elif courant and pending(home, last):
            blocker = "Une réponse reçue peut être déposée sans nouvel appel."
        elif micro(estimate) <= 0 or micro(estimate) > micro(figures["remaining"]):
            blocker = "Le plafond actuel ne couvre pas cette réserve."
        elif cost is not None and micro(estimate) < micro(cost):
            blocker = "Augmentez la réserve pour couvrir l’estimation tarifaire."
        if copy is not None and (home / "03_corrections" / copy / "decisions_finales.json").exists():
            blocker = "Un résultat de vérification a déjà été déposé pour cette copie."
        contract = contract_fingerprint(CIRCUIT_VERIFY)
        values = ["circuit-verify", identifier, copy, support["scope"], contract, account["stamp"], proposal.model, estimate]
        if not confirmation:
            nonce = token_hex(16)
            token = nonce + api_preflight_token(store, values, figures, nonce)
            issued_api_preflight(conn, token, issue=True)
            return {"model": proposal.model, "estimate": estimate, "preview_token": token, "account": account,
                    "budget": figures, "pages": support["pages"], "references": support["references"],
                    "cost_estimate": cost, "maximum_sends": 1, "send_blocker": blocker}
        token = proposal.preview_token
        nonce = token[:32]
        if not hmac.compare_digest(api_preflight_token(store, values, figures, nonce), token[32:]):
            raise HTTPException(409, "Le périmètre, le projet ou le budget a changé. Préparez un nouvel aperçu.")
        if blocker:
            raise HTTPException(409, blocker)
        issued_api_preflight(conn, token)
        entry = {"assessment_id": identifier, "copy": copy, "scope": support["scope"], "contract": contract,
                 "identity": identity, "pricing": pricing, "single_send": True, "preview_nonce": nonce}
        task = enqueue(conn, QUALIFICATION if copy is None else CIRCUIT_VERIFY, None, entry, "openai", proposal.model, estimate)
        replay.record(conn, task["id"])
        return public_job(conn, conn.execute("SELECT * FROM job WHERE id=?", (task["id"],)).fetchone(), home)


@router.get(BASE_ROUTE + "/verification/{copie}")
def copy_state(request: Request, identifier: int, copie: str):
    return state(request, identifier, copie)


@router.post(BASE_ROUTE + "/verification/{copie}/preview")
def copy_preview(request: Request, identifier: int, copie: str, proposal: PreviewQuote):
    return preflight(request, identifier, copie, proposal)


@router.post(BASE_ROUTE + "/verification/{copie}/confirm", status_code=202)
def copy_confirm(request: Request, identifier: int, copie: str, proposal: Confirmation):
    return preflight(request, identifier, copie, proposal, confirmation=True)


@router.get(BASE_ROUTE + "/verification-qualification")
def qualification_state(request: Request, identifier: int):
    return state(request, identifier, None)


@router.post(BASE_ROUTE + "/verification-qualification/preview")
def qualification_preview(request: Request, identifier: int, proposal: Quote):
    return preflight(request, identifier, None, proposal)


@router.post(BASE_ROUTE + "/verification-qualification/confirm", status_code=202)
def qualification_confirm(request: Request, identifier: int, proposal: Confirmation):
    return preflight(request, identifier, None, proposal, confirmation=True)


@router.post(BASE_ROUTE + "/verification/{copie}/deposit")
def copy_deposit(request: Request, identifier: int, copie: str, proposal: JobSelection):
    store = check_session(request)
    with transaction_verification(store, identifier, write=True) as conn:
        home = circuit_base(store, identifier, conn=conn)
        job = latest(conn, identifier, copie)
        if not job or job["id"] != proposal.job_id:
            raise HTTPException(409, "La réponse ne correspond pas à la dernière vérification de cette copie.")
        if job["state"] == "succeeded":
            return public_job(conn, job, home)
        if not pending(home, job):
            raise HTTPException(409, "Aucun dépôt de résultat n’est en attente.")
        entry = load(job["payload"])
        with circuit_depot(store, identifier, home) as circuit:
            stage = circuit.lire_reception_ia(copie, job["id"], digest(canonical(entry["scope"])), limite=LIMIT_RESULT)
        deposited = apply_result(store, conn, dict(job), entry, stage, base=home)
        cost = api_cost(entry.get("pricing"), stage["usage"], reported_model=stage["model"], service_tier=stage["service_tier"])
        charge = micro(cost) if cost is not None else job["estimate"]
        if job["state"] == "outcome_unknown":
            from .worker import record_late_attempt

            record_late_attempt(conn, dict(job), dict(job), result=stage)
            job = conn.execute("SELECT * FROM job WHERE id=?", (job["id"],)).fetchone()
        transition(conn, job["id"], "succeeded", result={**deposited, "calculated_cost_usd": cost},
                   usage=stage["usage"], charge=charge - job["charged"])
        audit(conn, "circuit_deposit_resume", job["id"], deposited)
        completed = conn.execute("SELECT * FROM job WHERE id=?", (job["id"],)).fetchone()
        return public_job(conn, completed, home)


def cancel_reservation(request, identifier, copy, job_id):
    store = check_session(request)
    with transaction_verification(store, identifier, write=True) as conn:
        home = circuit_base(store, identifier, conn=conn)
        job = latest(conn, identifier, copy)
        if not job or job["id"] != job_id:
            raise HTTPException(409, "La réservation ne correspond pas à la dernière vérification.")
        if job["state"] == "cancelled":
            return public_job(conn, job, home)
        if job["state"] not in CANCEL_STATES:
            raise HTTPException(409, "Cette réservation a déjà été prise en charge. Consultez son statut.")
        control(conn, job_id, "cancel")
        cancelled = conn.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
        return public_job(conn, cancelled, home)


@router.post(BASE_ROUTE + "/verification/{copie}/cancel")
def copy_cancel(request: Request, identifier: int, copie: str, proposal: JobSelection):
    return cancel_reservation(request, identifier, copie, proposal.job_id)


@router.post(BASE_ROUTE + "/verification-qualification/cancel")
def qualification_cancel(request: Request, identifier: int, proposal: JobSelection):
    return cancel_reservation(request, identifier, None, proposal.job_id)


def staged_path(base, job_id):
    return charger_module("modele").Circuit.chemin_reception_ia(base, job_id)


def pending(base, job):
    if job["kind"] != CIRCUIT_VERIFY or job["state"] not in {"failed", "outcome_unknown"}:
        return False
    path = staged_path(base, job["id"])
    return path.is_file() and not path.is_symlink()


def current_scope(store, conn, entry):
    # Qualification never accesses school material.
    if entry["contract"] != contract_fingerprint(CIRCUIT_VERIFY):
        return False
    identifier, copy = entry["assessment_id"], entry["copy"]
    base = circuit_base(store, identifier, conn=conn) if copy is not None else None
    return context(store, identifier, copy, base=base)["scope"] == entry["scope"]


def inference(store, job, entry, before_send):
    identifier, copy = entry["assessment_id"], entry["copy"]
    if copy is None:
        support = witness()
    else:
        with transaction_verification(store, identifier) as conn:
            base = circuit_base(store, identifier, conn=conn)
            support = locked_copy(store, identifier, copy, base=base)
    if support["scope"] != entry["scope"] or job["provider"] != "openai":
        raise HTTPException(409, "Le périmètre de vérification a changé.")
    return providers.infer(store.config, "openai", job["model"], CIRCUIT_VERIFY, support["payload"], support["images"],
                           expected_identity=entry["identity"], before_request=before_send)


def validate_result(response, support):
    criteres = response["criteres"]
    limits = {critere["id"]: critere for question in support["payload"]["questions"] for critere in question["criteres"]}
    pages = set(support["payload"]["page_numbers"])
    if len(criteres) != len(limits) or {critere["id"] for critere in criteres} != set(limits):
        raise HTTPException(409, "La réponse ne couvre pas exactement les critères du barème.")
    review = []
    for item in criteres:
        statut, units, page = item["statut"], item["unites"], item["page_pdf"]
        spec = limits[item["id"]]
        maximum = spec["max_unites"]
        if page is not None and page not in pages:
            raise HTTPException(409, "La réponse désigne une page qui n’a pas été envoyée.")
        if statut == "a_verifier" and units is None:
            review.append(item["id"])
            continue
        if (type(units) is not int or not 0 <= units <= maximum
                or "valeurs_unites" in spec and units not in spec["valeurs_unites"]
                or statut in {"incorrect", "non_traite"} and units != 0
                or statut == "valide" and units != maximum
                or statut == "partiel" and not 0 < units < maximum or statut == "a_verifier"
                or units > 0 and (page is None or not item["preuve"] or not item["preuve"].strip())):
            raise HTTPException(409, "Les unités, le statut ou la preuve d’un critère sont incohérents.")
    return review


def apply_result(store, conn, job, entry, result, *, base=None):
    identifier, copy = entry["assessment_id"], entry["copy"]
    if copy is None:
        support = witness()
        criteria = result["result"]["criteres"]
        if (support["scope"] != entry["scope"] or validate_result(result["result"], support)
                or criteria[0]["unites"] != 4 or "x=2" not in re.sub(r"[\s$]", "", criteria[0]["preuve"]).casefold()):
            raise HTTPException(409, "Le modèle ne réussit pas le témoin fictif de qualification.")
        return {"qualified": True}

    if base is None:
        base = circuit_base(store, identifier, conn=conn)
    with circuit_depot(store, identifier, base) as circuit:
        def preparer(fiche):
            support = locked_copy(store, identifier, copy, circuit=circuit, fiche=fiche)
            if support["scope"] != entry["scope"] or entry["contract"] != contract_fingerprint(CIRCUIT_VERIFY):
                raise HTTPException(409, "Le périmètre a changé après le départ de la requête.")
            review = validate_result(result["result"], support)
            if review:
                identifiers = ", ".join(review[:10])
                raise HTTPException(409, f"Critères indéterminés ({len(review)}) · {identifiers}. Relisez le scan avant un nouveau prévol.")
            result_file = {**support["scope"]["fiche"], "criteres": result["result"]["criteres"]}
            raw = canonical(result_file)
            metrics = {"job_id": job["id"], "provider": "openai", "model": job["model"],
                       "request_id": result.get("request_id"), "response_id": result.get("response_id"),
                       "empreinte_resultat": digest(raw), "portee": digest(canonical(entry["scope"]))}
            local = {key: result.get(key) for key in ("result", "usage", "model", "service_tier", "request_id", "response_id",
                                                       "http_status", "terminal_status", "schema_validated", "received_at")}
            return raw, local, metrics

        return circuit.deposer_resultat_ia(copy, preparer, limite=LIMIT_RESULT)
