"""Compare synthetic Responses requests with a caller-supplied HTTP mock.

The explicit breakpoint selects the end of the references. On the three models
below, a prefix shorter than 1,024 visible input tokens is ineligible. Only
provider-reported usage could establish a cache read. Feedback and longitudinal
summary contexts consist of individual observations; they retain their original
text-only format. The blind circuit already leads with its references.
See the OpenAI guide:
https://developers.openai.com/api/docs/guides/prompt-caching
"""

from hashlib import sha256
import json

import httpx

from atelier.providers import _inference_body


# These exact model IDs have documented explicit breakpoints. A new model
# requires verification before its request format can participate in the trial.
EXPLICIT_MODELS = {"gpt-6-astra", "gpt-6.2-astra", "gpt-6.2-sol"}
GRADE_REFERENCES = {"profile", "subject", "reference", "criteria", "question_references"}
COMMON_FIELDS = {"grade": GRADE_REFERENCES, "verify": GRADE_REFERENCES,
                 "read": {"profile", "question_ids", "language"}}
COMMON_STRUCTURED_FIELDS = {"reference_version", "rules", "data", "allow_cross_question_evidence"}


def _text_block(data):
    return {"type": "input_text", "text": json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)}


def _shared_fields(context, allowed):
    # safe_fields can replace a name even inside a curricular reference. Such a
    # field is specific to this copy and its redacted value must stay intact.
    return {key: value for key, value in context.items()
            if key in allowed and "[masqué]" not in json.dumps(value, ensure_ascii=False)}


def _split_context(context, variant, common_fields):
    shared = _shared_fields(context, common_fields)
    variable = {key: value for key, value in context.items() if key not in shared}
    structured = variable.get("structured_reference")
    if isinstance(structured, dict):
        common_rules = _shared_fields(structured, COMMON_STRUCTURED_FIELDS)
        shared["structured_reference"] = common_rules
        variable["structured_reference"] = {key: value for key, value in structured.items() if key not in common_rules}
    # Disambiguates identically worded synthetic variants without placing a
    # copy identifier or the literal variant label in the model context.
    shared["variant_scope"] = sha256(variant.encode("utf-8")).hexdigest()
    return shared, variable


def simulate(*, model, kind, payload, images, variant, project, transport):
    """Issue exactly one synthetic POST and return its simulated HTTP response."""
    if type(transport) is not httpx.MockTransport:
        raise TypeError("The offline pilot requires httpx.MockTransport.")
    body = _inference_body("openai", model, kind, payload, images)
    if kind in COMMON_FIELDS and model in EXPLICIT_MODELS:
        user = body["input"][0]
        text, *image_blocks = user["content"]
        shared, variable = _split_context(json.loads(text["text"]), variant, COMMON_FIELDS[kind])
        boundary = {**_text_block(shared), "prompt_cache_breakpoint": {"mode": "explicit"}}
        user["content"] = [boundary, _text_block(variable), *image_blocks]
        body["prompt_cache_options"] = {"mode": "explicit"}
        if model in {"gpt-6.2-astra", "gpt-6.2-sol"}:
            instructions = {"type": "input_text", "text": body.pop("instructions")}
            body["input"].insert(0, {"role": "developer", "content": [instructions]})
    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as client:
        return client.post("https://responses.invalid/v1/responses", json=body, headers={"OpenAI-Project": project})
