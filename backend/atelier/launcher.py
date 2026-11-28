import argparse
from contextlib import closing
import fcntl
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .documents import limits
from .frontend_build import BuildError, verifier
from .release import VERSION
from .store import Store, location

ROOT = Path(__file__).resolve().parents[2]
COMMAND = "atelier.launcher"


def port():
    value = int(os.environ.get("ATELIER_PORT", "8765"))
    if not 1024 <= value <= 65535:
        raise SystemExit("ATELIER_PORT doit être compris entre 1024 et 65535.")
    return value


def address():
    return f"http://127.0.0.1:{port()}"


def pid_file(root):
    return root / "temporaires" / "serve.pid"


def service_pid(root):
    try:
        with pid_file(root).open("r") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return None
            except BlockingIOError:
                value = int(file.read().strip())
                arguments = (Path("/proc") / str(value) / "cmdline").read_bytes().split(b"\0")
                if b"atelier.launcher" in arguments and b"supervise" in arguments:
                    return value
    except (OSError, ValueError):
        return None
    return None


def health():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(address() + "/api/v1/health", timeout=1) as response:
            return json.load(response)
    except (urllib.error.URLError, ValueError, TimeoutError):
        return None


def supervise(store):
    with pid_file(store.root).open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        lock.seek(0)
        lock.truncate()
        lock.write(str(os.getpid()))
        lock.flush()
        exiting = False

        def exit_gracefully(*_):
            nonlocal exiting
            exiting = True

        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, exit_gracefully)
        store.init()
        worker = subprocess.Popen([sys.executable, "-m", "atelier.worker"])
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "atelier.api:create_app", "--factory",
                                   "--host", "127.0.0.1", "--port", str(port()), "--no-access-log", "--no-proxy-headers",
                                   "--timeout-graceful-shutdown", "8"])
        try:
            while not exiting and server.poll() is None and worker.poll() is None:
                time.sleep(0.25)
        finally:
            for proc in (worker, server):
                if proc.poll() is None:
                    proc.terminate()
            for proc in (server, worker):
                try:
                    proc.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def start(store, open_browser):
    if service_pid(store.root) is None:
        if health():
            raise SystemExit("Une autre instance occupe ce port. Choisissez ATELIER_PORT.")
        with (store.tmp / "service.log").open("ab") as log:
            subprocess.Popen([sys.executable, "-m", COMMAND, "supervise"], stdin=subprocess.DEVNULL, stdout=log,
                             stderr=log, start_new_session=True)
    for _ in range(55):
        report = health()
        if report and report.get("worker") and service_pid(store.root):
            print(f"Atelier prêt · {address()}")
            if open_browser and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("xdg-open"):
                subprocess.Popen(["xdg-open", address()], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            return
        time.sleep(0.2)
    raise SystemExit(f"Démarrage incomplet. Consultez {store.tmp / 'service.log'}.")


def stop(store):
    current = service_pid(store.root)
    if current:
        os.kill(current, signal.SIGTERM)
        for _ in range(100):
            if not service_pid(store.root):
                print("Atelier arrêté.")
                return
            time.sleep(0.2)
        raise SystemExit("Arrêt en cours. Vérifiez ./atelier status.")
    print("Atelier arrêté.")


def diagnostic(root):
    from .providers import provider_status
    from .sandbox import isolation_available

    database = root / "atelier.sqlite3"
    expected = max(int(migration.name.split("_")[0])
                   for migration in Path(__file__).with_name("migrations").glob("*.sql"))
    integrity = "base absente"
    revision = None
    if database.is_file():
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
            integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
            revision = conn.execute("PRAGMA user_version").fetchone()[0]
    checks = (health() or {}) if service_pid(root) else {}
    status = provider_status(root / "configuration")
    disk_root = next(path for path in (root, *root.parents) if path.is_dir())
    print(json.dumps({"version": VERSION, "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
                      "migration": revision, "migration_attendue": expected, "integrite": integrity, "data": str(root),
                      "disque_octets_libres": shutil.disk_usage(disk_root).free, "ecriture": os.access(disk_root, os.W_OK),
                      "adresse": address(), "version_service": checks.get("version"), "serveur": bool(checks), "worker": checks.get("worker", False),
                      "isolement": isolation_available(), "limites_import": limits(),
                      "connecteurs": {provider: {"configuré": state["configured"], "qualifié": list(state["qualified"])}
                                      for provider, state in status.items()}}, ensure_ascii=False, indent=2))

def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("start", "stop", "restart", "status", "diagnostic", "supervise"))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if args.command in ("start", "restart", "supervise"):
        try:
            verifier(ROOT)
        except BuildError as cause:
            raise SystemExit(str(cause)) from None
    root = location()
    if args.command == "diagnostic":
        diagnostic(root)
        return
    store = Store(root)
    if args.command == "supervise":
        supervise(store)
    elif args.command == "status":
        status = health() if service_pid(store.root) else None
        print(f"{address()} · " + ("serveur actif, worker actif" if status and status["worker"] else
                                   "serveur actif, worker indisponible" if status else "arrêté"))
    elif args.command == "stop":
        stop(store)
    else:
        if args.command == "restart":
            stop(store)
        start(store, not args.no_browser)


if __name__ == "__main__":
    main()
