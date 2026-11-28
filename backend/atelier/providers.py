"""Explicit Responses API and ChatGPT plan usage adapters."""

import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from uuid import uuid4

import httpx
from pydantic import ValidationError

from . import provider_siwc
from .provider_payload import (CIRCUIT_VERIFY, SCHEMAS, StructuredGrading, contract_fingerprint,
                               contract_versions, prompt_and_format, structured_grade,
                               validate_payload)
from .provider_storage import INITIAL_REVISION, ProviderError, load_record, record_lock, require_revision, save_record

API_URL = "https://api.openai.com/v1"
BILLING_URL = "https://platform.openai.com/settings/organization/billing/overview"
API_RECORD = "openai.json"
QUALIFICATIONS = "qualifications.json"
MAX_RESPONSE_BYTES = 2_000_000
MAX_IMAGES = 12
MAX_IMAGE_BYTES = 25 * 1024 * 1024
API_MAX_OUTPUT_TOKENS = 5000

CREDIT_ERRORS = {
    "credit_balance_exhausted", "insufficient_quota", "billing_hard_limit_reached",
    "organization_spend_limit_exceeded", "project_spend_limit_exceeded",
    "organization_usage_limit_exceeded", "usage_limit_reached", "chatgpt_usage_limit_reached",
    "subscription_sharing_usage_limit_exceeded",
}


def _provider_name(provider):
    names = {"openai": "openai", "api": "openai", "chatgpt": "chatgpt", "siwc": "chatgpt"}
    if not isinstance(provider, str) or provider not in names:
        raise ProviderError("invalid_input", "Connexion IA inconnue.")
    return names[provider]


def _http_client():
    return httpx.Client(timeout=httpx.Timeout(120, connect=10), trust_env=False,
                        follow_redirects=False)


def _service_command(args, *, input_text=None):
    try:
        return subprocess.run(args, input=input_text, capture_output=True, text=True,
                              timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _secret_service_available():
    if not shutil.which("secret-tool") or not shutil.which("busctl"):
        return False
    status = _service_command([
        "busctl", "--user", "get-property", "org.freedesktop.secrets",
        "/org/freedesktop/secrets/aliases/default", "org.freedesktop.Secret.Collection", "Locked",
    ])
    return bool(status and status.returncode == 0 and status.stdout.strip() == "b false")


def _keyring_args(root, slot):
    installation = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()
    return ["application", "atelier-correction", "installation", installation, "slot", slot]


def _keyring(root, command, slot, *, value=None):
    args = ["secret-tool", command]
    if command == "store":
        args.append("--label=Atelier de correction — clé API OpenAI")
    return _service_command(args + _keyring_args(root, slot), input_text=value)


def _set_api(root, settings):
    with record_lock(root, API_RECORD):
        current = load_record(root, API_RECORD)
        require_revision(settings.get("revision"), current.get("revision", INITIAL_REVISION))
        old_slot = current.get("keyring_slot")
        if settings.get("action") == "disconnect":
            if current.get("disabled"):
                return
            save_record(root, API_RECORD, {"disabled": True, "revision": uuid4().hex})
            if old_slot:
                _keyring(root, "clear", old_slot)
            return
        api_key = settings.get("api_key")
        if api_key is not None:
            if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]{1,512}", api_key.strip()):
                raise ProviderError("invalid_input", "Clé API vide ou invalide.")
            api_key = api_key.strip()
        values = {key: settings[key] for key in ("project", "organization") if key in settings}
        if any(value is not None and (not isinstance(value, str) or
               not re.fullmatch(r"[A-Za-z0-9_.-]{0,128}", value)) for value in values.values()):
            raise ProviderError("invalid_input", "Projet ou organisation API invalide.")
        if api_key is None and all(key in current and current[key] == value for key, value in values.items()):
            return
        current.update(values)
        if api_key is not None:
            current.pop("api_key", None)
            current.pop("keyring_slot", None)
            current.pop("disabled", None)
            if _secret_service_available():
                slot = uuid4().hex
                stored = _keyring(root, "store", slot, value=api_key)
                if stored is not None and stored.returncode == 0:
                    current["keyring_slot"] = slot
            if not current.get("keyring_slot"):
                current["api_key"] = api_key
        current["revision"] = uuid4().hex
        save_record(root, API_RECORD, current)
        if old_slot and old_slot != current.get("keyring_slot"):
            _keyring(root, "clear", old_slot)


def configure_provider(config_dir: Path, settings: dict) -> dict:
    provider = _provider_name(settings.get("provider", "openai"))
    action = settings.get("action", "configure")
    revision = settings.get("revision")
    if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{32}", revision)):
        raise ProviderError("invalid_input", "Version de la connexion invalide.")
    if provider == "openai" and action in {"configure", "disconnect"}:
        _set_api(config_dir, settings)
    elif provider == "chatgpt" and action == "disconnect":
        provider_siwc.disconnect(config_dir, settings.get("account_id"), revision=revision)
    elif provider == "chatgpt" and action == "select":
        provider_siwc.select_account(config_dir, settings.get("account_id"), revision=revision)
    else:
        raise ProviderError("invalid_input", "Action indisponible pour cette connexion.")
    return provider_status(config_dir)


def _api_profile(root, data=None):
    if data is None:
        data = load_record(root, API_RECORD)
    if data.get("disabled"):
        return "", None, None
    project = data.get("project", os.getenv("OPENAI_PROJECT_ID"))
    org = data.get("organization", os.getenv("OPENAI_ORGANIZATION"))
    slot = data.get("keyring_slot")
    if slot:
        if not _secret_service_available():
            raise ProviderError("auth", "Déverrouillez le trousseau contenant la clé API.")
        result = _keyring(root, "lookup", slot)
        if not result or result.returncode or not result.stdout.strip():
            raise ProviderError("auth", "La clé API n'est pas accessible dans le trousseau.")
        return result.stdout.strip(), project, org
    return data.get("api_key", os.getenv("OPENAI_API_KEY", "")).strip(), project, org


def _api_identity(profile):
    api_key, project, organization = profile
    return hashlib.sha256(json.dumps([api_key, project, organization]).encode()).hexdigest() if api_key else None


def provider_identity(config_dir: Path, provider: str):
    if _provider_name(provider) == "chatgpt":
        return provider_siwc.account_identity(config_dir)
    return _api_identity(_api_profile(config_dir))


def _qualified(config_dir, identity):
    if not identity:
        return {}
    result = {}
    records = load_record(config_dir, QUALIFICATIONS).get(identity, {})
    for model, capabilities in records.items():
        current = {}
        for capability, record in capabilities.items():
            structured = capability in {"grade_structured", "verify_structured"}
            kind = capability.removesuffix("_structured") if structured else capability
            if (record["prompt_version"], record["schema_version"]) != contract_versions(structured):
                continue
            if (structured or capability == "student_summary") and record.get("contract_stamp") != contract_fingerprint(
                kind, structured=structured
            ):
                continue
            current[capability] = record
        if current:
            result[model] = current
    return result


def provider_status(config_dir: Path) -> dict:
    api_error = None
    revision = None
    try:
        data = load_record(config_dir, API_RECORD)
        revision = data.get("revision", INITIAL_REVISION)
        api_profile = _api_profile(config_dir, data)
    except ProviderError as error:
        api_profile = "", None, None
        api_error = str(error)
    api_key, project, organization = api_profile
    chatgpt = provider_siwc.status(config_dir)
    chatgpt["qualified"] = _qualified(config_dir, provider_siwc.account_identity(config_dir))
    return {
        "openai": {"configured": bool(api_key), "project": project, "organization": organization, "revision": revision,
                   "balance": None, "billing_url": BILLING_URL, "error": api_error,
                   "qualified": _qualified(config_dir, _api_identity(api_profile))},
        "chatgpt": chatgpt,
    }


def account_stamp(identity):
    return hashlib.sha256(("atelier-account-preview:" + identity).encode()).hexdigest()


def provider_account_preview(config_dir, provider):
    if provider == "openai":
        key, project, organization = profile = _api_profile(config_dir)
        identity = _api_identity(profile)
        if key:
            label = " · ".join(part for part in (f"Projet {project}" if project else "",
                                                 f"Organisation {organization}" if organization else "") if part)
            return {"label": label or f"Clé API …{identity[-8:]}", "stamp": account_stamp(identity)}
    else:
        status = provider_siwc.status(config_dir)
        identifier = status["active_account"]
        if status["configured"]:
            selected = next(account for account in status["accounts"] if account["id"] == identifier)
            return {"label": selected["email"] or f"Compte ChatGPT …{identifier[-8:]}",
                    "stamp": account_stamp(identifier)}
    return {"label": "Aucun compte configuré", "stamp": None}


def start_chatgpt_signin(config_dir: Path, account_id=None):
    return provider_siwc.start_browser_signin(config_dir, account_id)


def _headers(config_dir, provider, expected_identity=None):
    if provider == "openai":
        api_key, project, org = profile = _api_profile(config_dir)
        if not api_key:
            raise ProviderError("auth", "Renseignez une clé du projet API.")
        identity = _api_identity(profile)
        headers = {"Authorization": f"Bearer {api_key}"}
        if project:
            headers["OpenAI-Project"] = project
        if org:
            headers["OpenAI-Organization"] = org
    else:
        token, identity = provider_siwc.access_credentials(config_dir)
        headers = {"Authorization": f"Bearer {token}"}
    if expected_identity is not None and identity != expected_identity:
        raise ProviderError("auth", "La connexion a changé depuis la mise en file. Relancez avec le compte choisi.")
    return headers, identity


def _retry_after(headers):
    value = headers.get("retry-after", "")
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - datetime.now(timezone.utc).timestamp()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0, math.ceil(seconds)) if math.isfinite(seconds) else None


def _usage(data):
    if not isinstance(data, dict):
        return None
    def counters(source, names):
        # Null marks a malformed reported field; never store its untrusted contents.
        return {name: source[name] if type(source[name]) is int and source[name] >= 0 else None
                for name in names if name in source}

    usage = counters(data, ("input_tokens", "output_tokens", "total_tokens"))
    for name in ("input_tokens", "output_tokens"):
        if usage.get(name) is None:
            usage.pop(name, None)  # Qualification requires both valid primary counters.
    for key, names in (("input_tokens_details", ("cached_tokens", "cache_write_tokens")),
                       ("output_tokens_details", ("reasoning_tokens",))):
        if key in data:
            usage[key] = counters(data[key], names) if isinstance(data[key], dict) else None
    inputs = data.get("input_tokens_details")
    if isinstance(inputs, dict) and "cache_write_tokens_details" in inputs:
        split = inputs["cache_write_tokens_details"]
        usage["input_tokens_details"]["cache_write_tokens_details"] = (
            counters(split, ("ttl_30m_tokens", "ttl_12h_tokens")) if isinstance(split, dict) else None
        )
    return usage or None


def _remote_error(status, data, headers, usage=None):
    message = data.get("error") if isinstance(data, dict) else None
    details = message if isinstance(message, dict) else {}
    remote_code = _safe_identifier(details.get("code"))
    diagnostic = {
        "remote_code": remote_code, "remote_param": _safe_identifier(details.get("param")),
        "request_id": _safe_identifier(headers.get("x-request-id") or headers.get("openai-request-id")),
        "http_status": status or None,
    }
    if remote_code in CREDIT_ERRORS or status == 402:
        return ProviderError("quota", "Crédit ou plafond de la connexion atteint. Vérifiez le compte choisi.",
                             usage=usage, **diagnostic)
    if remote_code == "subscription_sharing_user_not_eligible":
        return ProviderError("auth", "L'utilisation du forfait est indisponible pour ce compte ou cet espace.",
                             usage=usage, **diagnostic)
    if status in {401, 403}:
        return ProviderError("auth", "Connexion refusée. Vérifiez la clé et les droits du compte.",
                             usage=usage, **diagnostic)
    if status == 429 or remote_code == "rate_limit_exceeded":
        return ProviderError("rate_limit", "Le fournisseur limite le débit des requêtes.",
                             retry_after=_retry_after(headers), usage=usage, **diagnostic)
    if status in {400, 404, 405, 413, 415, 422} or remote_code == "subscription_sharing_unsupported_capability":
        return ProviderError("invalid_input", "Le modèle ou le fournisseur n'accepte pas cette requête.",
                             usage=usage, **diagnostic)
    return ProviderError("unavailable", "Le service d'inférence est temporairement indisponible.",
                         retry_after=_retry_after(headers), usage=usage,
                         consumption_unknown=status >= 500 and usage is None, **diagnostic)


def _safe_identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.\[\]-]{1,180}", value) else None


def _json_bytes(response):
    raw = bytearray()
    for block in response.iter_bytes():
        if len(raw) + len(block) > MAX_RESPONSE_BYTES:
            raise ProviderError("invalid_response", "Réponse distante trop volumineuse.",
                                consumption_unknown=True)
        raw.extend(block)
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        if not response.is_success:
            return {}
        raise ProviderError("invalid_response", "Réponse distante JSON illisible.",
                            consumption_unknown=True) from None
    if not isinstance(data, dict):
        raise ProviderError("invalid_response", "Structure de réponse distante invalide.",
                            consumption_unknown=True)
    return data


def _stream_result(response, observed, deltas):
    data_lines = []
    for line in _bounded_lines(response):
        if line.startswith("data:"):
            data_lines.append(line[5:].removeprefix(" "))
            continue
        if line != "" or not data_lines:
            continue
        event_text = "\n".join(data_lines)
        data_lines.clear()
        if event_text == "[DONE]":
            break
        try:
            event = json.loads(event_text)
        except (ValueError, RecursionError):
            raise ProviderError("outcome_unknown", "Le flux du fournisseur est illisible.",
                                consumption_unknown=True) from None
        if not isinstance(event, dict):
            raise ProviderError("outcome_unknown", "Événement distant invalide.", consumption_unknown=True)
        kind = event.get("type")
        if kind in {"response.created", "response.in_progress"} and isinstance(event.get("response"), dict):
            observed.update({key: value for key, value in _response_evidence(event["response"]).items() if value is not None})
        if kind == "response.output_text.delta" and isinstance(event.get("delta"), str):
            deltas.append(event["delta"])
        if kind in {"response.completed", "response.incomplete", "response.failed"}:
            result = event.get("response")
            if not isinstance(result, dict):
                break
            observed.update({key: value for key, value in _response_evidence(result).items() if value is not None})
            if result.get("status") != kind.removeprefix("response."):
                usage = _usage(result.get("usage"))
                raise ProviderError("invalid_response", "Statut de réponse incompatible avec l’événement terminal.",
                                    usage=usage, consumption_unknown=usage is None)
            return result
        if kind == "error":
            raise _remote_error(0, {"error": event}, {})
    raise ProviderError("outcome_unknown", "Flux interrompu avant confirmation. Consommation inconnue.",
                        consumption_unknown=True)


def _bounded_lines(response):
    trailing = bytearray()
    received = 0
    for chunk in response.iter_bytes():
        received += len(chunk)
        if received > MAX_RESPONSE_BYTES:
            raise ProviderError("outcome_unknown", "Flux du fournisseur trop volumineux.",
                                consumption_unknown=True)
        parts = chunk.split(b"\n")
        trailing.extend(parts[0])
        if len(parts) > 1:
            yield trailing.removesuffix(b"\r").decode("utf-8", errors="replace")
            for line in parts[1:-1]:
                yield line.removesuffix(b"\r").decode("utf-8", errors="replace")
            trailing = bytearray(parts[-1])


def _network_error(error, inference):
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return ProviderError("offline", "Connexion au fournisseur indisponible. Vérifiez le réseau.")
    if inference:
        return ProviderError("outcome_unknown", "Échange interrompu après un envoi possible. Consommation inconnue.",
                             consumption_unknown=True)
    return ProviderError("unavailable", "Le catalogue distant est temporairement inaccessible.")


def provider_models(config_dir: Path, provider: str) -> list[str]:
    provider = _provider_name(provider)
    headers, _ = _headers(config_dir, provider)
    try:
        with _http_client() as client, client.stream("GET", API_URL + "/models", headers=headers) as response:
            data = _json_bytes(response)
            if not response.is_success:
                raise _remote_error(response.status_code, data, response.headers)
    except httpx.RequestError as error:
        raise _network_error(error, inference=False) from None
    key = "models" if provider == "chatgpt" else "data"
    name = "slug" if provider == "chatgpt" else "id"
    items = data.get(key)
    if not isinstance(items, list):
        raise ProviderError("invalid_response", "Le catalogue du compte est illisible.")
    models = [item[name] for item in items if isinstance(item, dict)
              and isinstance(item.get(name), str)
              and (provider == "openai" or item.get("visibility") == "list")]
    return list(dict.fromkeys(models))


def inference_envelope(provider, model, kind, payload, image_count):
    if not _valid_model(model):
        raise ProviderError("invalid_input", "Choisissez un identifiant de modèle valide.")
    validate_payload(kind, payload)
    if kind == CIRCUIT_VERIFY and (provider != "openai" or not image_count):
        raise ProviderError("invalid_input", "La vérification du circuit exige le projet API et des images masquées.")
    if structured_grade(kind, payload) and provider != "openai":
        raise ProviderError("invalid_input", "Le barème JSON actif exige la connexion OpenAI API qualifiée pour ce contrat.")
    if kind == "read" and not image_count:
        raise ProviderError("invalid_input", "La lecture visuelle nécessite une image.")
    if kind in {"feedback", "student_summary"} and (provider != "openai" or image_count):
        raise ProviderError("invalid_input", "Les brouillons pédagogiques utilisent un contexte textuel et la clé de projet API.")
    if image_count > MAX_IMAGES:
        raise ProviderError("invalid_input", "Les images dépassent les limites d'un appel.")
    try:
        context = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError):
        raise ProviderError("invalid_input", "Le contexte ne respecte pas le format JSON.") from None
    if len(context.encode("utf-8")) > 500_000:
        raise ProviderError("invalid_input", "Le contexte textuel dépasse les limites d'un appel.")
    prompt, output_format = prompt_and_format(kind, structured=structured_grade(kind, payload))
    content = [{"type": "input_text", "text": context}]
    content.extend({"type": "input_image", "detail": "high"} for _ in range(image_count))
    body = {"model": model, "instructions": prompt, "store": False,
            "input": [{"role": "user", "content": content}], "text": {"format": output_format}}
    if provider == "chatgpt":
        body["stream"] = True
    else:
        body["max_output_tokens"] = API_MAX_OUTPUT_TOKENS
        body["service_tier"] = "default"
    return body


def attach_images(body, images):
    if sum(map(len, images)) > MAX_IMAGE_BYTES:
        raise ProviderError("invalid_input", "Les images dépassent les limites d'un appel.")
    for item, image in zip(body["input"][0]["content"][1:], images, strict=True):
        if not image.startswith(b"\xff\xd8\xff") or not image.endswith(b"\xff\xd9"):
            raise ProviderError("invalid_input", "Utilisez une image JPEG préparée localement.")
        item["image_url"] = "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")
    return body


def _inference_body(provider, model, kind, payload, images):
    return attach_images(inference_envelope(provider, model, kind, payload, len(images)), images)


def _valid_model(model):
    return isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9_.:/-]{1,160}", model)


def _message_parts(data):
    output = data.get("output")
    if not isinstance(output, list):
        return []
    messages = [item for item in output if isinstance(item, dict) and item.get("type") == "message"]
    return [part for item in messages if isinstance(item.get("content"), list)
            for part in item["content"] if isinstance(part, dict)]


def _response_evidence(data):
    model = data.get("model")
    return {"response_id": _safe_identifier(data.get("id")), "model": model if _valid_model(model) else None,
            "service_tier": _safe_identifier(data.get("service_tier")),
            "terminal_status": _safe_identifier(data.get("status")),
            "raw_output": _output_text(_message_parts(data)) or None}


def _output_text(parts):
    return "".join(part["text"] for part in parts if part.get("type") == "output_text"
                   and isinstance(part.get("text"), str))


def _parse_inference(data, kind, *, structured=False):
    usage = _usage(data.get("usage"))
    status = data.get("status")
    if status == "incomplete":
        raise ProviderError("incomplete", "Le modèle a renvoyé une réponse incomplète.", usage=usage,
                            consumption_unknown=usage is None)
    if status == "failed":
        error = _remote_error(0, data, {}, usage)
        error.consumption_unknown = usage is None
        raise error
    output = data.get("output")
    if status != "completed" or not isinstance(output, list):
        raise ProviderError("invalid_response", "Réponse distante sans résultat final exploitable.",
                            usage=usage, consumption_unknown=usage is None)
    parts = _message_parts(data)
    if any(part.get("type") == "refusal" for part in parts):
        raise ProviderError("refusal", "Le modèle a refusé de traiter cette entrée.", usage=usage,
                            consumption_unknown=usage is None)
    text = _output_text(parts)
    if not text.strip():
        raise ProviderError("invalid_response", "La réponse finale du modèle est vide.", usage=usage,
                            consumption_unknown=usage is None)
    try:
        contract = StructuredGrading if structured else SCHEMAS[kind]
        result = contract.model_validate_json(text).model_dump()
    except (ValidationError, RecursionError):
        raise ProviderError("invalid_response", "La réponse ne respecte pas le schéma de traitement.",
                            usage=usage, consumption_unknown=usage is None) from None
    reported_model = data.get("model")
    prompt_version, schema_version = contract_versions(structured)
    return {"result": result, "usage": usage, "response_id": _safe_identifier(data.get("id")),
            "model": reported_model if _valid_model(reported_model) else None, "raw_output": text,
            "prompt_version": prompt_version, "schema_version": schema_version,
            "terminal_status": status, "schema_validated": True}


def request_fingerprint(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def image_preparation_key(envelope, images, document_limits):
    return request_fingerprint([envelope, images, document_limits, MAX_IMAGES, MAX_IMAGE_BYTES])


def infer(config_dir: Path, provider: str, model: str, kind: str, payload: dict,
          images: list[bytes], *, expected_identity=None, before_request=None, expected_request=None) -> dict | None:
    provider = _provider_name(provider)
    body = _inference_body(provider, model, kind, payload, images)
    structured = structured_grade(kind, payload)
    prompt_version, schema_version = contract_versions(structured)
    headers, identity = _headers(config_dir, provider, expected_identity)
    request_id = status_code = None
    observed, deltas = {}, []
    parameters = {key: body[key] for key in ("store", "stream", "max_output_tokens", "service_tier") if key in body}
    request_hash = request_fingerprint(body)
    if expected_request is not None and request_hash != expected_request:
        raise ProviderError("invalid_input", "La requête a changé depuis le prévol. Préparez un nouvel aperçu.")
    try:
        with _http_client() as client:
            if before_request is not None and not before_request():
                return None
            with client.stream("POST", API_URL + "/responses", headers=headers, json=body) as response:
                request_id = _safe_identifier(response.headers.get("x-request-id") or
                                              response.headers.get("openai-request-id"))
                status_code = response.status_code
                if not response.is_success:
                    error_data = _json_bytes(response)
                    observed.update(_response_evidence(error_data))
                    raise _remote_error(response.status_code, error_data, response.headers, _usage(error_data.get("usage")))
                data = _stream_result(response, observed, deltas) if provider == "chatgpt" else _json_bytes(response)
        observed.update({key: value for key, value in _response_evidence(data).items() if value is not None})
        result = _parse_inference(data, kind, structured=structured)
    except (ProviderError, httpx.RequestError) as error:
        failure = error if isinstance(error, ProviderError) else _network_error(error, inference=True)
        failure.request_id = failure.request_id or request_id
        failure.http_status = failure.http_status or status_code
        if not observed.get("raw_output") and deltas:
            observed["raw_output"] = "".join(deltas)
        failure.details.update({**observed, "parameters": parameters, "request_sha256": request_hash,
                                "requested_model": model, "connection_identity": identity, "capability": kind,
                                "prompt_version": prompt_version, "schema_version": schema_version,
                                "received_at": datetime.now(timezone.utc).isoformat()})
        if failure is error:
            raise
        raise failure from None
    result["parameters"] = parameters
    result["request_sha256"] = request_hash
    result["connection_identity"] = identity
    result["requested_model"] = model
    result["capability"] = kind
    result["request_id"] = request_id
    result["http_status"] = status_code
    if observed.get("service_tier"):
        result["service_tier"] = observed["service_tier"]
    result["received_at"] = datetime.now(timezone.utc).isoformat()
    return result


def record_qualification(config_dir: Path, provider: str, model: str, capability: str,
                         inference_result: dict, identity: str, *, structured=False) -> dict:
    """Keep a nominal probe only after its functional expectations have passed."""
    provider = _provider_name(provider)
    if (not identity or identity != provider_identity(config_dir, provider)
            or inference_result.get("connection_identity") != identity):
        raise ProviderError("auth", "La connexion a changé pendant la qualification.")
    prompt_version, schema_version = contract_versions(structured)
    if ((structured and (provider != "openai" or capability not in {"grade", "verify"}))
            or capability not in SCHEMAS or not inference_result.get("response_id")
            or not inference_result.get("model") or not inference_result.get("usage")
            or not {"input_tokens", "output_tokens"} <= inference_result["usage"].keys()
            or inference_result.get("requested_model") != model
            or inference_result.get("capability") != capability
            or inference_result.get("terminal_status") != "completed"
            or inference_result.get("schema_validated") is not True
            or inference_result.get("prompt_version") != prompt_version
            or inference_result.get("schema_version") != schema_version):
        raise ProviderError("invalid_response", "La qualification exige une sortie et un relevé de consommation.")
    with record_lock(config_dir, QUALIFICATIONS):
        records = load_record(config_dir, QUALIFICATIONS)
        model_records = records.setdefault(identity, {}).setdefault(model, {})
        record = {"model": inference_result["model"], "response_id": inference_result["response_id"],
                  "request_id": inference_result.get("request_id"), "usage": inference_result["usage"],
                  "terminal_status": inference_result["terminal_status"], "schema_validated": True,
                  "qualified_at": datetime.now(timezone.utc).isoformat(),
                  "prompt_version": prompt_version, "schema_version": schema_version}
        if structured or capability == "student_summary":
            record["contract_stamp"] = contract_fingerprint(capability, structured=structured)
        model_records[f"{capability}_structured" if structured else capability] = record
        save_record(config_dir, QUALIFICATIONS, records)
    return record
