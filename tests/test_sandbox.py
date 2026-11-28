import hashlib
from pathlib import Path

import pytest

from atelier import sandbox


def test_python_compares_exact_output_and_preserves_source_hash():
    code = "values = input().split()\nprint(len(values))\n"
    result = sandbox.run_python(code, [
        {"input": "un deux trois\n", "expected": "3\n"},
        {"input": "\n", "expected": "1\n"},
    ])
    assert result["status"] == "completed"
    assert result["code_sha256"] == hashlib.sha256(code.encode()).hexdigest()
    assert result["environment"]["confinement"] == "bubblewrap+seccomp"
    assert [entry["passed"] for entry in result["cases"]] == [True, False]


def test_function_cases_use_only_explicit_inputs():
    result = sandbox.run_python(
        "def premier(elements):\n    return elements[0]\n",
        [
            {"function": "premier", "args": [[4, 5]], "expected": 4},
            {"function": "premier", "args": [[]], "expected": None},
        ],
    )
    assert result["status"] == "completed"
    assert result["cases"][0]["passed"] is True
    assert result["cases"][1]["passed"] is False
    assert "IndexError" in result["cases"][1]["stderr"]


def test_python_syntax_error_is_from_unchanged_student_code():
    code = "if True:\nprint(1)\n"
    result = sandbox.run_python(code, [{"input": "", "expected": "1\n"}])
    assert "IndentationError" in result["cases"][0]["stderr"]
    assert result["cases"][0]["passed"] is False
    assert result["code_sha256"] == hashlib.sha256(code.encode()).hexdigest()


def test_cpu_limit_stops_infinite_loop():
    result = sandbox.run_python("while True:\n    pass\n", [{"input": "", "expected": ""}])
    assert result["cases"][0]["stop"] in {"cpu", "timeout"}
    assert result["cases"][0]["passed"] is False


def test_output_limit_stops_infinite_logs():
    result = sandbox.run_python(
        "while True:\n    print('a' * 1024)\n",
        [{"input": "", "expected": ""}],
    )
    outcome = result["cases"][0]
    assert outcome["stop"] == "output"
    assert len(outcome["output"].encode()) + len(outcome["stderr"].encode()) <= 65_536
    assert not outcome["passed"]


def test_memory_limit_rejects_single_oversized_allocation():
    result = sandbox.run_python(
        """try:
    bytearray(300 * 1024 * 1024)
except MemoryError:
    print("allocation refusée")
""",
        [{"input": "", "expected": "allocation refusée\n"}],
    )
    assert result["cases"][0]["passed"] is True


def test_home_environment_network_fork_and_root_are_isolated(monkeypatch, tmp_path):
    marker = tmp_path / "preuve-confinee.txt"
    marker.write_text("VALEUR_LOCALE_FICTIVE")
    monkeypatch.setenv("ATELIER_SECRET_FICTIF", "VALEUR_ENVIRONNEMENT_FICTIVE")
    code = f"""
import os, socket
print(os.environ.get("ATELIER_SECRET_FICTIF"))
for attempt in (
    lambda: open({str(marker)!r}).read(),
    lambda: os.listdir({str(Path.home())!r}),
    lambda: socket.socket(),
    lambda: os.fork(),
    lambda: open("/preuve.txt", "w"),
):
    try:
        attempt()
        print("unexpected")
    except OSError:
        print("blocked")
with open("/tmp/proof", "w") as handle:
    handle.write("ok")
print("tmp")
"""
    result = sandbox.run_python(code, [{"input": "", "expected": "None\n" + "blocked\n" * 5 + "tmp\n"}])
    assert result["cases"][0]["passed"] is True, result
    assert marker.read_text() == "VALEUR_LOCALE_FICTIVE"


def test_exec_disabled_if_isolation_missing(monkeypatch):
    monkeypatch.setattr(sandbox, "isolation_available", lambda: False)
    assert sandbox.run_python("print(1)", [{"input": "", "expected": "1\n"}])["status"] == "unavailable"
    assert sandbox.check_math("x + x", "2 * x", {})["status"] == "unavailable"


def test_symbolic_identity_and_domain_guard():
    assert sandbox.check_math("(x + 1)**2", "x**2 + 2*x + 1", {})["status"] == "equivalent"
    mismatch = sandbox.check_math("x / x", "1", {})
    assert mismatch["status"] == "not_equivalent"
    assert mismatch["left_domain"] != mismatch["right_domain"]
    assert sandbox.check_math("x / x", "1", {"x": "nonzero"})["status"] == "equivalent"
    assert sandbox.check_math("sqrt(x**2)", "x", {"x": "nonnegative"})["status"] == "equivalent"
    assert sandbox.check_math("x / 0", "x / 0", {})["status"] == "unknown"


@pytest.mark.parametrize("expression", ["x +", "x**10000", "a + " * 100 + "0", "__import__('sys')"])
def test_symbolic_rejects_invalid_or_unbounded_expression(expression):
    assert sandbox.check_math(expression, "x", {})["status"] == "unknown"
