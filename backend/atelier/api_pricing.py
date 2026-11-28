"""Local estimates and usage reconciliation for synchronous Responses requests."""

import json
from decimal import Decimal, ROUND_UP

from .provider_payload import prompt_and_format, structured_grade
from .providers import API_MAX_OUTPUT_TOKENS


CHECKED_AT = "2026-11-28"
PRICING_VERSION = f"openai-standard-{CHECKED_AT}"
SOURCE = "https://developers.openai.com/api/docs/pricing"
VISION_SOURCE = "https://developers.openai.com/api/docs/guides/images-vision#calculating-costs"
CACHE_SOURCE = "https://developers.openai.com/api/docs/guides/prompt-caching"
CONTEXT_THRESHOLD = 272_000
RATES = {
    "gpt-6.2-sol": {"input": "2", "cached_input": "0.10", "cache_write": "2.50", "cache_write_12h": "5", "output": "10"},
    "gpt-6.2-astra": {"input": "8", "cached_input": "0.40", "cache_write": "10", "cache_write_12h": "20", "output": "40"},
    "gpt-6-astra": {"input": "10", "cached_input": "1", "cache_write": "12.50", "cache_write_12h": "25", "output": "50"},
}


def _amount(rates, input_tokens, output_tokens, *, cached=0, written_30m=0, written_12h=0,
            long_context_threshold=CONTEXT_THRESHOLD):
    ordinary = input_tokens - cached - written_30m - written_12h
    amount_in = (ordinary * Decimal(rates["input"]) + cached * Decimal(rates["cached_input"])
                 + written_30m * Decimal(rates["cache_write"]))
    if written_12h:
        amount_in += written_12h * Decimal(rates["cache_write_12h"])
    amount_out = output_tokens * Decimal(rates["output"])
    if input_tokens > long_context_threshold:
        amount_in *= 2
        amount_out *= Decimal("1.5")
    dollars = (amount_in + amount_out) / 1_000_000
    return format(dollars.quantize(Decimal("0.000001"), rounding=ROUND_UP).normalize(), "f")


def _astra_image_tokens(width, height):
    # High detail permits at most 2500 patches. Use that upper estimate if resized or unsized.
    patches = min(2500, ((width + 31) // 32) * ((height + 31) // 32)) if width and height else 2500
    return (patches * 6 + 4) // 5


def api_quote(model, kind, payload, image_sizes=()):
    rates = RATES.get(model)
    images = list(image_sizes)
    image_tokens = ([_astra_image_tokens(*size) for size in images] if model == "gpt-6-astra"
                    else [None for _ in images])
    prompt, output_format = prompt_and_format(kind, structured=structured_grade(kind, payload))
    context = json.dumps(payload, ensure_ascii=False)
    schema = json.dumps(output_format, ensure_ascii=False)
    text_tokens = sum(len(text.encode("utf-8")) for text in (prompt, context, schema)) + 256
    complete = rates is not None and None not in image_tokens
    estimated_input = text_tokens + sum(image_tokens) if complete else None
    return {
        "model": model, "mode": "Standard", "source": SOURCE, "vision_source": VISION_SOURCE,
        "cache_source": CACHE_SOURCE, "model_source": f"https://developers.openai.com/api/docs/models/{model}" if rates else None,
        "checked_at": CHECKED_AT, "pricing_version": PRICING_VERSION, "rates_usd_per_million": rates.copy() if rates else None,
        "cost_usd": (_amount(rates, estimated_input, API_MAX_OUTPUT_TOKENS, written_30m=estimated_input)
                     if complete else None),
        "assumptions": {
            "input_text_tokens": text_tokens, "text_method": "Octets UTF-8 du texte, des consignes et du schéma, plus 256 pour l’encadrement.",
            "image_sizes": [list(size) for size in images], "image_tokens": image_tokens,
            "image_detail": "high", "image_method": ("Patches de 32 px, jusqu’à 2 500 par image, multiplicateur 1,2."
                                                     if model == "gpt-6-astra" else None),
            "max_output_tokens": API_MAX_OUTPUT_TOKENS, "cache_write_ttl": "30m",
            "cache_method": "Estimation prudente au tarif d’écriture 30 min, sans remise de lecture du cache.",
            "long_context_above_input_tokens": CONTEXT_THRESHOLD,
        },
        "unavailable_reason": (None if complete else "Tarif Standard absent de la grille locale." if not rates
                               else "Règles de conversion des images indisponibles pour ce modèle."),
    }


def api_cost(quote, usage, *, reported_model, service_tier):
    """Return an amount from the sealed rates without counting nested counters twice."""
    if (not quote or not usage or quote["model"] != reported_model or service_tier != "default"
            or not (rates := quote.get("rates_usd_per_million"))):
        return None
    details = usage.get("input_tokens_details")
    if not isinstance(details, dict):
        return None
    incoming, outgoing = usage.get("input_tokens"), usage.get("output_tokens")
    cached, written = details.get("cached_tokens"), details.get("cache_write_tokens")
    if any(type(value) is not int or value < 0 for value in (incoming, outgoing, cached, written)):
        return None
    if cached + written > incoming:
        return None
    if "total_tokens" in usage:
        total = usage["total_tokens"]
        if type(total) is not int or total != incoming + outgoing:
            return None
    if "output_tokens_details" in usage:
        output_details = usage["output_tokens_details"]
        reasoning = output_details.get("reasoning_tokens") if isinstance(output_details, dict) else None
        if type(reasoning) is not int or not 0 <= reasoning <= outgoing:
            return None
    assumptions = quote.get("assumptions", {})
    if "max_output_tokens" in assumptions:
        ceiling = assumptions["max_output_tokens"]
        if type(ceiling) is not int or outgoing > ceiling:
            return None
    if "cache_write_tokens_details" in details:
        split = details["cache_write_tokens_details"]
        if not isinstance(split, dict):
            return None
        short, long = split.get("ttl_30m_tokens"), split.get("ttl_12h_tokens")
        if any(type(value) is not int or value < 0 for value in (short, long)) or short + long != written:
            return None
    elif written and assumptions.get("cache_write_ttl") != "30m":
        # Without a breakdown, the sealed request must establish the sole write lifetime.
        return None
    else:
        short, long = written, 0
    if long and "cache_write_12h" not in rates:
        return None
    return _amount(rates, incoming, outgoing, cached=cached, written_30m=short, written_12h=long,
                   long_context_threshold=assumptions.get("long_context_above_input_tokens", CONTEXT_THRESHOLD))
