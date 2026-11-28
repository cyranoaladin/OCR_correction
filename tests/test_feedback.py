import pytest

from atelier.feedback import review_warnings


def test_flags_an_inference_about_effort_and_accepts_a_fact():
    assert review_warnings("Manque de travail, reprenez le cours.")
    assert review_warnings("Camille n’a pas travaillé.")
    assert not review_warnings("La deuxième étape de la démonstration n’est pas justifiée. Précisez le domaine de x.")


@pytest.mark.parametrize("comment", [
    "L’élève n’a fourni aucun effort.",
    "L’élève n’a fait aucun effort.",
    "Cette élève est démotivée.",
    "Il a fait rédiger la réponse par une IA.",
    "L’élève présente un trouble de l’attention.",
    "Cette copie prouve que l’élève est peu doué.",
])
def test_explicit_attributions_about_a_pupil_are_flagged(comment):
    assert review_warnings(comment)


@pytest.mark.parametrize("comment", [
    "Le tableau indique l’effort mesuré en newtons.",
    "Le texte explique le fonctionnement d’une IA.",
    "L’absence de réponse ne suffit pas à déduire un trouble de l’attention.",
    "La réponse explique pourquoi le personnage est démotivé.",
])
def test_observable_facts_and_course_topics_are_preserved(comment):
    assert not review_warnings(comment)


def test_finalization_blocks_an_explicit_imputation_after_draft_saving(tmp_path):
    from test_assisted_workflow import assigned_copy
    from test_receipts import browser

    store, identifier, page = assigned_copy(tmp_path)
    with browser(store) as client:
        path = f"/api/v1/copies/{identifier}"
        drafted = client.patch(path, json={"version": 1, "regions": [
            {"id": "R1", "page_id": page, "box": [.1, .1, .4, .1], "question": "Q1",
             "text": "x = 2", "validated": True}
        ]}).json()["copy"]
        decision = client.post(path + "/decisions", json={"version": drafted["version"], "criterion_id": "C1",
            "region_id": "R1", "points": "1", "motive": "Une solution est donnée."})
        assert decision.status_code == 200, decision.text
        written = client.patch(path, json={"version": decision.json()["copy"]["version"],
            "feedback": "L’élève n’a fourni aucun effort."}).json()["copy"]
        assert written["feedback_warnings"]
        assert client.post(path + "/finalize", json={"version": written["version"]}).status_code == 409
        rewritten = client.patch(path, json={"version": written["version"],
            "feedback": "Une solution est donnée et la seconde manque."}).json()["copy"]
        assert client.post(path + "/finalize", json={"version": rewritten["version"]}).status_code == 200
