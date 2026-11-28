"""Prépare des copies de recette et recueille leurs preuves via l'API locale."""

import argparse
import csv
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from PIL import Image, ImageDraw, ImageFont


from .qualification_fixtures import CASES


READ_FIELDS = {"page_ids", "profile", "question_ids", "language"}


class QualificationError(RuntimeError):
    pass


def call(client, method, route, **kwargs):
    response = client.request(method, "/api/v1" + route, **kwargs)
    if not response.is_success:
        raise QualificationError(f"Échec local {method} {route} (HTTP {response.status_code}).")
    return response


def get(client, route):
    return call(client, "GET", route).json()


def put_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def wait_import(client, identifier):
    until = time.monotonic() + 90
    while time.monotonic() < until:
        job = get(client, f"/jobs/{identifier}")
        if job["state"] == "succeeded":
            return
        if job["state"] not in {"queued", "running"}:
            raise QualificationError(f"Import {identifier} arrêté dans l’état {job['state']}.")
        time.sleep(0.5)
    raise QualificationError(f"L’import {identifier} n’est pas encore terminé.")


def _printed(path, literal):
    image = Image.new("RGB", (1300, 520), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("DejaVuSansMono.ttf", size=61)
    draw.multiline_text((65, 100), literal, fill="#18181b", font=font, spacing=16)
    image.save(path, "PNG")


def _source(directory, name, handwritten):
    if handwritten:
        return handwritten[name]
    generated = directory / f"imprime-{name}.png"
    _printed(generated, CASES[name]["literal"])
    return generated


def prepare(client, directory, handwritten=None):
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    health = get(client, "/health")
    put_json(directory / "oracle.json", CASES)
    workspace = call(client, "POST", "/workspaces", json={"name": f"Recette IA fictive {uuid4().hex[:10]}"}).json()
    today = date.today()
    year = today.year - int(today.month < 9)
    call(client, "POST", "/students/import", json={
        "workspace": workspace["id"], "year": f"{year}-{year + 1}", "separator": ";",
        "csv": "student_id;nom;prenom;classe\nQA-IA;Recette fictive;Atelier;Recette IA\n",
    })
    state = get(client, f"/state?workspace={workspace['id']}")
    run = {"version": 1, "date": datetime.now(timezone.utc).isoformat(),
           "health": {key: health[key] for key in ("version", "migration")},
           "procedure_sha256": _digest(Path(__file__).read_bytes()),
           "support": "manuscrit de test déclaré par l’opérateur" if handwritten else "texte imprimé synthétique",
           "workspace_id": workspace["id"], "oracle_sha256": _digest((directory / "oracle.json").read_bytes()), "copies": []}
    for name, case in CASES.items():
        asset = _source(directory, name, handwritten)
        source = asset.read_bytes()
        assessment = call(client, "POST", "/assessments", json={
            "title": f"Recette IA fictive – {name}", "date": today.isoformat(),
            "profile": case["profile"], "group_id": state["groups"][0]["id"],
        }).json()
        assessment_id = assessment["id"]
        root = f"/assessments/{assessment_id}"
        call(client, "PUT", root + "/rubric", json={
            "version": assessment["version"], **{key: case[key] for key in ("subject", "reference", "rubric")},
        })
        job = call(client, "POST", root + "/upload", files={
            "file": (f"{name}{asset.suffix.lower()}", source),
        }).json()
        wait_import(client, job["id"])
        detail = get(client, root)
        if len(detail["pages"]) != 1:
            raise QualificationError(f"Le cas {name} exige exactement une page.")
        page = detail["pages"][0]
        copy = call(client, "POST", root + "/copies", json={
            "student_id": state["students"][0]["id"], "page_ids": [page["id"]], "complete": True,
        }).json()
        run["copies"].append({"kind": name, "assessment_id": assessment_id,
                              "assessment_version": detail["assessment"]["version"],
                              "copy_id": copy["id"], "initial_copy_version": copy["version"], "page_id": page["id"],
                              "source_sha256": _digest(source), "page_digest": page["digest"], "import_job": job["id"]})
        put_json(directory / "parcours.json", run)
    return run


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def check_read_preview(client, case, provider, model, estimate, *, plan_trial=False):
    root = f"/copies/{case['copy_id']}"
    version = get(client, root)["copy"]["version"]
    request = {"version": version, "kind": "read", "provider": provider, "model": model, "estimate": estimate}
    if plan_trial:
        request["plan_trial"] = True
    result = call(client, "POST", root + "/jobs/preview", json=request).json()
    payload = result["payload"]
    if (set(payload) != READ_FIELDS or payload["page_ids"] != [str(case["page_id"])]
            or payload["question_ids"] != ["Q1"] or result["pages"] != 1):
        raise QualificationError("Le contexte OCR ne correspond pas à l’entrée indépendante attendue.")
    image = call(client, "GET", root + f"/masked/{case['page_id']}").content
    return {"read_payload": payload, "image_sha256": _digest(image), "estimate": estimate, "plan_trial": plan_trial,
            "provider": provider, "model": model, "page_count": 1, "copy_version": version}


def _completed_job(client, identifier, case, stage):
    job = get(client, f"/jobs/{identifier}")
    output = job["result"] or {}
    if (job["kind"] != stage or job["target"] != case["copy_id"]
            or job["state"] != "awaiting_review" or not (output.get("application") or {}).get("applied")
            or output.get("terminal_status") != "completed" or output.get("schema_validated") is not True):
        raise QualificationError(f"La tâche {identifier} ne prouve pas un retour {stage} appliqué.")
    receipt = get(client, f"/jobs/{identifier}/receipts")
    if not receipt["receipts"]:
        raise QualificationError(f"Reçu de fournisseur absent pour la tâche {identifier}.")
    return job, output, receipt


def _consistent_exports(client, assessment_id, copy_id, snapshot):
    path = f"/assessments/{assessment_id}"
    csv_data = call(client, "GET", path + "/export?format=csv").content
    report = get(client, path + "/report")
    pdf = call(client, "GET", f"/copies/{copy_id}/export?mode=annotated").content
    records = list(csv.DictReader(io.StringIO(csv_data.decode("utf-8-sig")), delimiter=";"))
    grade = snapshot["score"]["grade"]
    line = next((item for item in records if item["instantane"] == str(snapshot["id"])), None)
    report_line = next((item for item in report["rows"] if item["snapshot_id"] == snapshot["id"]), None)
    label = grade.replace(".", ",")
    text = subprocess.run(["pdftotext", "-", "-"], input=pdf, capture_output=True, check=True).stdout.decode("utf-8")
    if not (line and line["note_sur_20"] == label and line["statut"] == "Validée"
            and report_line and report_line["score"]["grade"] == grade and f"{label} / 20" in text):
        raise QualificationError("Écart entre le CSV, le PDF, le bilan et l’instantané.")
    return csv_data, pdf, report


def collect(client, directory, case_name, read_id, grade_id):
    run = json.loads((directory / "parcours.json").read_text())
    oracle = (directory / "oracle.json").read_bytes()
    if _digest(oracle) != run["oracle_sha256"]:
        raise QualificationError("L’oracle a changé depuis la préparation.")
    expected = json.loads(oracle)[case_name]["expected_points"]
    case = next(item for item in run["copies"] if item["kind"] == case_name)
    state = get(client, f"/state?workspace={run['workspace_id']}")
    if (not any(workspace["id"] == run["workspace_id"] and workspace["name"].startswith("Recette IA fictive ")
                for workspace in state["workspaces"])
            or not any(assessment["id"] == case["assessment_id"] for assessment in state["assessments"])):
        raise QualificationError("La copie doit appartenir à l’espace de recette fictif.")
    read_job, read, read_receipt = _completed_job(client, read_id, case, "read")
    grade_job, grade, grade_receipt = _completed_job(client, grade_id, case, "grade")
    if ((read_job["provider"], read_job["model"]) != (grade_job["provider"], grade_job["model"])
            or read_job["updated_at"] > grade_job["created_at"]):
        raise QualificationError("La lecture et la correction n’ont pas la liaison attendue.")
    assessment_id, copy_id = case["assessment_id"], case["copy_id"]
    detail = get(client, f"/copies/{copy_id}")
    copy = detail["copy"]
    if (copy["assessment_id"] != assessment_id or
            not any(page["id"] == case["page_id"] and page["original_digest"] == case["source_sha256"]
                    for page in detail["pages"])):
        raise QualificationError("La copie ne correspond plus à la source préparée.")
    snapshots = get(client, f"/assessments/{assessment_id}/export?format=json")["snapshots"]
    snapshot = next((item for item in snapshots if item["id"] == copy["final_id"]), None)
    if not (snapshot and len(snapshot["copy"]["regions"]) and snapshot["copy"]["feedback"]
            and any(item.get("visible", True) for item in snapshot["copy"]["annotations"])
            and all(item["validated"] for item in snapshot["copy"]["regions"])):
        raise QualificationError("Relisez la transcription, ajoutez un commentaire et validez la copie avant la collecte.")
    plan = json.loads((directory / f"avant-envoi-{case_name}.json").read_text())
    if (plan["image_sha256"] not in read.get("image_hashes", [])
            or plan["provider"] != read_job["provider"] or plan["model"] != read_job["model"]):
        raise QualificationError("Les octets préparés ne correspondent pas à ceux consignés par la lecture.")
    csv_data, pdf, report = _consistent_exports(client, assessment_id, copy_id, snapshot)
    evidence = {"support": run["support"], "source_sha256": case["source_sha256"], "image_sha256": plan["image_sha256"],
                "snapshot_id": snapshot["id"], "retained_grade": snapshot["score"]["grade"],
                "receipts": {"read": read_receipt, "grade": grade_receipt},
                "expected_points": expected, "decisions_match": all(
                    Decimal(snapshot["copy"]["decisions"][key]["points"]) == Decimal(value)
                    for key, value in expected.items()),
                "proposals_match": {item["criterion_id"]: Decimal(item["points"]) == Decimal(expected[item["criterion_id"]])
                                    if item["points"] is not None else False for item in grade["result"]["proposals"]},
                "transcription": {"received": read["result"]["regions"], "retained": snapshot["copy"]["regions"]},
                "export_csv_sha256": _digest(csv_data), "export_pdf_sha256": _digest(pdf)}
    out = directory / f"preuve-{case_name}"
    out.mkdir(exist_ok=False)
    (out / "copie.pdf").write_bytes(pdf)
    (out / "releve.csv").write_bytes(csv_data)
    put_json(out / "bilan.json", report)
    put_json(out / "reception.json", evidence)
    return evidence


def main(argv=None):
    parser = argparse.ArgumentParser(description="Recette IA fictive via l’Atelier local.")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("prepare")
    start.add_argument("directory", type=Path)
    start.add_argument("--math-image", type=Path)
    start.add_argument("--python-image", type=Path)
    preview = commands.add_parser("preview")
    preview.add_argument("directory", type=Path)
    preview.add_argument("case", choices=CASES)
    preview.add_argument("--provider", choices=("openai", "chatgpt"), required=True)
    preview.add_argument("--model", required=True)
    preview.add_argument("--estimate", required=True)
    preview.add_argument("--plan-trial", action="store_true", help="Vérifier le périmètre du lot imprimé ChatGPT actif.")
    finish = commands.add_parser("collect")
    finish.add_argument("directory", type=Path)
    finish.add_argument("case", choices=CASES)
    finish.add_argument("--read-job", type=int, required=True)
    finish.add_argument("--grade-job", type=int, required=True)
    args = parser.parse_args(argv)
    address = urlsplit(args.url)
    if (address.scheme != "http" or address.hostname != "127.0.0.1" or address.username or address.password
            or address.path not in {"", "/"} or address.query or address.fragment):
        parser.error("Utilisez uniquement l’adresse HTTP de boucle locale 127.0.0.1 de l’Atelier.")
    os.umask(0o077)
    try:
        with httpx.Client(base_url=args.url, headers={"X-Atelier": "1"}, timeout=25, trust_env=False) as client:
            if args.command == "prepare":
                if bool(args.math_image) != bool(args.python_image):
                    parser.error("Fournissez les deux images manuscrites de test ensemble.")
                images = {"math": args.math_image, "python": args.python_image} if args.math_image else None
                result = prepare(client, args.directory, images)
                print(f"Espace fictif {result['workspace_id']}, voir {args.directory / 'parcours.json'}.")
            elif args.command == "preview":
                manifestation = json.loads((args.directory / "parcours.json").read_text())
                case = next(item for item in manifestation["copies"] if item["kind"] == args.case)
                result = check_read_preview(client, case, args.provider, args.model, args.estimate,
                                            plan_trial=args.plan_trial)
                path = args.directory / f"avant-envoi-{args.case}.json"
                put_json(path, result)
                print(f"Contexte local vérifié. Voir {path}.")
            else:
                collect(client, args.directory, args.case, args.read_job, args.grade_job)
                print(f"Preuves dans {args.directory / ('preuve-' + args.case)}.")
    except (QualificationError, OSError, httpx.HTTPError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
