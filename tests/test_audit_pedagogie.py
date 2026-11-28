import io
import json

import httpx
import pytest
from PIL import Image, ImageDraw, ImageFont

from atelier import providers
from atelier.assessment_routes import AssessmentInput, create_assessment, update_rubric
from atelier.assistance import plan
from atelier.copies import CopyInput, create_copy
from atelier.documents import prepare_upload
from atelier.grading import RubricInput
from atelier.jobs import claim, enqueue, set_budget
from atelier.school import CsvInput, PROFILES, import_csv
from atelier.store import Store, one
from atelier.worker import apply_import, process

from test_providers import response, transport
from test_receipts import browser


def printed(text, font_size=80):
    image = Image.new("RGB", (1300, 530), "white")
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", font_size)
    ImageDraw.Draw(image).multiline_text((70, 88), text, fill="black", font=font)
    return png(image)


def png(image):
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def copy_from_image(tmp_path, raw, *, profile=PROFILES[0], subject="", reference="", rubric=None):
    store = Store(tmp_path)
    store.init()
    records = prepare_upload("copie-fictive.png", raw, store.blobs)
    with store.transaction(write=True) as conn:
        import_csv(conn, CsvInput(csv="student_id;nom;prenom;classe\n001;FICTIF;Camille;TD", year="2026-2027"))
        student = one(conn, "SELECT id FROM student")
        group = one(conn, "SELECT id FROM school_group")
        assessment = create_assessment(conn, AssessmentInput(
            group_id=group["id"], title="Audit pédagogique", date="2026-11-22", profile=profile))
        update_rubric(conn, assessment["id"], RubricInput(
            version=assessment["version"], subject=subject, reference=reference,
            rubric=rubric or [{"id": "C1", "question": "Q1", "label": "Réponse", "max": "1"}]))
        page_id = apply_import(conn, assessment["id"], records, "scan")["page_ids"][0]
        copy = create_copy(conn, assessment["id"], CopyInput(
            student_id=student["id"], complete=True, page_ids=[page_id]))
    return store, copy["id"], page_id


def process_queued(store, client, job_id):
    with store.transaction(write=True) as conn:
        job = claim(conn)
        assert job["id"] == job_id
    process(store, job)
    return client.get(f"/api/v1/jobs/{job_id}").json()


def post_json(client, path, payload, *, status=200):
    result = client.post(path, json=payload)
    assert result.status_code == status, result.text
    return result.json()


def patch_copy(client, path, payload):
    result = client.patch(path, json=payload)
    assert result.status_code == 200, result.text
    return result.json()["copy"]


def injected_inference(monkeypatch, store, client, copy_id, kind, payload, check_request):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_PROJECT_ID", raising=False)
    monkeypatch.delenv("OPENAI_ORGANIZATION", raising=False)
    monkeypatch.setattr(providers, "_secret_service_available", lambda: False)
    providers.configure_provider(store.config, {"api_key": "cle-fictive-audit"})

    def handler(request):
        body = json.loads(request.content)
        content = body["input"][0]["content"]
        check_request(json.loads(content[0]["text"]), content[1:])
        return httpx.Response(200, json=response(payload))

    transport(monkeypatch, providers, handler)
    with store.transaction(write=True) as conn:
        context = plan(store, conn, copy_id, source={"kind": kind})
        set_budget(conn, "1")
        remote_id = providers.provider_identity(store.config, "openai")
        job = enqueue(conn, kind, copy_id, {"plan": context, "identity": remote_id},
                      "openai", "fictionnel-01", "0.01")
    return process_queued(store, client, job["id"])


def region_from_ocr(page_id, text, *, box=None, **changes):
    return {"page_id": str(page_id), "box": box or [0.04, 0.08, 0.80, 0.30],
            "kind": "formula", "text": text, "presentation": None, "question": "Q1",
            "issue": None, "impact": 0, "alternatives": [], "crossed_out": False, "margin": False,
            "continued": False, **changes}


def test_second_identical_ocr_preserves_single_pending_region(tmp_path):
    store, copy_id, page_id = copy_from_image(tmp_path, printed("2 + 2 = 5"))
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        copy = client.get(path).json()["copy"]
        for _ in range(2):
            job = post_json(client, path + "/read-local",
                            {"version": copy["version"], "page_id": page_id}, status=202)
            assert process_queued(store, client, job["id"])["state"] == "awaiting_review"
            copy = client.get(path).json()["copy"]
        assert len(copy["regions"]) == 1
        assert copy["score"]["blocked"] == ["C1"]
        assert "".join(copy["regions"][0]["text"].split()) == "2+2=5"


def test_provider_question_link_with_unknown_id_is_rejected_atomically(tmp_path, monkeypatch):
    store, copy_id, page_id = copy_from_image(tmp_path, printed("2 + 2 = 5"))
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        patch_copy(client, path, {"version": 1, "masks": [{"page_id": page_id, "approved": True}]})
        payload = {"regions": [region_from_ocr(page_id, "2 + 2 = 5"),
                               region_from_ocr(page_id, "5", question="Q9")]}

        def check_request(context, images):
            assert context["question_ids"] == ["Q1"] and len(images) == 1

        job = injected_inference(monkeypatch, store, client, copy_id, "read", payload, check_request)
        assert job["state"] == "failed"
        assert client.get(path).json()["copy"]["regions"] == []


def test_first_line_python_indentation_change_surfaces_conflict(tmp_path, monkeypatch):
    code = "def f():\n    return 1"
    store, copy_id, page_id = copy_from_image(tmp_path, printed(code), profile=PROFILES[3])
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        patch_copy(client, path, {
            "version": 1, "masks": [{"page_id": page_id, "approved": True}],
            "regions": [{"id": "code", "page_id": page_id, "kind": "code", "text": code,
                         "question": "Q1", "box": [0.04, 0.08, 0.80, 0.30], "validated": True}],
        })
        alternative = "    " + code
        payload = {"regions": [region_from_ocr(page_id, alternative, kind="code")]}

        def check_request(context, images):
            assert context["profile"] == PROFILES[3] and len(images) == 1

        job = injected_inference(monkeypatch, store, client, copy_id, "read", payload, check_request)
        assert job["state"] == "awaiting_review"
        copy = client.get(path).json()["copy"]
        kept = copy["regions"][0]
        assert kept["text"] == code
        assert kept["contradiction"]
        assert kept["alternatives"] == [alternative]
        assert copy["score"]["blocked"] == ["C1"]


def test_rec06_false_visible_equality_stays_literal_and_can_be_refuted(tmp_path, monkeypatch):
    literal = "2 + 2 = 5"
    store, copy_id, page_id = copy_from_image(
        tmp_path, printed(literal), subject="Calculez 2 + 2.",
        reference="2 + 2 = 4",
        rubric=[{"id": "C1", "question": "Q1", "label": "Somme correcte", "max": "1"}],
    )
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        job = post_json(client, path + "/read-local", {"version": 1, "page_id": page_id}, status=202)
        read = process_queued(store, client, job["id"])
        assert read["result"]["engine"] == "Tesseract"
        copy = client.get(path).json()["copy"]
        region = copy["regions"][0]
        assert not region["validated"]
        assert "".join(region["text"].split()) == "".join(literal.split())
        confirmed = patch_copy(client, path, {"version": copy["version"],
                               "regions": [{**region, "kind": "formula", "validated": True}]})
        assert confirmed["regions"][0]["text"] == region["text"]

        left, right = region["text"].split("=")
        job = post_json(client, path + "/checks/math",
                        {"version": confirmed["version"], "left": left, "right": right}, status=202)
        assert process_queued(store, client, job["id"])["result"]["status"] == "not_equivalent"
        assert client.get(path).json()["copy"]["decisions"] == {}

        observation = "La somme est égale à 4. Le 5 écrit sur la copie est erroné."
        payload = {"proposals": [{"criterion_id": "C1", "points": "0", "region_id": region["id"],
                                  "quote": region["text"], "observation": observation, "contradiction": False}]}

        def check_request(context, images):
            assert context["regions"][0]["text"] == region["text"]
            assert context["reference"] == "2 + 2 = 4"
            assert not images

        job = injected_inference(monkeypatch, store, client, copy_id, "grade", payload, check_request)
        assert job["state"] == "awaiting_review"
        reviewed = client.get(path).json()["copy"]
        assert reviewed["proposals"]["C1"]["points"] == "0"
        assert reviewed["proposals"]["C1"]["observation"] == observation
        assert reviewed["score"]["grade"] is None
        assert reviewed["regions"][0]["text"] == region["text"]


def test_rec08_structured_injection_keeps_rature_marge_table_and_unreadable_figure(tmp_path, monkeypatch):
    image = Image.new("RGB", (1300, 1000), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 42)
    draw.text((100, 115), "x = 1", fill="black", font=font)
    draw.line([(99, 145), (255, 145)], fill="black", width=4)
    draw.text((950, 115), "Lire x = 2", fill="black", font=font)
    draw.rectangle((130, 280, 760, 470), outline="black", width=3)
    draw.line([(130, 375), (760, 375)], fill="black", width=3)
    draw.line([(275, 280), (275, 470)], fill="black", width=3)
    draw.text((160, 300), "x", fill="black", font=font)
    draw.text((160, 395), "f", fill="black", font=font)
    draw.line([(330, 450), (540, 398)], fill="black", width=4)
    draw.ellipse((130, 610, 590, 850), outline="#eeeeee", width=3)
    store, copy_id, page_id = copy_from_image(tmp_path, png(image))
    path = f"/api/v1/copies/{copy_id}"
    image_path = f"/api/v1/pages/{page_id}/image"
    with browser(store) as client:
        original = client.get(image_path).content
        patch_copy(client, path, {"version": 1, "masks": [{"page_id": page_id, "approved": True}]})
        payload = {"regions": [
            region_from_ocr(page_id, "x = 1", box=[.07, .11, .14, .08], crossed_out=True),
            region_from_ocr(page_id, "Lire x = 2", box=[.72, .11, .25, .09],
                            kind="text", margin=True, continued=True),
            region_from_ocr(page_id, "x\nf ↗", box=[.10, .28, .50, .20], kind="table"),
            region_from_ocr(page_id, None, box=[.09, .59, .38, .27], kind="figure",
                            question=None, issue="Contour trop pâle pour identifier une construction.", impact=3),
        ]}

        def check_request(context, images):
            assert set(context) == {"page_ids", "profile", "question_ids", "language"}
            assert len(images) == 1

        job = injected_inference(monkeypatch, store, client, copy_id, "read", payload, check_request)
        assert job["state"] == "awaiting_review"
        record = client.get(path).json()["copy"]
        first, margin, table, figure = record["regions"]
        assert first["crossed_out"] and first["text"] == "x = 1"
        assert margin["margin"] and margin["continued"] and margin["continuation"] is None
        assert table["kind"] == "table" and table["text"] == "x\nf ↗"
        assert figure["kind"] == "figure" and not figure["text"] and figure["issue"]
        assert figure["question"] == ""
        assert all(value["page_id"] == page_id and not value["validated"] for value in record["regions"])
        assert [value["box"] for value in record["regions"]] == [value["box"] for value in payload["regions"]]
        assert record["score"]["grade"] is None and record["score"]["blocked"] == ["C1"]
        assert client.get(image_path).content == original


@pytest.mark.parametrize(
    "profile,subject,reference,rows,grade",
    [
        (PROFILES[0], "Résoudre x² = 9 par une démarche justifiée.", "x = −3 ou x = 3.",
         [("M", "Isolement du carré", "x² = 9", "1", "L’équation est correctement mise sous forme de carré."),
          ("R", "Ensemble des solutions", "x = 3", "0.5", "La solution −3 manque.")], "15.00"),
        (PROFILES[0], "Développer (x − 3)(x + 3).", "x² − 9.",
         [("M", "Double distributivité", "x² + 3x − 3x − 9", "1", "Les quatre termes sont obtenus correctement."),
          ("R", "Réduction de l’expression", "x² + 9", "0", "Le terme constant doit rester −9.")], "10.00"),
        (PROFILES[1], "Dériver f(x) = x² + 4x puis étudier le signe de f′.", "f′(x) = 2x + 4.",
         [("M", "Calcul de la dérivée", "f′(x) = 2x − 4", "0", "La dérivée de 4x vaut 4."),
          ("R", "Signe de la dérivée", "négatif si x < 2, positif si x > 2", "1",
           "Le signe est cohérent avec la dérivée écrite, crédité selon le barème.")], "10.00"),
        (PROFILES[1], "Résoudre eˣ = e en isolant x.", "L’exponentielle est injective et e = e¹.",
         [("M", "Justification", "eˣ = e donc x = e", "0", "Prendre le logarithme des deux membres donne x = 1."),
          ("R", "Solution", "La solution est x = 1.", "1", "La valeur finale est exacte.")], "10.00"),
        (PROFILES[1], "Simplifier x/x en précisant son domaine.", "1 pour tout réel x ≠ 0.",
         [("M", "Simplification algébrique", "x/x = 1", "1", "La simplification vaut si le dénominateur est non nul."),
          ("R", "Valeur interdite", "pour tout x réel", "0", "Exclure x = 0 du domaine.")], "10.00"),
        (PROFILES[2], "Montrer que tout entier n non multiple de 3 vérifie n² ≡ 1 modulo 3.",
         "Les seules classes de reste possibles sont 1 et 2, dont les carrés valent 1 modulo 3.",
         [("M", "Vérification d’un exemple", "4² ≡ 1 modulo 3", "1", "Le reste de 16 est bien 1."),
          ("R", "Justification du cas général", "L’exemple prouve le cas de tout entier.", "0",
           "Étudier les deux classes modulo 3 pour couvrir tous les cas demandés.")], "10.00"),
        (PROFILES[4], "À quoi sert le DNS lorsque vous ouvrez l’adresse d’un site ?",
         "Le DNS permet de résoudre un nom de domaine en adresse IP.",
         [("R", "Relier nom de domaine et adresse", "Un service indique quelle adresse numérique\ncorrespond au nom du site.",
           "1", "La phrase relie l’adresse numérique au nom du site, ce qui décrit son rôle.")], "20.00"),
        (PROFILES[4], "À quoi sert le DNS lorsque vous ouvrez l’adresse d’un site ?",
         "Le DNS permet de résoudre un nom de domaine en adresse IP.",
         [("R", "Relier nom de domaine et adresse", "DNS et IP sont des navigateurs.",
           "0", "Expliquer comment un nom de domaine est traduit en adresse IP.")], "0.00"),
    ],
    ids=["racine-manquante", "signe-final", "REC-11", "REC-12", "domaine", "exemple-et-preuve",
         "REC-14-reformulation", "REC-14-mots-cles"],
)
def test_disciplinary_rubric_applies_only_explicit_reviewed_points(tmp_path, profile, subject, reference, rows, grade):
    rubric = [{"id": key, "question": "Q1", "label": label, "skill": label, "max": "1"}
              for key, label, _, _, _ in rows]
    if subject.startswith("Dériver"):
        rubric[1].update(dependencies=["M"], rules="Créditer le signe cohérent de la dérivée effectivement calculée.")
    store, copy_id, page_id = copy_from_image(
        tmp_path, printed("\n".join(text for _, _, text, _, _ in rows), font_size=27),
        profile=profile, subject=subject, reference=reference, rubric=rubric)
    path = f"/api/v1/copies/{copy_id}"
    kind = "formula" if profile != PROFILES[4] else "text"
    regions = [{"id": f"R{key}", "page_id": page_id, "box": [.04, .15 + index*.09, .88, .08],
                "text": text, "kind": kind, "question": "Q1", "criterion_ids": [key], "validated": True}
               for index, (key, _, text, _, _) in enumerate(rows)]
    with browser(store) as client:
        copy = patch_copy(client, path, {"version": 1, "regions": regions})
        assert copy["score"]["grade"] is None and copy["score"]["missing"] == [row[0] for row in rows]
        for key, _, _, points, motive in rows:
            if key == "R" and len(rows) == 2:
                assert copy["score"]["grade"] is None
                assert copy["score"]["pending"] == "1"
            copy = post_json(client, path + "/decisions", {
                "version": copy["version"], "criterion_id": key, "region_id": f"R{key}",
                "points": points, "motive": motive})["copy"]
        frozen = post_json(client, path + "/finalize", {"version": copy["version"]})
        assert frozen["assessment"]["profile"] == profile
        assert frozen["assessment"]["curriculum"]["profile"] == profile
        assert frozen["score"]["grade"] == grade
        for key, _, _, points, motive in rows:
            decision = frozen["copy"]["decisions"][key]
            assert decision["points"] == points and decision["region_id"] == f"R{key}"
            assert decision["motive"] == motive
        report = client.get(f"/api/v1/assessments/{frozen['assessment']['id']}/report").json()
        assert report["count"] == 1 and report["mean"] == grade
        assert report["rows"][0]["snapshot_id"] == frozen["id"]


@pytest.mark.parametrize(
    "code,expected",
    [
        ("def mesure(elements):\n    return max(len(elements) - 1, 0)", [True, False, False]),
        ("def mesure(elements):\n    total = len(elements)\n    totale = 0\n    return totale", [True, False, False]),
        ("def mesure(elements):\n    return len(elements) if elements else None", [False, True, True]),
    ],
    ids=["borne", "identifiants-proches", "entree-vide"],
)
def test_nsi_diagnostics_do_not_convert_pass_rate_to_points(tmp_path, code, expected):
    import hashlib

    store, copy_id, page_id = copy_from_image(
        tmp_path, printed(code, font_size=36), profile=PROFILES[3],
        subject="Écrire mesure pour donner le nombre d’éléments d’une liste, même vide.",
        reference="Retourner len(elements).",
        rubric=[{"id": "C1", "question": "Q1", "label": "Respect du contrat", "max": "1"}])
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        region = {"id": "CODE", "page_id": page_id, "box": [.04, .15, .88, .50],
                  "text": code, "kind": "code", "question": "Q1", "validated": True}
        copy = patch_copy(client, path, {"version": 1, "regions": [region]})
        cases = [{"function": "mesure", "args": [values], "expected": len(values)}
                 for values in ([], [7], [7, 8, 9])]
        job = post_json(client, path + "/checks/python", {
            "version": copy["version"], "region_id": "CODE", "cases": cases}, status=202)
        result = process_queued(store, client, job["id"])["result"]
        assert result["status"] == "completed"
        assert result["code_sha256"] == hashlib.sha256(code.encode()).hexdigest()
        assert [case["passed"] for case in result["cases"]] == expected
        still_ungraded = client.get(path).json()["copy"]
        assert still_ungraded["decisions"] == {} and still_ungraded["score"]["grade"] is None


def test_rec33_uses_current_evidence_and_excludes_neutralized_skill_and_absence(tmp_path):
    first_rubric = [{"id": "C1", "question": "Q1", "max": "1", "label": "Mettre en équation", "skill": "Modéliser"}]
    raw = printed("x + 1 = 2")
    store, first_id, first_page = copy_from_image(tmp_path, raw, rubric=first_rubric)
    first_path = f"/api/v1/copies/{first_id}"
    with browser(store) as client:
        initial = client.get(first_path).json()
        assessment = initial["assessment"]
        student_id = initial["student"]["id"]
        first = patch_copy(client, first_path, {"version": 1, "regions": [{
            "id": "R1", "page_id": first_page, "box": [.04, .10, .80, .24], "kind": "formula",
            "text": "x + 1 = 2", "validated": True, "question": "Q1",
        }]})
        first = post_json(client, first_path + "/decisions", {
            "version": first["version"], "criterion_id": "C1", "region_id": "R1",
            "points": "1", "motive": "Équation correcte."})["copy"]
        first_snapshot = post_json(client, first_path + "/finalize", {"version": first["version"]})

        second_rubric = [*first_rubric, {"id": "C2", "question": "Q2", "max": "1",
                                       "label": "Calculer", "skill": "Calculer"}]
        records = prepare_upload("exemple-fictif.png", printed("x + 1 = 3"), store.blobs)
        with store.transaction(write=True) as conn:
            second = create_assessment(conn, AssessmentInput(
                group_id=assessment["group_id"], title="Deuxième contrôle", date="2026-11-23", profile=PROFILES[0]))
            update_rubric(conn, second["id"], RubricInput(version=1, rubric=second_rubric))
            page = apply_import(conn, second["id"], records, "scan")["page_ids"][0]
            copy2 = create_copy(conn, second["id"], CopyInput(
                student_id=student_id, page_ids=[page], complete=True))
            third = create_assessment(conn, AssessmentInput(
                group_id=assessment["group_id"], title="Troisième contrôle", date="2026-11-24", profile=PROFILES[0]))
            update_rubric(conn, third["id"], RubricInput(version=1, rubric=[
                {"id": "G", "question": "Q1", "max": "1", "label": "Angle", "skill": "Géométrie"},
            ]))
        result = client.put(f"/api/v1/assessments/{third['id']}/roster/{student_id}", json={"attendance": "absent", "version": 1})
        assert result.status_code == 200, result.text

        second_path = f"/api/v1/copies/{copy2['id']}"
        copy2 = patch_copy(client, second_path, {"version": 1, "regions": [{
            "id": "R2", "page_id": page, "box": [.04, .10, .80, .24], "kind": "formula",
            "text": "x + 1 = 3", "validated": True, "question": "Q1",
        }]})
        with store.transaction() as conn:
            context = plan(store, conn, copy2["id"], source={"kind": "grade", "question": "Q1"})["payload"]
        assert not {"student", "student_id", "history", "past_grades"} & context.keys()
        assert [region["text"] for region in context["regions"]] == ["x + 1 = 3"]
        assert "Équation correcte." not in json.dumps(context, ensure_ascii=False)
        copy2 = post_json(client, second_path + "/decisions", {
            "version": copy2["version"], "criterion_id": "C1", "region_id": "R2", "points": "0.5",
            "motive": "Expression correcte, valeur du second membre erronée."})["copy"]
        copy2 = post_json(client, second_path + "/decisions", {
            "version": copy2["version"], "criterion_id": "C2",
            "neutralized": True, "motive": "Critère neutralisé pour cette évaluation fictive."})["copy"]
        second_snapshot = post_json(client, second_path + "/finalize", {"version": copy2["version"]})

        student_url = f"/api/v1/students/{student_id}/history"
        history = client.get(student_url).json()
        assert [(row["attendance"], row["grade"]) for row in history["evaluations"]] == [
            ("present", "20.00"), ("present", "10.00"), ("absent", None),
        ]
        skills = {item["skill"]: item for item in history["skills"]}
        assert skills["Modéliser"] == {"skill": "Modéliser", "count": 2, "successes": 1, "state": "en cours",
                                      "not_evaluated": 0, "not_observable": 0}
        assert skills["Calculer"] == {"skill": "Calculer", "count": 0, "successes": 0, "state": "non évalué",
                                     "not_evaluated": 1, "not_observable": 0}
        assert skills["Géométrie"] == {"skill": "Géométrie", "count": 0, "successes": 0, "state": "non observable",
                                      "not_evaluated": 0, "not_observable": 1}
        assert [item["snapshot_id"] for item in history["observations"]] == [first_snapshot["id"], second_snapshot["id"]]

        with store.transaction(write=True) as conn:
            update_rubric(conn, assessment["id"], RubricInput(
                version=assessment["version"], rubric=[{**first_rubric[0], "max": "2"}]))
        updated = client.get(student_url).json()
        assert [row["grade"] for row in updated["evaluations"]] == [None, "10.00", None]
        updated_skill = next(item for item in updated["skills"] if item["skill"] == "Modéliser")
        assert updated_skill == {"skill": "Modéliser", "count": 1, "successes": 0, "state": "en cours",
                                 "not_evaluated": 1, "not_observable": 0}
        report = client.get(f"/api/v1/assessments/{assessment['id']}/report").json()
        assert report["count"] == 0 and report["mean"] is None
        absence = client.get(f"/api/v1/assessments/{third['id']}/report").json()
        assert absence["count"] == 0 and absence["exclusions"] == {"absent": 1}


def test_rec71_distinguishes_criterion_status_from_points_and_retained_decision():
    from atelier.grading import score

    expected = {
        "R": "en_attente_lecture", "A": "en_attente_arbitrage", "N": "non_evalue",
        "P": "en_attente_arbitrage", "E": "evalue", "X": "neutralise", "S": "non_evalue",
    }
    assessment = {"rubric": [{"id": key, "max": "1", "question": key} for key in expected], "rounding": "0.25"}
    copy = {"attendance": "present", "complete": True, "student_id": 1,
            "regions": [{"id": "R1", "question": "R", "text": "2 ou 3", "validated": False,
                         "issue": "Chiffre incertain", "impact": 2}],
            "decisions": {"A": {"status": "a_revoir", "points": "1"},
                          "E": {"status": "evalue", "points": "0"},
                          "X": {"status": "neutralise", "points": None}},
            "proposals": {"P": {"points": None, "observation": "Règle de barème à arbitrer."},
                          "S": {"points": "1", "stale": True}}}
    result = score(assessment, copy)
    assert result["criterion_states"] == expected
    assert result["total"] == "0" and result["maximum"] == "6"
    assert result["grade"] is None and result["missing"] == ["R", "A", "N", "P", "S"]
    assert copy["decisions"]["A"] == {"status": "a_revoir", "points": "1"}
    assert copy["decisions"]["E"]["points"] == "0"
