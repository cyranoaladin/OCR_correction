"""Calculs d’élève dans un environnement Linux éphémère et privé."""

from __future__ import annotations

import ast
import ctypes
import errno
import hashlib
import importlib.util
import json
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path


OUTPUT_LIMIT = 65_536
TIMEOUT = 5
UNAVAILABLE = "Isolement Bubblewrap et seccomp indisponible. Analyse statique uniquement."
ASSUMPTIONS = ("real", "nonzero", "positive", "nonnegative", "negative", "nonpositive")


class IsolationError(RuntimeError):
    pass


@contextmanager
def _memory_file(label: str, data: bytes = b""):
    descriptor = os.memfd_create(label, os.MFD_CLOEXEC)
    with os.fdopen(descriptor, "w+b") as stream:
        stream.write(data)
        stream.flush()
        stream.seek(0)
        yield stream


def _deny_syscalls(descriptor: int):
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_export_bpf.argtypes = [ctypes.c_void_p, ctypes.c_int]

    context = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not context:
        raise IsolationError(UNAVAILABLE)
    try:
        deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO(EPERM)
        for operation in (
            "clone", "clone3", "fork", "vfork", "socket", "socketpair", "socketcall",
            "io_uring_setup", "ptrace", "process_vm_readv", "process_vm_writev",
            "unshare", "setns", "bpf", "userfaultfd",
        ):
            syscall = lib.seccomp_syscall_resolve_name(operation.encode("ascii"))
            if syscall >= 0 and lib.seccomp_rule_add(context, deny, syscall, 0) != 0:
                raise IsolationError(UNAVAILABLE)
        if lib.seccomp_export_bpf(context, descriptor) != 0:
            raise IsolationError(UNAVAILABLE)
    finally:
        lib.seccomp_release(context)


def _command(policy: int, source: int, mode: str) -> list[str]:
    bubblewrap = shutil.which("bwrap")
    executable = str(Path(sys._base_executable).resolve())
    if not bubblewrap or not executable.startswith("/usr/") or not Path("/usr/bin/prlimit").is_file():
        raise IsolationError(UNAVAILABLE)
    command = [
        bubblewrap, "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
        "--cap-drop", "ALL", "--clearenv", "--setenv", "LC_ALL", "C.UTF-8",
        "--ro-bind", "/usr/lib", "/usr/lib", "--symlink", "usr/lib", "/lib",
        "--ro-bind-try", "/usr/lib64", "/usr/lib64", "--symlink", "usr/lib64", "/lib64",
        "--ro-bind", executable, "/python", "--ro-bind", "/usr/bin/prlimit", "/prlimit",
        "--ro-bind", str(Path(__file__).resolve()), "/runner.py",
        "--ro-bind-data", str(source), "/exercise.py",
        "--dev", "/dev", "--size", "2097152", "--tmpfs", "/tmp",
        "--chdir", "/tmp", "--seccomp", str(policy),
    ]
    if mode == "math":
        for package in ("sympy", "mpmath"):
            specification = importlib.util.find_spec(package)
            if specification is None or not specification.origin:
                raise IsolationError(f"Dépendance de calcul absente ({package}).")
            command += ["--ro-bind", str(Path(specification.origin).parent), f"/packages/{package}"]
    command += [
        "--remount-ro", "/", "--", "/prlimit", "--cpu=2:3", "--as=268435456", "--nproc=32",
        "--nofile=32", "--fsize=65536", "--core=0", "/python", "-I", "-S", "-B",
        "/exercise.py" if mode == "stdout" else "/runner.py",
    ]
    if mode != "stdout":
        command.append(mode)
    return command


def _terminate(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _capture(process) -> dict:
    stop = None
    deadline = time.monotonic() + TIMEOUT
    remaining = OUTPUT_LIMIT
    buffers = {"output": bytearray(), "stderr": bytearray()}
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ, "output")
        selector.register(process.stderr, selectors.EVENT_READ, "stderr")
        while selector.get_map() and not stop:
            delay = deadline - time.monotonic()
            if delay <= 0:
                stop = "timeout"
                break
            for key, _ in selector.select(delay):
                block = os.read(key.fd, min(8192, remaining + 1))
                if not block:
                    selector.unregister(key.fileobj)
                    continue
                buffers[key.data].extend(block[:remaining])
                remaining -= len(block)
                if remaining < 0:
                    stop = "output"
                    break
    if stop:
        _terminate(process)
    try:
        exit_code = process.wait(timeout=max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        stop = "timeout"
        _terminate(process)
        exit_code = process.wait(timeout=1)
    if not stop and exit_code in (-signal.SIGXCPU, 128 + signal.SIGXCPU):
        stop = "cpu"
    return {
        "returncode": exit_code,
        "stop": stop,
        **{key: content.decode("utf-8", errors="replace") for key, content in buffers.items()},
    }


def _invoke(mode: str, source: str = "", stdin: str = "") -> dict:
    try:
        with (
            _memory_file("atelier-filtre") as policy,
            _memory_file("atelier-exercice", source.encode("utf-8")) as exercise,
            tempfile.TemporaryFile("w+b") as input_stream,
        ):
            _deny_syscalls(policy.fileno())
            policy.seek(0)
            input_stream.write(stdin.encode("utf-8"))
            input_stream.seek(0)
            command = _command(policy.fileno(), exercise.fileno(), mode)
            with subprocess.Popen(
                command, stdin=input_stream, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True, pass_fds=(policy.fileno(), exercise.fileno()),
            ) as process:
                return _capture(process)
    except (OSError, AttributeError, subprocess.SubprocessError) as error:
        raise IsolationError(UNAVAILABLE) from error


@lru_cache(maxsize=1)
def isolation_available() -> bool:
    try:
        result = _invoke("probe")
    except IsolationError:
        return False
    return result["returncode"] == 0 and result["output"] == "atelier-confinement-ok\n"


def _function_mode(case: dict) -> bool:
    return "function" in case


def _valid_cases(cases: list[dict]) -> bool:
    if not isinstance(cases, list) or not 1 <= len(cases) <= 20:
        return False
    for case in cases:
        if not isinstance(case, dict):
            return False
        if _function_mode(case):
            if set(case) != {"function", "args", "expected"}:
                return False
            if not isinstance(case["function"], str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,79}", case["function"]):
                return False
            if not isinstance(case["args"], list) or len(case["args"]) > 20:
                return False
        elif set(case) != {"input", "expected"} or not all(isinstance(case[key], str) for key in case):
            return False
        try:
            if len(json.dumps(case, allow_nan=False).encode("utf-8")) > OUTPUT_LIMIT:
                return False
        except (TypeError, ValueError, RecursionError):
            return False
    return True


def _run_case(code: str, case: dict) -> dict:
    if _function_mode(case):
        request = {"function": case["function"], "args": case["args"]}
        outcome = _invoke("function", code, json.dumps(request, allow_nan=False))
        try:
            actual = json.loads(outcome["output"])
            matches = json.dumps(actual, sort_keys=True) == json.dumps(case["expected"], sort_keys=True)
        except (TypeError, ValueError, RecursionError):
            matches = False
    else:
        outcome = _invoke("stdout", code, case["input"])
        matches = outcome["output"] == case["expected"]
    return {**case, **outcome, "passed": outcome["returncode"] == 0 and not outcome["stop"] and matches}


def run_python(code: str, cases: list[dict], *, check_pending: Callable[[], None] | None = None) -> dict:
    """Exécute le code exact une fois par cas. Le résultat des tests ne note pas la copie."""
    if not isinstance(code, str) or not code or len(code.encode("utf-8")) > OUTPUT_LIMIT or "\0" in code:
        return {"status": "invalid", "reason": "Code vide ou hors limite."}
    if not _valid_cases(cases):
        return {"status": "invalid", "reason": "Cas de test invalides ou hors limite."}
    if not isolation_available():
        return {"status": "unavailable", "reason": UNAVAILABLE}
    try:
        results = []
        for case in cases:
            if check_pending is not None:
                check_pending()
            results.append(_run_case(code, case))
    except IsolationError as error:
        return {"status": "unavailable", "reason": str(error)}
    return {
        "status": "completed",
        "code_sha256": hashlib.sha256(code.encode("utf-8")).hexdigest(),
        "environment": {"python": sys.version.split()[0], "confinement": "bubblewrap+seccomp"},
        "cases": results,
    }


def check_math(left: str, right: str, assumptions: dict) -> dict:
    """Vérifie une identité scalaire dans le domaine réel déclaré. Échec ⇒ inconnu."""
    if (
        not all(isinstance(expr, str) and 0 < len(expr) <= 400 for expr in (left, right))
        or not isinstance(assumptions, dict) or len(assumptions) > 1
        or any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,11}", name) or value not in ASSUMPTIONS
               for name, value in assumptions.items())
    ):
        return {"status": "unknown", "reason": "Expression ou hypothèses hors contrat."}
    if not isolation_available():
        return {"status": "unavailable", "reason": UNAVAILABLE}
    try:
        result = _invoke("math", stdin=json.dumps({"left": left, "right": right, "assumptions": assumptions}))
    except IsolationError as error:
        return {"status": "unavailable", "reason": str(error)}
    if result["returncode"] != 0 or result["stop"]:
        return {"status": "unknown", "reason": "Calcul interrompu ou hors ressources."}
    try:
        return json.loads(result["output"])
    except json.JSONDecodeError:
        return {"status": "unknown", "reason": "Résultat symbolique indisponible."}


def _symbolic_tree(raw: str):
    source = raw.strip().replace("^", "**")
    tree = ast.parse(source, mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 110:
        raise ValueError("Expression trop complexe.")
    return source, tree.body


def _symbolic_value(sym, source, node, variable, guards):
    if isinstance(node, ast.Constant):
        token = ast.get_source_segment(source, node)
        if token and re.fullmatch(r"\d{1,14}(?:\.\d{1,12})?|\.\d{1,12}", token):
            return sym.Rational(token)
    elif isinstance(node, ast.Name) and node.id == str(variable):
        return variable
    elif isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub):
        value = _symbolic_value(sym, source, node.operand, variable, guards)
        return -value if isinstance(node.op, ast.USub) else value
    elif isinstance(node, ast.BinOp):
        left = _symbolic_value(sym, source, node.left, variable, guards)
        right = _symbolic_value(sym, source, node.right, variable, guards)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            guards.append((right, "nonzero"))
            return left / right
        if isinstance(node.op, ast.Pow) and right.is_Integer and -12 <= right <= 12:
            if right <= 0:
                guards.append((left, "nonzero"))
            return left ** right
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and len(node.args) == 1 and not node.keywords:
        value = _symbolic_value(sym, source, node.args[0], variable, guards)
        if node.func.id == "sqrt":
            guards.append((value, "nonnegative"))
            return sym.sqrt(value)
        if node.func.id == "abs":
            return sym.Abs(value)
    raise ValueError("Opération ou symbole hors grammaire.")


def _domain(sym, hypotheses: str):
    return {
        "real": sym.S.Reals,
        "nonzero": sym.S.Reals - sym.FiniteSet(0),
        "positive": sym.Interval.open(0, sym.oo),
        "nonnegative": sym.Interval(0, sym.oo),
        "negative": sym.Interval.open(-sym.oo, 0),
        "nonpositive": sym.Interval(-sym.oo, 0),
    }[hypotheses]


def _guarded_domain(sym, variable, permitted, guards):
    for expression, restriction in guards:
        if restriction == "nonzero":
            allowed = permitted - sym.solveset(expression, variable, domain=permitted)
        else:
            allowed = sym.solve_univariate_inequality(expression >= 0, variable, relational=False, domain=permitted)
        permitted = permitted.intersect(allowed)
    if permitted.has(sym.ConditionSet) or permitted.is_empty is None:
        raise ValueError("Domaine impossible à établir.")
    return permitted


def _calculate(request: dict) -> dict:
    sys.path.insert(0, "/packages")
    import sympy as sym

    formulas = [_symbolic_tree(request[key]) for key in ("left", "right")]
    variables = {
        node.id for _, tree in formulas for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id not in ("sqrt", "abs")
    } | set(request["assumptions"])
    if len(variables) > 1 or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,11}", name) for name in variables):
        raise ValueError("Une seule variable réelle est prise en charge.")
    var_name = next(iter(variables), "x")
    assumption = request["assumptions"].get(var_name, "real")
    variable = sym.Symbol(var_name, real=True, **({assumption: True} if assumption != "real" else {}))
    common = _domain(sym, assumption)
    values, domains = [], []
    for source, tree in formulas:
        guards = []
        values.append(_symbolic_value(sym, source, tree, variable, guards))
        domains.append(_guarded_domain(sym, variable, common, guards))
    limits = {"left_domain": str(domains[0]), "right_domain": str(domains[1])}
    if any(domain.is_empty for domain in domains):
        return {"status": "unknown", "reason": "Domaine vide.", **limits}
    difference = domains[0].symmetric_difference(domains[1])
    if difference.is_empty is False:
        return {"status": "not_equivalent", "reason": "Domaines différents.", **limits}
    if difference.is_empty is None:
        return {"status": "unknown", "reason": "Égalité des domaines indécidable.", **limits}
    difference = sym.simplify(values[0] - values[1])
    if difference.is_zero is True:
        return {"status": "equivalent", **limits}
    for sample in (0, 1, -1, 2, -2, sym.Rational(1, 2), sym.Rational(-1, 2)):
        if domains[0].contains(sample) == sym.S.true and difference.subs(variable, sample).is_zero is False:
            return {"status": "not_equivalent", "witness": f"{var_name} = {sample}", **limits}
    return {"status": "unknown", "reason": "Identité non démontrée.", **limits}


def _child(mode: str):
    if mode == "probe":
        import socket

        try:
            socket.socket()
        except PermissionError:
            if not os.path.exists("/home") and not os.path.exists("/proc"):
                print("atelier-confinement-ok")
        return
    if mode == "function":
        import runpy

        request = json.load(sys.stdin)
        definitions = runpy.run_path("/exercise.py", run_name="__copy__")
        response = definitions[request["function"]](*request["args"])
        print(json.dumps(response, ensure_ascii=False, allow_nan=False))
        return
    try:
        response = _calculate(json.load(sys.stdin))
    except (ValueError, SyntaxError, TypeError, NotImplementedError, ArithmeticError) as error:
        response = {"status": "unknown", "reason": str(error)[:300]}
    print(json.dumps(response, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    _child(sys.argv[1])
