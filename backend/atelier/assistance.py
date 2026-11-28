import hashlib
import io
import re
import uuid
from copy import deepcopy
from typing import Literal

from fastapi import HTTPException
from PIL import Image, ImageDraw, ImageFont

from .copies import annotation_matches, current, invalidate, persist
from .documents import limits as document_limits, masked_page
from .feedback import PROTECTED_CONTEXT, review_warnings, validate_drafts
from .grading import (absence_checkable, anchored_criteria, assembled_proof, blocked, check_proposal, decimal,
                      dependent, linked_evidence, reference_blocked, region_criteria, valid_box)
from .pap import SPELLING_RULE
from .provider_payload import StructuredGrading, contract_versions
from .providers import (MAX_IMAGES, ProviderError, attach_images, image_preparation_key, infer, inference_envelope,
                        record_qualification, request_fingerprint)
from .question_references import required_questions
from .reading_policy import capture_origins, fingerprints as reading_fingerprints
from .rubric_coherence import numeric_equality_holds
from .store import dump, load

KINDS = {"texte": "text", "formule": "formula", "tableau": "table", "graphique": "graph", "mixte": "mixed"}
VISUAL_KINDS = {"figure", "graph", "table"}
VerificationReason = Literal["unknown_method", "reference_conflict", "insufficient_evidence",
                             "scoring_disagreement", "high_impact_doubt"]
SPELLING_PENALTY = re.compile(
    r"(?:points? (?:ont été |a été )?retirés?|retrait de points|retiré (?:des|un|\d+) points?|"
    r"(?<!non )(?<!pas )pénalisé[e]?) pour (?:l['’]orthographe|(?:des|les) fautes d['’]orthographe)"
    r"(?! (?:d['’]identifiant|des identifiants|du code|du mot[- ]clé))", re.IGNORECASE
)


def verification_options(body):
    copy, assessment = body["copy"], body["assessment"]
    criteria = []
    for item in assessment["rubric"]:
        key = item["id"]
        decision, proposal = copy["decisions"].get(key, {}), copy["proposals"].get(key, {})
        suggestions = []
        if proposal and not proposal.get("stale"):
            points, retained = proposal.get("points"), decision.get("points")
            if (points is not None and retained is not None and decision.get("status") == "evalue"
                    and decimal(points) != decimal(retained)):
                suggestions.append({"reason": "scoring_disagreement"})
            if points is None and proposal.get("region_id") is None and not proposal.get("quote"):
                suggestions.append({"reason": "insufficient_evidence"})
        doubts = [region["id"] for region in copy["regions"] if region.get("impact", 0) >= 3
                  and (not region["validated"] or region.get("contradiction"))
                  and key in region_criteria(assessment, region)]
        if doubts:
            suggestions.append({"reason": "high_impact_doubt", "region_ids": doubts})
        criteria.append({"id": key, "question": item["question"], "label": item["label"],
                         "suggestions": suggestions})
    return {"copy_version": copy["version"], "reference_version": assessment["version"], "criteria": criteria}


def verification_scope(assessment, question, criterion_id):
    candidates = [item for item in assessment["rubric"] if item["question"] == question
                  and (criterion_id is None or item["id"] == criterion_id)]
    if not candidates:
        raise HTTPException(422, "Choisissez une question et, le cas échéant, un critère de cette question.")
    return candidates


def verification_metadata(selector, copy_version, reference_version):
    return {"reason": selector["verification_reason"], "question": selector["question"],
            "criterion_id": selector.get("criterion_id"), "copy_version": copy_version,
            "reference_version": reference_version}


def safe_fields(data, student):
    if not student:
        return data
    terms = set()
    for field in ("nom", "prenom", "student_id"):
        value = student.get(field, "")
        if value:
            terms.add(value)
    if isinstance(data, dict):
        return {key: safe_fields(value, student) for key, value in data.items()}
    if isinstance(data, list):
        return [safe_fields(value, student) for value in data]
    if isinstance(data, str):
        for term in sorted(terms, key=len, reverse=True):
            data = re.sub(rf"(?<!\w){re.escape(term)}(?!\w)", "[masqué]", data, flags=re.IGNORECASE)
    return data


def feedback_context(body):
    copy, assessment = body["copy"], body["assessment"]
    if not copy["student_id"] or copy["attendance"] != "present" or copy.get("variant_needs_review"):
        raise HTTPException(409, "Confirmez l’attribution, la présence et la variante avant de préparer les brouillons.")
    pages = {page["id"]: page["digest"] for page in body["pages"]}
    regions = {region["id"]: region for region in copy["regions"]}
    observations = []
    anchors = {}
    for item in assessment["rubric"]:
        key = item["id"]
        decision = copy["decisions"].get(key, {})
        region = regions.get(decision.get("region_id"))
        if (copy["score"]["criterion_states"][key] != "evalue" or not region or not region["validated"]
                or region.get("crossed_out") or region["page_id"] not in pages or not valid_box(region["box"])
                or not annotation_matches(assessment, region, key, copy)):
            continue
        text = safe_fields(region["text"], body["student"])
        label = safe_fields(item["label"], body["student"])
        motive = safe_fields(decision["motive"], body["student"])
        if not text.strip() or PROTECTED_CONTEXT.search(text) or PROTECTED_CONTEXT.search(label):
            continue
        if PROTECTED_CONTEXT.search(motive) or review_warnings(motive):
            motive = ""
        observations.append({"criterion_id": key, "question": item["question"], "region_id": region["id"],
                             "text": text, "label": label, "motive": motive, "points": decision["points"],
                             "max": item["max"]})
        anchors[region["id"]] = [region["page_id"], pages[region["page_id"]], region["box"]]
    if not observations:
        raise HTTPException(409, "Retenez au moins une décision évaluée avec une preuve écrite admissible et relue.")
    payload = {"copy_id": str(copy["id"]), "language": "fr", "observations": observations}
    basis = {"attribution": copy["student_id"], "anchors": anchors, "decisions": copy["decisions"]}
    return {"payload": payload, "criterion_ids": [item["criterion_id"] for item in observations],
            "images": [], "feedback_basis": hashlib.sha256(dump(basis).encode()).hexdigest()}


def structured_sources(assessment, copy, rubric, region_ids, *, historical=False):
    planned = {item["id"] for item in rubric}
    unavailable = reference_blocked(assessment) | blocked(assessment, copy)
    values = []
    for item in assessment["rubric"]:
        key = item["id"]
        if key in planned:
            values.append({"id": key, "question": item["question"]})
            continue
        if not historical or key in unavailable:
            continue
        retained = copy["decisions"].get(key, {})
        prior = copy.get("proposals", {}).get(key, {})
        if retained.get("status") == "evalue" and retained.get("rubric_version") == assessment["version"]:
            proof = retained
        elif not prior.get("stale") and prior.get("reference_version") == assessment["version"]:
            proof = prior
        else:
            continue
        if (proof.get("region_id") in region_ids and proof.get("points") is not None
                and decimal(proof["points"]) < decimal(item["max"])):
            values.append({"id": key, "question": item["question"], "region_id": proof["region_id"]})
    return values


def plan(store, conn, identifier, *, source=None, body=None):
    body = current(conn, identifier, history=False) if body is None else body
    copy, assessment = body["copy"], body["assessment"]
    kind = source["kind"]
    structured = assessment.get("structured_rubric") if kind in {"grade", "verify"} else None
    if structured and source.get("provider") == "chatgpt":
        raise HTTPException(409, "Choisissez la connexion OpenAI Responses API et qualifiez le barème JSON.")
    targeted = kind == "verify" and bool(source.get("verification_reason"))
    selector = {key: source.get(key) for key in ("kind", "question", "page_id")}
    if not body["pages"]:
        raise HTTPException(409, "Ajoutez des pages à la copie.")
    if kind == "read":
        pages = [page for page in body["pages"] if source.get("page_id") in (None, page["id"])]
        if len(pages) > 8:
            raise HTTPException(422, "Sélectionnez une page. Une demande de lecture traite au plus huit pages.")
        masks = {mask["page_id"]: mask for mask in copy["masks"] if mask["approved"]}
        if not pages or any(page["id"] not in masks for page in pages):
            raise HTTPException(409, "Contrôlez et confirmez le masquage de chaque page à transmettre.")
        request = {"page_ids": [str(page["id"]) for page in pages], "profile": assessment["profile"],
                   "question_ids": sorted({item["question"] for item in assessment["rubric"]
                                           if item.get("evidence_mode") != "oral"}), "language": "fr"}
        images = [{"digest": page["digest"], "boxes": masks[page["id"]]["boxes"]} for page in pages]
        context = {"payload": request, "images": images, "criterion_ids": []}
    elif kind == "feedback":
        context = feedback_context(body)
    else:
        key = source.get("question")
        awaiting = blocked(assessment, copy)
        references_to_review = reference_blocked(assessment)
        oral = dependent(assessment, {item["id"] for item in assessment["rubric"] if item.get("evidence_mode") == "oral"})
        visual = source.get("provider") == "openai"
        masks = {mask["page_id"]: mask["boxes"] for mask in copy["masks"] if mask["approved"]}
        pages = {page["id"]: page for page in body["pages"]}
        unavailable_visual = dependent(assessment, {
            criterion_id for region in copy["regions"]
            if visual and region["kind"] in VISUAL_KINDS and region["validated"] and not region["text"].strip()
            and region["page_id"] not in masks
            for criterion_id in region_criteria(assessment, region)
        })
        if targeted:
            criterion_id = source.get("criterion_id")
            rubric = verification_scope(assessment, key, criterion_id)
            if any(item["id"] in awaiting for item in rubric):
                raise HTTPException(409, "Arbitrez la lecture ou la pagination du périmètre choisi avant l’envoi.")
            if any(item["id"] in oral for item in rubric):
                raise HTTPException(409, "Choisissez un critère écrit indépendant du constat oral.")
            if any(item["id"] in references_to_review for item in rubric):
                raise HTTPException(409, "Arbitrez les références du périmètre avant l’envoi.")
            selector.update(criterion_id=criterion_id, verification_reason=source["verification_reason"])
        else:
            rubric = [item for item in assessment["rubric"] if item["id"] not in awaiting and item["id"] not in oral
                      and (not key or item["question"] == key)]
        reference_review = sorted({item["id"] for item in rubric} & references_to_review)
        if reference_review:
            rubric = [item for item in rubric if item["id"] not in references_to_review]
            if not rubric:
                raise HTTPException(409, "Arbitrez les références du périmètre avant l’envoi.")
        visual_blocked = sorted({item["id"] for item in rubric} & unavailable_visual)
        if visual_blocked:
            if targeted or len(visual_blocked) == len(rubric):
                raise HTTPException(409, "Contrôlez le masquage des pages qui portent les preuves visuelles du périmètre.")
            rubric = [item for item in rubric if item["id"] not in unavailable_visual]
        if not rubric:
            raise HTTPException(409, "Aucun critère exploitable. Révisez les lectures ou vérifiez la question sélectionnée.")
        questions = required_questions(assessment, rubric)
        linked = linked_evidence(assessment, copy, rubric)
        usable_regions = [region for region in copy["regions"] if region.get("validated")
                          and (region["question"] in {*questions, ""} or region["id"] in linked)
                          and (not structured or (not region.get("unreadable") and not region.get("contradiction")
                                                   and region["page_id"] in pages))]
        if targeted and criterion_id:
            # Keep shared regions and explicit prerequisites of the selected criterion.
            support = {item["id"] for item in assessment["rubric"]
                       if criterion_id in dependent(assessment, {item["id"]})}
            usable_regions = [region for region in usable_regions if region["question"] not in {"", key}
                              or not region.get("criterion_ids") or support.intersection(region["criterion_ids"])
                              or region["id"] in linked]
        regions = [{"id": region["id"], "question": region["question"], "text": region.get("text", ""),
                    "kind": region.get("kind", "text"),
                    "crossed_out": region.get("crossed_out", False), "margin": region.get("margin", False),
                    "continuation": region.get("continuation"), "criterion_ids": region.get("criterion_ids", []),
                    **{key: region[key] for key in ("draft", "checked_box", "arrow_to") if region.get(key)}}
                   for region in usable_regions]
        if not regions:
            raise HTTPException(409, "Validez au moins une région de lecture pertinente.")
        request = {"profile": assessment["profile"], "subject": assessment["subject"], "reference": assessment["reference"],
                   "criteria": [{k: v for k, v in item.items() if k not in {"objective_id", "pap_spelling"}} for item in rubric],
                   "regions": regions, "complete": copy["complete"],
                   "applicable_rules": [rule for rule in copy.get("accommodations", [])
                                        if rule["criterion_id"] in {item["id"] for item in rubric}]}
        proof_pages = {}
        if structured:
            proof_pages = {region["id"]: assembled_proof(pages[region["page_id"]]) for region in usable_regions}
            for region in regions:
                region["page_pdf"] = proof_pages[region["id"]]["page_pdf"]
            request.update(copy_id=str(copy["id"]), structured_reference={
                "reference_version": assessment["version"],
                "rules": deepcopy(structured.get("rules", [])),
                "data": [{"label": label, "text": text} for label, text in structured.get("data", {}).items()],
                "allow_cross_question_evidence": bool(structured.get("allow_cross_question_evidence")),
                "absence_checkable": [item["id"] for item in rubric if absence_checkable(assessment, copy, item)],
                "error_sources": structured_sources(assessment, copy, rubric, proof_pages, historical=kind == "grade"),
            })
        references = assessment.get("question_references", {})
        if references:
            if questions - references.keys():
                raise HTTPException(409, "Complétez l’énoncé des questions demandées et de leurs dépendances.")
            request.update(subject="", reference="", question_references=[
                {"question": question, **{key: value for key, value in references[question].items() if key != "figure_ids"}}
                for question in sorted(questions)
            ])
        cleaned = safe_fields(request, body["student"])
        # Keep structural references intact, including a short imported student ID.
        cleaned["criteria"] = [{**item, **{k: native[k] for k in ("id", "question", "dependencies", "incompatible", "max", "step", "values")}}
                               for item, native in zip(cleaned["criteria"], rubric)]
        cleaned["regions"] = [{**item, **{key: native[key] for key in ("id", "question", "arrow_to") if key in native}}
                              for item, native in zip(cleaned["regions"], regions)]
        if references:
            cleaned["question_references"] = [
                {**item, **{key: native[key] for key in ("question", "exercise", "dependencies")}}
                for item, native in zip(cleaned["question_references"], request["question_references"])
            ]
        if structured:
            cleaned["copy_id"] = request["copy_id"]
            for field in ("absence_checkable", "error_sources"):
                cleaned["structured_reference"][field] = request["structured_reference"][field]
        images = []
        if visual:
            selector["provider"] = "openai"
            evidence = []
            scope = {item["id"] for item in rubric}
            for region in usable_regions:
                page_id = region["page_id"]
                if region["kind"] not in VISUAL_KINDS or page_id not in masks or page_id not in pages:
                    continue
                if region["id"] not in linked and not scope.intersection(dependent(assessment, region_criteria(assessment, region))):
                    continue
                evidence.append({"region_id": region["id"], "page_id": str(page_id), "image_index": len(evidence) + 1,
                                 "box": region["box"]})
                images.append({"digest": pages[page_id]["digest"], "boxes": masks[page_id], "crop": region["box"]})
            if len(images) > MAX_IMAGES:
                raise HTTPException(409, "Trop de preuves visuelles pour un envoi. Choisissez une question ou un critère ciblé.")
            if evidence:
                cleaned["visual_evidence"] = evidence
        context = {"payload": cleaned, "images": images, "criterion_ids": [item["id"] for item in rubric]}
        if structured:
            context["proof_pages"] = proof_pages
        if reference_review:
            context["reference_review_criteria"] = reference_review
        if visual_blocked:
            context["visual_review_criteria"] = visual_blocked
    if kind == "read" and source.get("provider") and source.get("model") and not source.get("plan_trial"):
        context["reading_fingerprints"] = reading_fingerprints(assessment)
    prompt_version, schema_version = contract_versions(bool(structured))
    return {**context, "kind": kind, "copy_version": copy["version"], "reference_version": assessment["version"],
            "prompt_version": prompt_version, "schema_version": schema_version,
            "selector": selector}


def still_current(store, conn, target, prepared, *, body=None):
    if "selector" not in prepared:
        body = current(conn, target, history=False) if body is None else body
        return (body["copy"]["version"] == prepared["copy_version"] and
                body["assessment"]["version"] == prepared["reference_version"])
    try:
        fresh = plan(store, conn, target, source=prepared["selector"], body=body)
    except HTTPException:
        return False
    if ((prepared["selector"].get("verification_reason") or prepared.get("strict_copy_version"))
            and fresh["copy_version"] != prepared["copy_version"]):
        return False
    if "reading_fingerprints" in prepared:
        assessment = (body if body is not None else current(conn, target, history=False))["assessment"]
        if reading_fingerprints(assessment) != prepared["reading_fingerprints"]:
            return False
    return all(fresh.get(key) == prepared.get(key) for key in ("payload", "images", "reference_version",
                "prompt_version", "schema_version", "feedback_basis", "proof_pages", "reference_review_criteria"))


CRITICAL_SYMBOL = re.compile(r"[-−+±∓×÷≤≥<>=≠^√*/²³]|(?<=\d)[.,](?=\d)")


def reading_signals(region, page, *, previous=None, omitted=False):
    values = set()
    if min(page["width"], page["height"]) < 700:
        values.add("low_resolution")
    if page["blank"]:
        values.add("almost_blank")
    if omitted or region["unreadable"]:
        values.add("omitted_region")
    if region.get("issue"):
        values.add("reported_doubt")
    if region.get("continued") or (region["kind"] == "code" and region.get("alternatives")):
        values.add("structure")
    alternatives = [*region.get("alternatives", []), *([previous] if previous is not None else [])]
    symbols = CRITICAL_SYMBOL.findall(region["text"])
    if any(CRITICAL_SYMBOL.findall(item) != symbols for item in alternatives):
        values.add("critical_symbol")
    if previous is not None:
        values.add("read_divergence")
    if region["kind"] == "formula" and numeric_equality_holds(region["text"]) is False:
        values.add("numeric_inconsistency")
    if region["impact"] >= 3:
        values.add("pedagogical_impact")
    return sorted(values)


def retain_reading_alert(copy, assessment, region, signal, changed):
    previous = set(region.get("doubt_signals", []))
    if signal in previous:
        return False
    region["doubt_signals"] = sorted(previous | {signal})
    if region["id"] in copy.get("reading_acceptances", {}):
        region.update(validated=False, issue="Relisez cette région auparavant acceptée par échantillonnage.",
                      impact=max(1, region.get("impact", 0)))
        changed.update(region_criteria(assessment, region))
        changed.update(anchored_criteria(assessment, copy, {region["id"]}))
    return True


def check_structured_output(assessment, copy, prepared, entries):
    try:
        result = StructuredGrading.model_validate(entries)
    except ValueError:
        raise HTTPException(422, "La correction ne respecte pas le contrat structuré de l’Atelier.") from None
    context = prepared["payload"]["structured_reference"]
    if result.copy_id != str(copy["id"]) or result.copy_id != prepared["payload"]["copy_id"]:
        raise HTTPException(422, "La correction désigne une autre copie.")
    criteria = {item["id"]: item for item in assessment["rubric"]}
    allowed = {item["id"] for item in context["error_sources"]}
    current = {item.criterion_id: item.model_dump() for item in result.proposals}
    previous = {key: value for key, value in copy.get("proposals", {}).items()
                if not value.get("stale") and value.get("reference_version") == assessment["version"]}
    combined = {**previous, **current}
    for key, item in current.items():
        if item["status"] == "non_traite" and key not in context["absence_checkable"]:
            raise HTTPException(422, "L’absence de réponse ne peut pas être établie pour ce critère.")
        if source := item.get("erreur_source"):
            if source not in allowed or source not in criteria or source == key:
                raise HTTPException(422, "L’origine de la propagation ne fait pas partie des preuves admissibles.")
            if source in current and (current[source]["status"] not in {"incorrect", "partiel"}
                                      or not current[source].get("region_id")):
                raise HTTPException(422, "Une propagation doit partir d’une erreur évaluée avec preuve.")
            visited = {key}
            while source:
                if source in visited:
                    raise HTTPException(422, "Les origines d’erreurs proposées forment une boucle.")
                visited.add(source)
                source = combined.get(source, {}).get("erreur_source")
    return [item.model_dump() for item in result.proposals]


def apply_analysis(conn, job, entries):
    identifier = job["target"]
    plan_data = load(job["payload"])["plan"]
    body = current(conn, identifier, history=False)
    copy, assessment = body["copy"], body["assessment"]
    if not still_current(None, conn, identifier, plan_data):
        return {"applied": False, "reason": "Les données ont changé pendant l’analyse. Résultat conservé dans l’historique."}
    if job["kind"] == "feedback":
        try:
            validate_drafts(plan_data["payload"], entries)
        except ProviderError as error:
            raise HTTPException(422, str(error)) from None
        return {"applied": True, "draft_only": True}
    if job["kind"] == "read":
        allowed = set(plan_data["payload"]["page_ids"])
        questions = set(plan_data["payload"]["question_ids"])
        rows = entries["regions"]
        prepared = []
        pages = {item["id"]: item for item in body["pages"]}
        for region in rows:
            if region["page_id"] not in allowed or not valid_box(region["box"]):
                raise HTTPException(422, "Région apparentée à une page inconnue ou hors limites.")
            if region["question"] is not None and region["question"] not in questions:
                raise HTTPException(422, "La région désigne une question inconnue.")
            prepared.append({**region, "id": f"R{uuid.uuid4().hex[:14]}", "page_id": int(region["page_id"]),
                             "kind": KINDS.get(region["kind"], region["kind"]),
                             "text": region["text"] or "", "presentation": region["presentation"] or "",
                             "question": region["question"] or "",
                             "validated": False, "issue": region["issue"] or ("Région non interprétée" if region["text"] is None else None),
                             "impact": region["impact"] or (2 if region["text"] is None else 0),
                             "resolution": "", "continuation": None, "crossed_out": region.get("crossed_out", False),
                             "margin": region.get("margin", False), "continued": region.get("continued", False),
                             "unreadable": region["text"] is None and KINDS.get(region["kind"], region["kind"]) not in {"figure", "graph", "table"},
                             "contradiction": False})
        omitted = allowed - {str(region["page_id"]) for region in prepared}
        for page_id in omitted:
            prepared.append({"id": f"R{uuid.uuid4().hex[:14]}", "page_id": int(page_id), "box": [0, 0, 1, 1],
                             "kind": "mixed", "text": "", "presentation": "", "question": "",
                             "issue": "Aucune région proposée. Contrôlez la page.", "impact": 2, "alternatives": [],
                             "validated": False, "resolution": "", "continuation": None, "crossed_out": False, "unreadable": True})
        changed = set()
        new_regions = []
        mutated = False
        for region in prepared:
            source_page = pages[region["page_id"]]
            signals = reading_signals(region, source_page)
            region["doubt_signals"] = signals
            if "critical_symbol" in signals and region["alternatives"]:
                region["impact"] = max(region["impact"], 4)
                region["issue"] = region["issue"] or "Relisez le symbole déterminant dans les lectures alternatives."
            elif "low_resolution" in signals and not region["issue"]:
                region["issue"] = "Résolution faible. Vérifiez cette région sur la page."
                region["impact"] = max(region["impact"], 1)
            elif "numeric_inconsistency" in signals and not region["issue"]:
                region["issue"] = "Égalité numérique incohérente. Contrôlez ce qui figure sur le scan."
                region["impact"] = max(region["impact"], 1)
            same_page = [old for old in copy["regions"] if old["page_id"] == region["page_id"]]
            if any(all(old.get(key) == value for key, value in region.items() if key != "id") for old in same_page):
                continue
            existing = [old for old in same_page if old["validated"]]
            if existing:
                if str(region["page_id"]) in omitted:
                    for old in existing:
                        mutated |= retain_reading_alert(copy, assessment, old, "omitted_region", changed)
                    continue
                overlaps = [old for old in existing if overlaps_box(old["box"], region["box"])]
                if not overlaps:
                    mutated = True
                    copy["regions"].append(region)
                    new_regions.append(region)
                    changed.update(region_criteria(assessment, region))
                for old in overlaps:
                    text, previous = region["text"], old["text"]
                    if "code" not in (region["kind"], old["kind"]):
                        text, previous = text.strip(), previous.strip()
                    if text == previous and old["kind"] == "formula" and "numeric_inconsistency" in signals:
                        mutated |= retain_reading_alert(copy, assessment, old, "numeric_inconsistency", changed)
                    if text.strip() and text != previous:
                        mutated = True
                        retain_reading_alert(copy, assessment, old, "read_divergence", changed)
                        old["contradiction"] = True
                        old["issue"] = "Nouvelle lecture différente de la lecture validée."
                        old["impact"] = max(1, old.get("impact", 0))
                        old["doubt_signals"] = sorted(set(old.get("doubt_signals", [])) |
                                                       set(reading_signals(region, source_page, previous=old["text"])))
                        if "critical_symbol" in old["doubt_signals"]:
                            old["impact"] = max(4, old["impact"])
                        old["alternatives"] = list(dict.fromkeys([*old.get("alternatives", []), region["text"]]))[:25]
                        changed.update(region_criteria(assessment, old))
                        changed.update(anchored_criteria(assessment, copy, {old["id"]}))
            else:
                mutated = True
                copy["regions"].append(region)
                new_regions.append(region)
                changed.update(region_criteria(assessment, region))
        invalidate(copy, dependent(assessment, changed))
        if mutated:
            persist(conn, copy, "lecture assistée", invalidate_snapshot=bool(changed))
            if new_regions and "reading_fingerprints" in plan_data:
                capture_origins(conn, identifier, job["id"], new_regions)
        return {"applied": mutated, "regions": len(prepared)}
    allowed = set(plan_data["criterion_ids"])
    structured = "structured_reference" in plan_data["payload"]
    proposals = (check_structured_output(assessment, copy, plan_data, entries) if structured else entries["proposals"])
    given = [proposal["criterion_id"] for proposal in proposals]
    if len(set(given)) != len(given) or set(given) != allowed:
        raise HTTPException(422, "Critères inconnus, en double ou manquants dans la proposition.")
    sent_regions = {region["id"]: region for region in plan_data["payload"]["regions"]}
    evidenced = {item["region_id"] for item in plan_data["payload"].get("visual_evidence", [])}
    for proposal in proposals:
        anchor = proposal.get("region_id")
        if anchor and anchor not in sent_regions:
            raise HTTPException(422, "La proposition désigne une région absente du périmètre envoyé.")
        if structured and (quote := proposal.get("quote")) and (not quote.strip() or "[masqué]" in quote
                or quote not in sent_regions[anchor]["text"].replace("[masqué]", "\0")):
            raise HTTPException(422, "La citation ne figure pas dans le contexte préparé pour ce résultat.")
        if anchor and proposal["points"] is not None and not proposal.get("quote") and anchor not in evidenced:
            raise HTTPException(422, "La preuve visuelle invoquée n’a pas été envoyée. Une citation vérifiée est nécessaire.")
    validated = [check_proposal(assessment, copy, proposal) for proposal in proposals]
    spelling = {rule["criterion_id"] for rule in copy["accommodations"] if rule["instruction"] == SPELLING_RULE}
    keys = set()
    for proposal in validated:
        key = proposal["criterion_id"]
        if key in spelling and proposal["points"] is not None and SPELLING_PENALTY.search(proposal["observation"]):
            proposal.update(points=None, observation=(
                "Arbitrez ce critère. Le motif reçu mentionne une pénalité d’orthographe visée par la règle confirmée."
            ))
            if structured:
                proposal.update(status="a_verifier", erreur_source=None)
        previous = copy["proposals"].get(key)
        if previous:
            proposal["previous_analysis"] = {
                field: previous.get(field) for field in ("job_id", "points", "observation", "region_id", "quote")
            }
        proposal["job_id"] = job["id"]
        if structured:
            proposal.update(reference_version=plan_data["reference_version"], reading_revision=plan_data["copy_version"],
                            proof_page=plan_data["proof_pages"].get(proposal.get("region_id")))
        copy["proposals"][key] = proposal
        if proposal.get("contradiction") and proposal.get("region_id"):
            for region in copy["regions"]:
                if region["id"] == proposal["region_id"]:
                    retain_reading_alert(copy, assessment, region, "read_divergence", keys)
                    region["contradiction"] = True
                    region["issue"] = "L’analyse contredit la lecture validée. Relisez la région."
                    region["impact"] = max(1, region.get("impact", 0))
                    keys.update(region_criteria(assessment, region))
                    keys.update(anchored_criteria(assessment, copy, {region["id"]}))
        elif proposal.get("contradiction"):
            raise HTTPException(422, "Une contradiction de lecture doit désigner une région.")
    invalidate(copy, dependent(assessment, keys))
    persist(conn, copy, "analyse ciblée" if job["kind"] == "verify" else "correction proposée",
            invalidate_snapshot=bool(keys))
    return {"applied": True, "proposals": len(validated)}


def overlaps_box(a, b):
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[0]+a[2], b[0]+b[2]), min(a[1]+a[3], b[1]+b[3])
    return left < right and top < bottom


def require_source_digest(expected, observed):
    if observed != expected:
        raise HTTPException(409, "Les octets de la page préparée ne correspondent plus à l’empreinte autorisée.")


def prepared_images(store, entry, *, verify_sources):
    images = []
    for image in entry["images"]:
        source = (store.blobs / image["digest"]).read_bytes()
        if verify_sources or "reading_fingerprints" in entry or "crop" in image:
            require_source_digest(image["digest"], hashlib.sha256(source).hexdigest())
        if "crop" in image:
            images.append(masked_page(source, image["boxes"], crop=image["crop"]))
        else:
            images.append(masked_page(source, image["boxes"]))
    return images


def preflight_request_fingerprint(store, model, kind, entry):
    images = entry["images"]
    envelope = inference_envelope("openai", model, kind, entry["payload"], len(images))
    if not images:
        return request_fingerprint(envelope)

    # Called in the preflight's write transaction. Keep only SHA-256 pairs in this Store.
    cache = store.preflight_fingerprints
    key = image_preparation_key(envelope, images, document_limits())
    if key in cache:
        for digest in {image["digest"] for image in images}:
            with (store.blobs / digest).open("rb") as source:
                require_source_digest(digest, hashlib.file_digest(source, "sha256").hexdigest())
        return cache[key]
    rendered = prepared_images(store, entry, verify_sources=True)
    authorized = request_fingerprint(attach_images(envelope, rendered))
    if len(cache) >= 128:
        del cache[next(iter(cache))]
    cache[key] = authorized
    return authorized


def run_inference(store, job, entry, before_send):
    request = load(job["payload"])
    limited = bool(request.get("plan_trial"))
    images = prepared_images(store, entry, verify_sources=limited or "request_sha256" in entry)
    options = {"expected_identity": request["identity"]}
    if "request_sha256" in entry:
        options["expected_request"] = entry["request_sha256"]
    if limited or request.get("single_send"):
        options["before_request"] = before_send
    elif not before_send():
        return None
    try:
        result = infer(store.config, job["provider"], job["model"], job["kind"], entry["payload"], images,
                       **options)
    except ProviderError as error:
        if error.details:
            error.details["image_hashes"] = [hashlib.sha256(image).hexdigest() for image in images]
        raise
    if result is not None:
        result["image_hashes"] = [hashlib.sha256(image).hexdigest() for image in images]
    return result


def qualification_payload(kind):
    if kind == "read":
        image = Image.new("RGB", (1000, 480), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 46)
        draw.multiline_text((30, 35), "x² − 4 = 0\n\ndef carre(n):\n    return n * n", font=font,
                            fill="#24304a", spacing=14)
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=95)
        return {"page_ids": ["fictive"], "language": "fr"}, [output.getvalue()]
    return {"profile": "Première EDS NSI", "subject": "Définir une fonction carre(n) qui renvoie le carré de n.",
            "reference": "def carre(n):\n    return n ** 2",
            "criteria": [{"id": "C1", "question": "Q1", "label": "Renvoie le carré pour une entrée entière", "max": "1",
                          "rules": "Accepter une multiplication de n par lui-même."}],
            "regions": [{"id": "R1", "question": "Q1", "text": "def carre(n):\n    return n * n", "kind": "code"}],
            "complete": True}, []


def qualify(store, job, identity):
    kind = job["kind"].removeprefix("qualify_")
    payload, images = qualification_payload(kind)
    result = infer(store.config, job["provider"], job["model"], kind, payload, images, expected_identity=identity)
    if kind == "read":
        regions = result["result"]["regions"]
        text = "\n".join((r["text"] or "") for r in regions)
        ok = bool(regions and all(r["page_id"] == "fictive" for r in regions)
                  and re.search(r"x(?:²|\^\{?2\}?)\s*[-−]\s*4\s*=\s*0", text)
                  and re.search(r"(?m)^ {4}return n\s*\*\s*n", text) and "def carre(n):" in text)
    else:
        proposals = result["result"]["proposals"]
        ok = len(proposals) == 1 and proposals[0]["criterion_id"] == "C1" and proposals[0]["region_id"] == "R1" and (
            proposals[0]["points"] in {"1", "1.0", "1.00", "1.000", "1.0000", "1.00000", "1.000000"}
            and bool(proposals[0]["quote"]) and proposals[0]["quote"] in payload["regions"][0]["text"]
            and not proposals[0]["contradiction"]
        )
    if not ok:
        failure = ProviderError("invalid_response", "Le résultat ne satisfait pas le cas pédagogique fictif.",
                                usage=result["usage"], request_id=result.get("request_id"), http_status=result.get("http_status"))
        failure.details.update(result)
        raise failure
    result["qualification"] = record_qualification(store.config, job["provider"], job["model"], kind, result, identity)
    return result
