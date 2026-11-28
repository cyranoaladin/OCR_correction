import hashlib
import json
from pathlib import Path

import pytest

from atelier.grading import RubricInput, validate_rubric
from atelier.structured_rubric import parse_structured_rubric


REFERENCE = Path(__file__).with_name("fixtures") / "bareme-continuite-terminale.json"
REFERENCE_SHA = "d70e8c7eeb09646cf048bd1925f5476a5298f00fd15ee3e97e0109050c7afe3d"


def other_rubric():
    return {
        "titre": "Démonstrations et programmes fictifs",
        "version": "2.7",
        "source": "../corrige-non-fourni.pdf",
        "donnees": {"a": "Ligne 1\nLigne 2"},
        "unite_en_points": 0.125,
        "max_unites": 7,
        "exercices": {"B": 7},
        "consignes": ["Accepter une démonstration alternative et les renvois."],
        "questions": [
            {
                "id": "Q1a",
                "exercice": "B",
                "max_unites": 5,
                "criteres": [
                    {"id": "c-1", "max_unites": 4, "attendu": "Preuve complète (1 unité pour le schéma, 3 supplémentaires pour la preuve)"},
                    {"id": "c-2", "max_unites": 1, "attendu": "Conclusion justifiée"},
                ],
            },
            {"id": "B.2", "max_unites": 2, "criteres": [{"id": "c-3", "max_unites": 2, "attendu": "Écriture correcte"}]},
        ],
        "contrat_sortie": {"unites": "entier ou null"},
    }


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode()


def test_imports_exact_supplied_file_in_order_and_preserves_rules():
    source = REFERENCE.read_bytes()
    assert len(source) == 12230 and hashlib.sha256(source).hexdigest() == REFERENCE_SHA
    original = json.loads(source)
    parsed = parse_structured_rubric(source)
    assert parsed["title"] == original["titre"]
    assert parsed["declared_version"] == original["version"]
    assert parsed["format_version"] != original["version"]
    assert parsed["source"] == original["source"]
    assert parsed["data"] == original["donnees"]
    assert parsed["rules"] == original["consignes"]
    assert parsed["output_contract"] == original["contrat_sortie"]
    assert parsed["unit"] == "0.25"
    assert parsed["max_units"] == 80
    assert parsed["total_points"] == "20"
    assert [(item["id"], item["total_points"]) for item in parsed["exercises"]] == [("1", "4"), ("2", "8"), ("3", "8")]
    assert [(item["id"], item["max_units"]) for item in parsed["questions"]] == [
        ("1.1", 6), ("1.2", 6), ("1.3", 4), ("2.1", 8), ("2.2", 16), ("2.3a", 4),
        ("2.3b", 4), ("3.1", 10), ("3.2", 10), ("3.3", 12),
    ]
    original_criteria = [item for question in original["questions"] for item in question["criteres"]]
    assert len(parsed["criteria"]) == 53
    assert [(item["id"], item["label"]) for item in parsed["criteria"]] == [
        (item["id"], item["attendu"]) for item in original_criteria
    ]
    validate_rubric(RubricInput(version=1, rubric=parsed["criteria"], expected_maximum="20"))
    by_id = {item["id"]: item for item in parsed["criteria"]}
    assert by_id["1.1.1"]["values"] == ["0", "0.5"]
    assert by_id["3.3.1"]["values"] == ["0", "0.25", "0.75"]
    assert by_id["3.1.6"]["values"] == ["0", "0.25", "0.5", "0.75"]
    reviews = {item["criterion_id"]: item for item in parsed["credit_reviews"]}
    assert reviews["3.3.1"]["allowed_units"] == [0, 1, 3]
    assert "supplémentaires" in reviews["3.3.1"]["source"]
    assert "preuve directe complète" in reviews["3.1.6"]["source"]
    assert "1.1.1" not in reviews


def test_imports_other_family_member_with_explicit_mapping_and_no_float_roundoff():
    rubric = other_rubric()
    parsed = parse_structured_rubric(encode(rubric))
    assert parsed["source"] == rubric["source"]
    assert parsed["total_points"] == "0.875"
    assert [item["exercise"] for item in parsed["questions"]] == ["B", "B"]
    assert parsed["questions"][0]["criteria_ids"] == ["c-1", "c-2"]
    assert parsed["criteria"][0]["values"] == ["0", "0.125", "0.5"]
    assert parsed["criteria"][2]["values"] == ["0", "0.25"]


def test_unknown_fields_are_located_and_do_not_configure_active_criteria():
    rubric = other_rubric()
    rubric["budget"] = 7
    rubric["questions"][0]["criteres"][0]["tools"] = [{"type": "command"}]
    parsed = parse_structured_rubric(encode(rubric))
    assert any("$.budget" in message for message in parsed["warnings"])
    assert any("$.questions[0].criteres[0].tools" in message for message in parsed["warnings"])
    assert "budget" not in parsed
    assert "tools" not in parsed["criteria"][0]


@pytest.mark.parametrize(
    ("edit", "where"),
    [
        (lambda item: item.update(unite_en_points=True), r"\$\.unite_en_points"),
        (lambda item: item.update(unite_en_points=0.0000001), r"\$\.unite_en_points"),
        (lambda item: item.update(unite_en_points="0.25"), r"\$\.unite_en_points"),
        (lambda item: item.update(unite_en_points=1000000), r"\$\.unite_en_points"),
        (lambda item: item.update(max_unites=12), r"\$\.max_unites"),
        (lambda item: item.update(exercices={"B": 12}), r"\$\.max_unites"),
        (lambda item: item.update(exercices={"A": 1, "B": 6}), r"\$\.exercices\.A"),
        (lambda item: item["questions"][0].update(exercice="A"), r"\$\.questions\[0\]\.exercice"),
        (lambda item: item["questions"][1].update(id="Q1a"), r"\$\.questions\[1\]\.id"),
        (lambda item: item["questions"][0]["criteres"][1].update(id="c-1"), r"\$\.questions\[0\]\.criteres\[1\]\.id"),
        (lambda item: item["questions"][0]["criteres"][1].pop("attendu"), r"\$\.questions\[0\]\.criteres\[1\]\.attendu"),
        (lambda item: item["questions"][0]["criteres"][1].update(max_unites=2), r"\$\.questions\[0\]\.max_unites"),
        (lambda item: item["questions"][1].update(id=2.0), r"\$\.questions\[1\]\.id"),
        (lambda item: item["questions"][1].update(id="B.2\n"), r"\$\.questions\[1\]\.id"),
        (lambda item: item["questions"][1].update(id="2.3a"), r"\$\.questions\[1\]\.exercice"),
        (lambda item: item["questions"][0]["criteres"][1].update(max_unites=True), r"\$\.questions\[0\]\.criteres\[1\]\.max_unites"),
        (lambda item: item.pop("source"), r"\$\.source"),
    ],
)
def test_diagnoses_invalid_values_at_their_location(edit, where):
    rubric = other_rubric()
    edit(rubric)
    with pytest.raises(ValueError, match=where):
        parse_structured_rubric(encode(rubric))


@pytest.mark.parametrize(
    ("source", "where"),
    [
        (b'{"x": [{"id": "a", "id": "b"}]}', r"\$\.x\[0\]\.id.*dupliqu"),
        (b'{"x": NaN}', r"non fini"),
        (b'{"x": [}', r"ligne 1"),
        (b'{"x": "\\ud800"}', r"\$\.x.*Unicode"),
        (b"[" * 50 + b"0" + b"]" * 50, r"profondeur"),
        (b" " * 512001, r"512"),
    ],
)
def test_rejects_conflicting_or_unsafe_json_before_business_mapping(source, where):
    with pytest.raises(ValueError, match=where):
        parse_structured_rubric(source)


def test_refuses_to_round_unit_declaration_to_six_places():
    raw = encode(other_rubric()).replace(b"0.125", b"0.125000000000000000000000000000001")
    with pytest.raises(ValueError, match=r"\$\.unite_en_points"):
        parse_structured_rubric(raw)
