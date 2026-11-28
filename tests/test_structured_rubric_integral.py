import csv
import hashlib
import io
import json
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import HTTPException
from PIL import Image, ImageDraw, ImageFont
from pypdfium2 import PdfDocument

from atelier.assistance import apply_analysis, plan
from atelier.providers import _inference_body, _parse_inference
from atelier.store import dump, one

from test_audit_pedagogie import copy_from_image, patch_copy, png, post_json
from test_providers import response
from test_receipts import browser
from test_structured_rubric_correction import proposal
from test_structured_rubric_routes import activation, inspect_activation, save, upload


ORIGINAL = Path(__file__).with_name("fixtures") / "bareme-continuite-terminale.json"
SOURCE_SHA256 = "d70e8c7eeb09646cf048bd1925f5476a5298f00fd15ee3e97e0109050c7afe3d"
DECOMPOSED = "La fonction g croît. si 1≤x≤2, ses valeurs vérifient g(1)=5/3 ≤ g(x) ≤ g(2)=2."
DECOMPOSED_COMPLETE = f"{DECOMPOSED} La borne 5/3 dépasse 1 et la borne haute vaut 2, donc g([1,2])⊂[1,2]."
DIRECT = "Si 1≤x≤2, alors g(x)−1=(x+1)/3≥0 et 2−g(x)=(2−x)/3≥0. Cela prouve 1≤g(x)≤2."
GROWTH_AND_BOUND = "La suite est croissante et majorée par 2."
CONVERGENCE = "Le théorème des suites monotones donne la convergence."
POSITIVE_QUESTIONS = {"1.1", "1.2", "1.3", "2.1"}
PARTIAL_UNITS = {"2.2.1": 1, "2.2.2": 2, "2.2.3": 2, "2.2.4": 2, "2.2.5": 2,
                 "2.2.6": 1, "3.1.6": 3, "3.3.1": 3}
GROUPS = [
    ("1.1", "f′(x)=−2x<0 car x≥1. La fonction est strictement décroissante. f(1)=2 et f(2)=−1.", []),
    ("1.2", "Le polynôme f est continu et 0 est entre −1 et 2. Le TVI assure un zéro dans ]1,2[.\nLa décroissance stricte garantit son unicité.", []),
    ("1.3", "f(1,73)=0,0071>0 et f(1,74)=−0,0276<0. Le zéro est encadré par 1,73 et 1,74.\nL’amplitude est 0,01.", []),
    ("2.1", "p′(x)=3x²−12 s’annule en −2 et 2. Les variations sont croissance, décroissance, croissance.\np(−2)=19, p(2)=−13. Le terme en x³ impose les limites −∞ et +∞.", []),
    ("2.2", "p est continu. p(−4)=−13, p(−2)=19, p(0)=3, p(1)=−8, p(2)=−13 et p(4)=19.\nLe TVI donne un zéro dans ]−4,−2[. L’intervalle ]0,1[ est sur la branche centrale.",
     [f"2.2.{index}" for index in range(1, 7)]),
    ("3.1", DECOMPOSED, ["3.1.6"]),
    ("3.1", DIRECT, ["3.1.6"]),
    ("3.3", f"{GROWTH_AND_BOUND}\n{CONVERGENCE}", ["3.3.1"]),
    ("3.1", DECOMPOSED_COMPLETE, ["3.1.6"]),
    ("3.3", "[calcul barré]", ["3.3.4"]),
]


def synthetic_page():
    image = Image.new("RGB", (1600, 1300), "white")
    font = ImageFont.truetype("DejaVuSans.ttf", 24)
    canvas = ImageDraw.Draw(image)
    regions = []
    for index, (question, literal, keys) in enumerate(GROUPS):
        y = 38 + index * 130
        canvas.multiline_text((30, y), f"{question}  {literal}", fill="black", font=font)
        regions.append({"id": f"R{index + 1}", "question": question, "validated": True,
                        "text": literal, "criterion_ids": keys,
                        "box": [.01, (y - 4) / image.height, .98, .065]})
    regions[-1].update(validated=False, issue="Écriture barrée à confirmer", impact=2)
    return png(image), regions


def prepared_request(store, copy_id, kind, **scope):
    with store.transaction() as conn:
        prepared = plan(store, conn, copy_id, source={"kind": kind, "provider": "openai", **scope})
    sent = _inference_body("openai", "modele-fictif-local", kind, prepared["payload"], [])
    assert sent["text"]["format"]["strict"] is True
    return prepared, json.loads(sent["input"][0]["content"][0]["text"])


def injected_result(store, copy_id, kind, prepared, proposals, job_id):
    output = {"copy_id": str(copy_id), "status": "a_verifier" if any(
        item["points"] is None for item in proposals) else "corrigee", "proposals": proposals}
    parsed = _parse_inference(response(output), kind, structured=True)["result"]
    with store.transaction(write=True) as conn:
        return apply_analysis(conn, {"id": job_id, "kind": kind, "target": copy_id, "payload": dump({"plan": prepared})}, parsed)


def pdf_text(content):
    with PdfDocument(content) as document:
        parts = []
        for index in range(len(document)):
            with closing(document[index]) as page, closing(page.get_textpage()) as text:
                parts.append(text.get_text_bounded())
        return " ".join(" ".join(parts).split())


def decision(client, copy_path, copy, key, points, region, motive):
    request = {"version": copy["version"], "criterion_id": key, "points": points, "motive": motive}
    if region:
        request["region_id"] = region
    return post_json(client, copy_path + "/decisions", request)["copy"]


def test_integral_original_rules_uncertainty_arbitration_and_exports(tmp_path):
    raw_page, regions = synthetic_page()
    store, copy_id, page_id = copy_from_image(tmp_path, raw_page, profile="Terminale EDS mathématiques")
    with store.transaction() as conn:
        assessment_id = one(conn, "SELECT assessment_id FROM submission WHERE id=?", (copy_id,))["assessment_id"]
    source_path = f"/api/v1/assessments/{assessment_id}"
    copy_path = f"/api/v1/copies/{copy_id}"
    original = ORIGINAL.read_bytes()
    source = json.loads(original)
    source_criteria = {item["id"]: item for q in source["questions"] for item in q["criteres"]}

    with browser(store) as client:
        preview, _ = upload(client, source_path, original, "Bareme_synthetique_iterations(1).json")
        assert preview["digest"] == hashlib.sha256(original).hexdigest() == SOURCE_SHA256
        assert (len(preview["questions"]), len(preview["criteria"]), preview["max_units"], preview["total_points"]) == (10, 53, 80, "20")
        assert not preview["source_matches"]
        payload = activation(client, source_path, preview, arbitrations={
            "3.1": {"resolution": "confirmed", "reason": "Voie directe complète ou voie décomposée, une seule notation."},
            "3.3": {"resolution": "confirmed", "reason": "Croissance et majoration donnent 1 unité. La déduction donne les 2 unités supplémentaires."},
        })
        assert inspect_activation(client, source_path, payload)["blocked_questions"] == []
        assessment = save(client, source_path, payload)
        kept = assessment["structured_rubric"]
        assert kept["confirmed"] and {"3.1", "3.3"} == set(kept["arbitrations"])
        assert client.get(f"/api/v1/documents/{preview['source_id']}/original").content == original
        for row in regions:
            row["page_id"] = page_id
        copy = client.get(copy_path).json()["copy"]
        copy = patch_copy(client, copy_path, {"version": copy["version"], "regions": regions})
        assert copy["score"]["criterion_states"]["3.3.4"] == "en_attente_lecture"
        assert copy["score"]["criterion_states"]["2.3a.1"] == "non_evalue"
        _, other = prepared_request(store, copy_id, "grade", question="1.1")
        assert "1.1.1" in {item["id"] for item in other["criteria"]}
        not_yet, _ = prepared_request(store, copy_id, "grade", question="3.3")
        assert "3.3.4" not in not_yet["criterion_ids"]
        assert not not_yet["payload"]["structured_reference"]["absence_checkable"]

        copy = decision(client, copy_path, copy, "1.1.1", "0.5", "R1", "La dérivée de f est exacte.")
        assert (copy["score"]["total"], copy["score"]["maximum"], copy["score"]["grade"]) == ("0.5", "20.00", None)
        assert len(copy["score"]["missing"]) == 52
        assert copy["score"]["bounds_on_20"] == ["0.50", "20.00"]
        assert client.post(copy_path + "/finalize", json={"version": copy["version"]}).status_code == 409
        regions[-1].update(validated=True, crossed_out=True, issue=None, impact=0,
                           resolution="La rature visible annule le calcul.")
        copy = patch_copy(client, copy_path, {"version": copy["version"], "regions": regions})

        prepared, grade = prepared_request(store, copy_id, "grade")
        assert len(prepared["criterion_ids"]) == 53
        assert set(grade["structured_reference"]["absence_checkable"]) >= {"2.3a.1", "3.3.4"}
        for key in ("3.1.6", "3.3.1"):
            item = next(item for item in grade["criteria"] if item["id"] == key)
            assert item["label"] == source_criteria[key]["attendu"]
            assert item["max"] == "0.75"
            assert item["values"] == (["0", "0.25", "0.5", "0.75"] if key == "3.1.6" else ["0", "0.25", "0.75"])
        assert grade["structured_reference"]["rules"] == source["consignes"]
        assert grade["structured_reference"]["reference_version"] == assessment["version"]

        points, proposals = {}, []
        for item in assessment["rubric"]:
            key = item["id"]
            units = source_criteria[key]["max_unites"] if item["question"] in POSITIVE_QUESTIONS else PARTIAL_UNITS.get(key, 0)
            points[key] = Decimal(units) * Decimal("0.25")
            if key == "3.3.1":
                proposals.append(proposal(key, None, "a_verifier", "R8", 1, GROWTH_AND_BOUND) | {
                    "observation": "Le lien entre les conditions et la conclusion demande un arbitrage."})
            elif units:
                evidence = next(row for row in regions if row["question"] == item["question"]
                                and (not row["criterion_ids"] or key in row["criterion_ids"]))
                if key == "3.1.6":
                    evidence = regions[6]  # La voie directe donne le crédit entier sans cumuler avec R6.
                status = "valide" if points[key] == Decimal(item["max"]) else "partiel"
                proposals.append(proposal(key, str(points[key]), status, evidence["id"], 1,
                                          evidence["text"].splitlines()[0]) | {"observation": "Éléments observables dans la preuve fictive."})
            else:
                proposals.append(proposal(key, "0", "non_traite", None, None, None) | {
                    "observation": "Le périmètre relu ne contient pas de réponse pour ce critère."})
        assert sum(points.values()) == 10

        with pytest.raises(HTTPException, match="manquants"):
            injected_result(store, copy_id, "grade", prepared, proposals[:-1], 101)
        assert client.get(copy_path).json()["copy"]["proposals"] == {}
        assert injected_result(store, copy_id, "grade", prepared, proposals, 102) == {"applied": True, "proposals": 53}
        copy = client.get(copy_path).json()["copy"]
        assert copy["proposals"]["3.3.1"]["status"] == "a_verifier"
        assert copy["proposals"]["3.3.1"]["points"] is None
        assert copy["proposals"]["3.3.4"]["status"] == "non_traite" and copy["proposals"]["3.3.4"]["points"] == "0"
        assert copy["proposals"]["3.1.6"]["proof_page"]["page_pdf"] == 1
        assert copy["proposals"]["3.1.6"]["quote"] == DIRECT
        tentative = copy["score"]["proposal_score"]
        assert (tentative["total"], tentative["pending"], tentative["missing"], tentative["grade"]) == ("9.25", "0.75", ["3.3.1"], None)
        assert tentative["bounds_on_20"] == ["9.25", "10.00"]

        for proposed in proposals:
            key = proposed["criterion_id"]
            if key not in {"1.1.1", "3.3.1"}:
                motive = ("La preuve directe établit les deux inégalités. Une seule voie est créditée."
                          if key == "3.1.6" else proposed["observation"])
                copy = decision(client, copy_path, copy, key, proposed["points"], proposed["region_id"], motive)
        assert copy["score"]["missing"] == ["3.3.1"]
        assert copy["score"]["bounds_on_20"] == ["9.25", "10.00"]
        assert copy["score"]["grade"] is None
        assert copy["score"]["criterion_states"]["3.3.1"] == "en_attente_arbitrage"
        assert client.post(copy_path + "/finalize", json={"version": copy["version"]}).status_code == 409
        assert client.get(copy_path + "/export").status_code == 409
        assert not client.get(source_path + "/export?format=json").json()["snapshots"]
        assert not list(csv.DictReader(io.StringIO(client.get(source_path + "/export").content.decode("utf-8-sig")), delimiter=";"))
        draft_pdf = client.get(copy_path + "/export?provisional=true")
        assert draft_pdf.status_code == 200
        draft_text = pdf_text(draft_pdf.content)
        assert "Note en attente" in draft_text and "PROVISOIRE" in draft_text
        assert "10,00 / 20" not in draft_text

        complete_route, context = prepared_request(store, copy_id, "verify", question="3.1", criterion_id="3.1.6",
                                                    verification_reason="Vérifier la voie décomposée complète.")
        alternative = proposal("3.1.6", "0.75", "valide", "R9", 1, DECOMPOSED_COMPLETE) | {
            "observation": "L’encadrement, les deux bornes et la conclusion sont établis."}
        assert injected_result(store, copy_id, "verify", complete_route, [alternative], 103)["proposals"] == 1
        assert client.get(copy_path).json()["copy"]["proposals"]["3.1.6"]["quote"] == DECOMPOSED_COMPLETE

        for key, question, valid, invalid in (
            ("3.1.6", "3.1", proposal("3.1.6", "0.25", "partiel", "R6", 1, DECOMPOSED) | {
                "observation": "Seul l’encadrement par monotonie est justifié dans cette preuve."},
             proposal("3.1.6", "1.00", "valide", "R7", 1, DIRECT)),
            ("3.3.1", "3.3", proposal("3.3.1", "0.25", "partiel", "R8", 1, GROWTH_AND_BOUND),
             proposal("3.3.1", "0.50", "partiel", "R8", 1, CONVERGENCE)),
        ):
            targeted, context = prepared_request(store, copy_id, "verify", question=question, criterion_id=key,
                                                 verification_reason="Vérifier le crédit proposé sur la preuve.")
            only, = context["criteria"]
            assert only["id"] == key and only["label"] == source_criteria[key]["attendu"]
            assert context["structured_reference"]["rules"] == grade["structured_reference"]["rules"]
            assert context["structured_reference"]["reference_version"] == assessment["version"]
            assert "proposals" not in context and "decisions" not in context
            with pytest.raises(HTTPException, match="barème"):
                injected_result(store, copy_id, "verify", targeted, [invalid], 103)
            with pytest.raises(HTTPException, match="double"):
                injected_result(store, copy_id, "verify", targeted, [valid, valid], 104)
            with pytest.raises(HTTPException, match="citation"):
                injected_result(store, copy_id, "verify", targeted, [{**valid, "quote": "Extrait absent du texte préparé"}], 104)
            assert injected_result(store, copy_id, "verify", targeted, [valid], 105)["proposals"] == 1
            copy = client.get(copy_path).json()["copy"]
            assert copy["proposals"][key]["points"] == "0.25"

        copy = decision(client, copy_path, copy, "3.3.1", "0.75", "R8",
                        "Croissance et majoration établies, puis convergence déduite par le théorème.")
        assert copy["decisions"]["3.1.6"]["points"] == "0.75"
        assert copy["score"]["proposal_score"]["grade"] == "9.00"
        assert copy["score"]["grade"] == "10.00"
        snapshot = post_json(client, copy_path + "/finalize", {"version": copy["version"]})
        assert len(snapshot["assessment"]["rubric"]) == len(snapshot["copy"]["decisions"]) == 53
        assert snapshot["assessment"]["structured_rubric"]["digest"] == SOURCE_SHA256
        assert snapshot["score"]["missing"] == [] and set(snapshot["score"]["criterion_states"].values()) == {"evalue"}
        assert Decimal(snapshot["score"]["total"]) / Decimal("0.25") == 40
        assert Decimal(snapshot["score"]["maximum"]) / Decimal("0.25") == 80
        reopened, = client.get(source_path + "/export?format=json").json()["snapshots"]
        assert reopened == snapshot
        assert reopened["copy"]["decisions"]["3.3.1"]["motive"].startswith("Croissance et majoration établies")
        assert reopened["copy"]["decisions"]["3.1.6"]["region_id"] == "R7"
        assert reopened["copy"]["decisions"]["3.1.6"]["motive"].startswith("La preuve directe")
        exported, = csv.DictReader(io.StringIO(client.get(source_path + "/export").content.decode("utf-8-sig")), delimiter=";")
        assert (exported["points"], exported["maximum"], exported["note_sur_20"], exported["statut"]) == ("10,00", "20,00", "10,00", "Validée")
        assert exported["version_references"] == str(assessment["version"]) and exported["bareme_json_sha256"] == SOURCE_SHA256
        final_text = pdf_text(client.get(copy_path + "/export").content)
        assert "10,00 / 20 · 10,00 / 20,00 points" in final_text
        assert f"Références v{assessment['version']}" in final_text and SOURCE_SHA256[:12] in final_text
        assert "En attente" not in final_text
