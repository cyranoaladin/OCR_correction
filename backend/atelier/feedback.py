import re
from decimal import Decimal
from textwrap import shorten

from .provider_payload import Feedback
from .provider_storage import ProviderError

PUPIL = r"(?:l['’]élève|cet(?:te)?\s+élève|le\s+candidat|la\s+candidate)"
UNSUPPORTED_ATTRIBUTIONS = [
    (r"\b(?:manque de travail|ne travaille pas|pas assez travaillé|n['’]a pas travaillé|n['’]a\s+(?:fourni|fait)\s+aucun\s+effort)\b",
     "Le commentaire attribue un effort personnel. Décrivez plutôt une production manquante ou une étape observable."),
    (rf"\b(?:paresseu\w*|fainéant\w*|manque de motivation|pas motivé\w*|incapable|"
     rf"{PUPIL}\s+est\s+(?:démotivé[e]?|peu\s+doué[e]?))\b",
     "Le commentaire prête un trait ou une intention. Reformulez autour d’un fait de la copie."),
    (rf"\b(?:a triché|a copié sur|est une fraude|souffre de|est dyslexique|est dyscalculique|a un tdah|"
     rf"est peu intelligent[e]?|n['’]est pas intelligent[e]?|{PUPIL}\s+présente\s+un\s+trouble\s+de\s+l['’]attention|"
     rf"(?:{PUPIL}|il|elle)\s+a\s+fait\s+rédiger\s+(?:la|sa)\s+réponse\s+par\s+une\s+IA)\b",
     "Le commentaire introduit une conclusion sur l’élève. Vérifiez sa pertinence et les éléments réellement observés."),
]


def review_warnings(text):
    return [message for pattern, message in UNSUPPORTED_ATTRIBUTIONS if re.search(pattern, text or "", re.IGNORECASE)]


PROTECTED_CONTEXT = re.compile(
    r"\b(?:PAP|dossier médical|certificat médical|diagnostic|dyslex\w*|dyscalcul\w*|tdah|"
    r"orthophon\w*|trouble (?:de l['’]attention|des apprentissages)|handicap)\b", re.IGNORECASE
)
NOTE_ASSERTION = re.compile(r"\b(?:note|total|score|points? attribués?)\s*(?::|=|de)\s*\d", re.IGNORECASE)


def draft_warnings(text):
    warnings = review_warnings(text)
    if PROTECTED_CONTEXT.search(text):
        warnings.append("Retirez les informations médicales ou relatives à un document PAP.")
    if NOTE_ASSERTION.search(text):
        warnings.append("La note et le total proviennent du barème et des décisions enregistrées.")
    return warnings


def validate_drafts(payload, output):
    try:
        drafts = Feedback.model_validate(output).model_dump()
    except ValueError:
        raise ProviderError("invalid_response", "La réponse ne suit pas le format des brouillons.") from None
    if drafts["copy_id"] != payload["copy_id"]:
        raise ProviderError("invalid_response", "Le brouillon désigne une autre copie.")
    observations = {(item["criterion_id"], item["question"], item["region_id"]): item["text"].replace("[masqué]", "\0")
                    for item in payload["observations"]}

    def prove(item):
        key = (item["criterion_id"], item["question"], item["region_id"])
        quote = item["quote"]
        if not quote.strip() or "[masqué]" in quote or quote not in observations.get(key, ""):
            raise ProviderError("invalid_response", "Le brouillon cite une preuve inconnue, masquée ou inexacte.")
        return key

    def read_text(text):
        warnings = draft_warnings(text)
        if not text.strip() or warnings:
            raise ProviderError("invalid_response", warnings[0] if warnings else "Le brouillon est vide.")

    anchors = set()
    for annotation in drafts["annotations"]:
        anchor = prove(annotation)
        if anchor in anchors:
            raise ProviderError("invalid_response", "Deux annotations proposent le même ancrage et critère.")
        anchors.add(anchor)
        read_text(annotation["text"])
    for field in ("appreciation", "summary"):
        if narrative := drafts[field]:
            read_text(narrative["text"])
            for proof in narrative["evidence"]:
                prove(proof)
    return drafts


POINTS_IN_OBSERVATION = re.compile(
    r"^\s*(?:points?\s+(?:attribués?|proposés?)|note\s+proposée)\s*[:=]\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE | re.MULTILINE,
)
ABSENCE_OF_EVIDENCE = re.compile(
    r"\s*(?:il\s+n['’]y\s+a\s+)?(?:aucune\s+réponse\s+(?:visible|observable)|aucune\s+preuve\s+disponible)"
    r"(?:\s+pour\s+ce\s+critère)?\s*[.!]?\s*",
    re.IGNORECASE,
)


def proposal_warnings(observation, points, region):
    warnings = review_warnings(observation)
    if not observation.strip():
        warnings.append("La proposition doit justifier le résultat, y compris une mise en attente.")
    for declared in POINTS_IN_OBSERVATION.findall(observation):
        if points is None or Decimal(declared.replace(",", ".")) != Decimal(points):
            warnings.append("Le nombre de points annoncé dans la justification diffère de la proposition.")
            break
    if region is not None and ABSENCE_OF_EVIDENCE.fullmatch(observation):
        warnings.append("La justification indique une absence alors qu’une preuve a été citée.")
    return warnings


def draft_feedback(assessment, copy, *, length, tone, detail, density):
    states = copy["score"]["criterion_states"]
    regions = {region["id"]: region for region in copy["regions"]}
    results = []
    for criterion in assessment["rubric"]:
        key = criterion["id"]
        decision = copy["decisions"].get(key, {})
        region = regions.get(decision.get("region_id"))
        state = states[key]
        motive = decision.get("motive", "") if state == "evalue" else ""
        results.append({"id": key, "question": criterion["question"], "label": criterion["label"],
                        "state": state, "points": decision.get("points") if state == "evalue" else None,
                        "max": criterion["max"], "region_id": region["id"] if region else None,
                        "page_id": region["page_id"] if region else None,
                        "motive": "" if review_warnings(motive) else motive})
    observed = [item for item in results if item["state"] == "evalue"]
    outcomes = [item for item in observed if item["region_id"]]
    short = length == "court"
    positives = [item for item in outcomes if Decimal(item["points"]) == Decimal(item["max"])][:2 if short else 3]
    priorities = sorted((item for item in outcomes if Decimal(item["points"]) < Decimal(item["max"])),
                        key=lambda item: Decimal(item["points"]) / Decimal(item["max"]))[:1 if short else 2]
    verb, check = ("Reprenez", "vérifiez") if tone == "vous" else ("Reprends", "vérifie")
    plan = [{**item, "action": f"{verb} {item['question']} et {check} le critère « {shorten(item['label'], 150)} » "
                               "à l’aide du corrigé et de la preuve indiquée."}
            for item in priorities]

    def line(title, item):
        points = f" ({item['points']}/{item['max']})" if detail == "preuves" else ""
        observation = shorten(item["motive"], 100 if short else 300, placeholder="…") if detail == "preuves" else ""
        return f"{title} · {item['question']} · {shorten(item['label'], 150)}{points}. {observation}".strip()

    lines = [line("Réussite", item) for item in positives]
    lines.extend(line("À reprendre", item) for item in priorities)
    lines.extend(item["action"] for item in plan)
    candidates = [] if density == "aucune" else priorities + (positives if density == "detaillee" else [])
    annotations = [{**item, "text": line("Réussite" if item in positives else "À reprendre", item)}
                   for item in candidates if item["region_id"]]
    return {"draft": "\n".join(lines), "positive": positives, "priorities": priorities,
            "results": results, "plan": plan, "annotation_suggestions": annotations}


def matches_local_draft(assessment, copy, text):
    return any(text == draft_feedback(assessment, copy, length=length, tone=tone, detail=detail, density="aucune")["draft"]
               for length in ("court", "standard") for tone in ("tu", "vous") for detail in ("synthese", "preuves"))
