"""Mesure des routes de prévol sur trois scans d'exercice synthétiques, sans envoi."""

import argparse
import json
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import httpx
from pytest import MonkeyPatch
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

root = Path.cwd()
sys.path.insert(0, str(root / "tests"))
from atelier import assistance, operations, providers
from atelier.copies import CopyInput, CopyPatch, create_copy, patch_copy
from atelier.jobs import budget, set_budget
from atelier.school import CsvInput, import_csv
from atelier.assessment_routes import AssessmentInput, create_assessment, update_rubric
from atelier.grading import RubricInput
from atelier.store import Store
from atelier.worker import apply_import
from atelier.documents import prepare_upload
from test_receipts import browser
from test_daily_api_preflight import ready, selection
from test_providers import providers as test_providers


def scan_pdf():
    data = BytesIO()
    pdf = Canvas(data, pagesize=A4, invariant=1)
    for number in range(1, 4):
        pdf.drawString(56, 788, f"Devoir de mathematiques. Copie fictive {number}.")
        for line in range(20):
            pdf.drawString(
                65,
                730 - 26 * line,
                f"Question {line+1}. {number} x {line+1} = {number*(line+1)}",
            )
        pdf.showPage()
    pdf.save()
    return data.getvalue()


def fixtures(tmp):
    store = Store(tmp)
    store.init()
    records = prepare_upload("exercices.pdf", scan_pdf(), store.blobs)
    with store.transaction(write=True) as conn:
        import_csv(
            conn,
            CsvInput(
                year="2026-2027",
                csv="student_id;nom;prenom;classe\n001;FICTIF;A;1A\n002;FICTIF;B;1A\n003;FICTIF;C;1A",
            ),
        )
        group = conn.execute("SELECT id FROM school_group").fetchone()[0]
        assessment = create_assessment(
            conn,
            AssessmentInput(
                group_id=group,
                title="Fictif",
                date="2026-11-21",
                profile="Première EDS mathématiques",
            ),
        )["id"]
        update_rubric(
            conn,
            assessment,
            RubricInput(
                version=1,
                subject="Calculer.",
                reference="Voir les produits.",
                rubric=[
                    {
                        "id": "C1",
                        "question": "Q1",
                        "label": "Produit correct",
                        "max": "2",
                    }
                ],
            ),
        )
        apply_import(conn, assessment, records, "scan")
        ids = []
        pages = list(
            conn.execute(
                "SELECT id,width,height,digest FROM source_page ORDER BY number"
            )
        )
        assert len(pages) == len({p["digest"] for p in pages}) == 3
        assert all((p["width"], p["height"]) == (2481, 3508) for p in pages)
        for student, page in zip(
            conn.execute("SELECT id FROM student ORDER BY id"), pages
        ):
            ids.append(
                create_copy(
                    conn,
                    assessment,
                    CopyInput(
                        student_id=student["id"], complete=True, page_ids=[page["id"]]
                    ),
                )["id"]
            )
        copies = [
            patch_copy(
                conn,
                copy_id,
                CopyPatch(
                    version=1,
                    masks=[
                        {
                            "page_id": page["id"],
                            "approved": True,
                            "boxes": [[0.02, 0.02, 0.42, 0.065]],
                        }
                    ],
                ),
            )["copy"]
            for copy_id, page in zip(ids, pages)
        ]
        set_budget(conn, "2")
        operations.api_preflight_token(store, [], budget(conn), "benchmark")
    providers.configure_provider(
        store.config, {"api_key": "fictive", "project": "proj_banc"}
    )
    return store, assessment, copies, [p["digest"] for p in pages]


def run(tag, repetition, warm, order, profile=False):
    counts, masking_ns = 0, 0
    posts = []
    stages = {}

    def observe(function, name):
        def timed(*args, **kwargs):
            start = perf_counter_ns()
            try:
                return function(*args, **kwargs)
            finally:
                stages[name] = stages.get(name, 0) + perf_counter_ns() - start

        return timed

    def forbidden(request):
        posts.append(request)
        raise AssertionError("Le prévol a tenté d’appeler le transport fournisseur")

    def mask(*args, **kw):
        nonlocal counts, masking_ns
        counts += 1
        start = perf_counter_ns()
        try:
            return original_mask(*args, **kw)
        finally:
            masking_ns += perf_counter_ns() - start

    with TemporaryDirectory() as tmp, MonkeyPatch.context() as mp:
        mp.setattr(
            providers,
            "_http_client",
            lambda: httpx.Client(transport=httpx.MockTransport(forbidden)),
        )
        original_mask = assistance.masked_page
        mp.setattr(assistance, "masked_page", mask)
        historical, historical_copy, _ = ready.__wrapped__(
            Path(tmp) / "historique", mp, test_providers.__wrapped__(mp)
        )
        with historical.transaction() as conn:
            historical_page = conn.execute(
                "SELECT width,height,digest FROM source_page WHERE number=1"
            ).fetchone()
            assert tuple(historical_page[:2]) == (2481, 3508)
        lot, assessment, copies, lot_digests = fixtures(Path(tmp) / "lot")
        mp.setattr(
            operations,
            "provider_status",
            lambda _: {
                "openai": {
                    "qualified": {
                        "gpt-6-astra": {"read": True},
                        "modele-fictif": {"read": True},
                    }
                }
            },
        )
        if profile:
            stage_names = [
                (operations, "api_plan"),
                (operations, "api_quote"),
                (operations, "preflight_request_fingerprint"),
                (operations, "preview_account"),
                (operations, "api_preflight_token"),
                (operations, "assistance_reservations"),
                (operations, "issued_api_preflight"),
                (assistance, "inference_envelope"),
                (assistance, "prepared_images"),
                (assistance, "attach_images"),
                (assistance, "request_fingerprint"),
                (assistance, "image_preparation_key"),
            ]
            for module, name in stage_names:
                if hasattr(module, name):
                    mp.setattr(module, name, observe(getattr(module, name), name))
        base_lot = {
            "kind": "read",
            "provider": "openai",
            "model": "gpt-6-astra",
            "estimate": "0.5",
        }
        cases = [
            (
                "historique",
                historical,
                historical_copy["assessment_id"],
                [historical_copy],
                selection(),
                [historical_page["digest"]],
            ),
            ("masque", lot, assessment, copies[:1], base_lot, lot_digests[:1]),
            ("lot", lot, assessment, copies, base_lot, lot_digests),
        ]
        for case, store, assessment, selected, base, digests in (
            cases if order % 2 == 0 else reversed(cases)
        ):
            size = len(selected)
            entries = [{"copy_id": c["id"], "version": c["version"]} for c in selected]
            path = (
                f"/copies/{selected[0]['id']}/jobs/preview"
                if size == 1
                else f"/assessments/{assessment}/jobs/preview"
            )
            data = {
                **base,
                **(
                    {"version": entries[0]["version"]}
                    if size == 1
                    else {"entries": entries}
                ),
            }
            # Each client creates an application with a fresh Store and empty fingerprint cache.
            with browser(store) as client:
                client.get("/")
                for n in range(1 + warm):
                    stages.clear()
                    before_n, before_mask = counts, masking_ns
                    start = perf_counter_ns()
                    req = client.post("/api/v1" + path, json=data)
                    elapsed = perf_counter_ns() - start
                    req.raise_for_status()
                    quote = req.json()
                    assert quote["maximum_sends"] == size and not quote["send_blocker"]
                    print(
                        json.dumps(
                            {
                                "tree": tag,
                                "repetition": repetition,
                                "case": case,
                                "size": size,
                                "phase": "cold" if n == 0 else "warm",
                                "iteration": n,
                                "elapsed_ms": elapsed / 1e6,
                                "render_ms": (masking_ns - before_mask) / 1e6,
                                "stages_ms": {
                                    k: round(v / 1e6, 3) for k, v in stages.items()
                                },
                                "renders": counts - before_n,
                                "dimensions": [2481, 3508],
                                "sha256": digests[:size],
                            }
                        ),
                        flush=True,
                    )
            assert not posts
            with store.transaction() as conn:
                assert budget(conn)["reserved"] == "0"
                assert conn.execute("SELECT count(*) FROM job").fetchone()[0] == 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("tree")
    p.add_argument("repetition", type=int)
    p.add_argument("--warm", type=int, default=3)
    p.add_argument("--profile", action="store_true")
    args = p.parse_args()
    run(args.tree, args.repetition, args.warm, args.repetition, args.profile)
