from copy import deepcopy

import pytest
from fastapi import HTTPException

from atelier.assistance import apply_analysis
from atelier.copies import current
from atelier.feedback import review_warnings
from atelier.grading import check_proposal
from atelier.store import dump
from test_verification_risks import prepared_copy


def test_proposal_detects_explicit_score_and_evidence_conflicts(tmp_path):
    store, copy_id, _ = prepared_copy(tmp_path)
    with store.transaction() as conn:
        body = current(conn, copy_id)
    good = {"criterion_id": "C1", "points": "1", "quote": "x = ±2", "region_id": "R1",
            "observation": "La relation est identifiable dans le calcul."}
    assert check_proposal(body["assessment"], body["copy"], good)["points"] == "1"
    for observation in ("Points attribués : 2.", "Aucune réponse visible.", "  ", "L’élève est peu intelligent."):
        with pytest.raises(HTTPException):
            check_proposal(body["assessment"], body["copy"], {**good, "observation": observation})
    assert not review_warnings("La comparaison des scores ne permet pas de déduire la motivation.")
    with pytest.raises(HTTPException):
        check_proposal(body["assessment"], body["copy"], {
            **good, "observation": "Il n’y a aucune réponse visible pour ce critère.",
        })
    assert check_proposal(body["assessment"], body["copy"], {
        **good, "observation": "Aucune réponse visible à la seconde étape. La première relation donne un point.",
    })["points"] == "1"


def test_doubt_combines_region_source_signals_without_changing_literals(tmp_path):
    store, copy_id, copy = prepared_copy(tmp_path)
    page_id = copy["regions"][0]["page_id"]
    with store.transaction(write=True) as conn:
        conn.execute("UPDATE source_page SET width=490 WHERE id=?", (page_id,))
        prepared = {"payload": {"page_ids": [str(page_id)], "question_ids": ["Q1"]},
                    "copy_version": copy["version"], "reference_version": current(conn, copy_id)["assessment"]["version"]}
        job = {"id": 100, "kind": "read", "target": copy_id, "payload": dump({"plan": prepared})}
        original = deepcopy(current(conn, copy_id)["copy"])
        changed = {"regions": [{"page_id": str(page_id), "question": "Q1", "box": [.1, .1, .4, .1],
                    "kind": "formula", "text": "x = 2", "presentation": "",
                    "issue": "Signe masqué", "impact": 1, "alternatives": ["x = ±2"],
                    "crossed_out": False, "margin": False, "continued": False}]}
        apply_analysis(conn, job, changed)
        latest = current(conn, copy_id)["copy"]
    first, other = latest["regions"]
    assert "read_divergence" in first["doubt_signals"]
    assert "critical_symbol" in first["doubt_signals"]
    assert "low_resolution" in first["doubt_signals"]
    assert first["text"] == original["regions"][0]["text"]
    assert first["contradiction"]
    assert other == original["regions"][1]
    assert latest["decisions"]["C1"]["status"] == "a_revoir"
    assert "C2" not in latest["score"]["blocked"]


def test_false_arithmetic_reported_without_correcting_manuscript_or_other_criterion(tmp_path):
    store, copy_id, copy = prepared_copy(tmp_path)
    page_id = copy["regions"][0]["page_id"]
    with store.transaction(write=True) as conn:
        original = current(conn, copy_id)["copy"]
        from atelier.copies import CopyPatch, patch_copy
        chosen = [{**region, "text": "2 + 2 = 5", "kind": "formula"} if region["id"] == "R1" else region
                  for region in original["regions"]]
        copy = patch_copy(conn, copy_id, CopyPatch(version=copy["version"], regions=chosen))["copy"]
        prepared = {"payload": {"page_ids": [str(page_id)], "question_ids": ["Q1"]},
                    "copy_version": copy["version"], "reference_version": current(conn, copy_id)["assessment"]["version"]}
        job = {"id": 100, "kind": "read", "target": copy_id, "payload": dump({"plan": prepared})}
        result = {"regions": [{"page_id": str(page_id), "question": "Q1", "box": [.1, .1, .4, .1],
                               "kind": "formula", "text": "2 + 2 = 5", "presentation": "",
                               "issue": None, "impact": 0, "alternatives": []}]}
        assert apply_analysis(conn, job, result)["applied"]
        latest = current(conn, copy_id)["copy"]
    first, other = latest["regions"]
    assert {"numeric_inconsistency"}.issubset(first["doubt_signals"])
    assert first["text"] == "2 + 2 = 5" and first["validated"] and not first["contradiction"]
    assert other == copy["regions"][1]
    assert latest["decisions"] == copy["decisions"]
    assert latest["score"]["blocked"] == []


def test_fully_omitted_page_warns_without_erasing_a_previous_review(tmp_path):
    store, copy_id, copy = prepared_copy(tmp_path)
    page_id = copy["regions"][0]["page_id"]
    with store.transaction(write=True) as conn:
        prepared = {"payload": {"page_ids": [str(page_id)], "question_ids": ["Q1"]},
                    "copy_version": copy["version"], "reference_version": current(conn, copy_id)["assessment"]["version"]}
        job = {"id": 100, "kind": "read", "target": copy_id, "payload": dump({"plan": prepared})}
        assert apply_analysis(conn, job, {"regions": []})["applied"]
        latest = current(conn, copy_id)["copy"]
    assert [region["text"] for region in latest["regions"]] == [region["text"] for region in copy["regions"]]
    assert all(region["validated"] and not region["contradiction"] and "omitted_region" in region["doubt_signals"]
               for region in latest["regions"])
    assert latest["decisions"] == copy["decisions"]


@pytest.mark.parametrize("new_evidence", ["omission", "reading_contradiction", "grading_contradiction"])
def test_later_alert_reopens_sampled_region_without_converting_it_to_human_review(tmp_path, new_evidence):
    from atelier.copies import persist
    from atelier.reading_policy import evidence_hash

    store, copy_id, copy = prepared_copy(tmp_path)
    page_id = copy["regions"][0]["page_id"]
    with store.transaction(write=True) as conn:
        region = copy["regions"][0]
        copy["reading_acceptances"] = {region["id"]: {"basis": evidence_hash(region), "policy_id": 42,
                                                        "confirmed_by": "recette", "confirmed_at": "2026-11-23"}}
        persist(conn, copy, "acceptation fictive après échantillonnage")
        reviewed_version = copy["version"]
        prepared = {"payload": {"page_ids": [str(page_id)], "question_ids": ["Q1"]},
                    "copy_version": reviewed_version, "reference_version": current(conn, copy_id)["assessment"]["version"]}
        kind = "grade" if new_evidence == "grading_contradiction" else "read"
        if kind == "grade":
            prepared["criterion_ids"] = ["C1"]
            prepared["payload"]["regions"] = [{"id": region["id"], "text": region["text"]}]
            entries = {"proposals": [{"criterion_id": "C1", "points": None, "region_id": "R1",
                "observation": "Une autre lecture du signe est possible.", "quote": None, "contradiction": True}]}
        else:
            regions = [] if new_evidence == "omission" else [{"page_id": str(page_id), "question": "Q1",
                "box": region["box"], "kind": "formula", "text": "x = 2", "presentation": "",
                "issue": "Signe ambigu", "impact": 3, "alternatives": []}]
            entries = {"regions": regions}
        job = {"id": 100, "kind": kind, "target": copy_id, "payload": dump({"plan": prepared})}
        assert apply_analysis(conn, job, entries)["applied"]
        latest = current(conn, copy_id)["copy"]
        from atelier.store import load, one
        previous = load(one(conn, "SELECT data FROM copy_revision WHERE copy_id=? AND version=?",
                            (copy_id, reviewed_version))["data"])
    first, other = latest["regions"]
    assert first["text"] == region["text"] and not first["validated"] and first["issue"]
    assert first["contradiction"] == (new_evidence != "omission")
    if new_evidence == "reading_contradiction":
        assert first["alternatives"] == ["x = 2"]
    assert other["validated"] and not other["contradiction"]
    assert latest.get("reading_acceptances", {}) == {}
    assert latest["score"]["blocked"] == ["C1"]
    assert previous["reading_acceptances"]["R1"]["policy_id"] == 42


def test_changes_to_doubt_detection_change_the_local_reading_fingerprint(tmp_path, monkeypatch):
    import re
    from atelier import assistance
    from atelier.reading_policy import fingerprints

    store, copy_id, _ = prepared_copy(tmp_path)
    with store.transaction() as conn:
        assessment = current(conn, copy_id)["assessment"]
    old = fingerprints(assessment)
    monkeypatch.setattr(assistance, "CRITICAL_SYMBOL", re.compile(r"[+−\[\]]"))
    changed = fingerprints(assessment)
    assert changed["preprocessing"] != old["preprocessing"]
    assert {key: value for key, value in changed.items() if key != "preprocessing"} == {
        key: value for key, value in old.items() if key != "preprocessing"
    }
