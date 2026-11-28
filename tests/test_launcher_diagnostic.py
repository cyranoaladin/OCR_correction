import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path


def test_diagnostic_never_applies_pending_migrations(tmp_path):
    data = tmp_path / "store"
    data.mkdir()
    database = data / "atelier.sqlite3"
    project = Path(__file__).resolve().parents[1]
    migrations = project / "backend/atelier/migrations"
    with sqlite3.connect(database) as conn:
        for version in range(1, 5):
            conn.executescript(next(migrations.glob(f"{version:03d}_*.sql")).read_text())
        conn.execute("PRAGMA user_version=4")
        conn.execute("INSERT INTO workspace VALUES (?, ?)", (2, "Restitution fictive"))
        conn.execute("""INSERT INTO job(id,kind,fingerprint,payload,created_at,updated_at)
            VALUES(1,'import','test','{}','2026-11-21','2026-11-21')""")
    before = database.read_bytes()
    result = subprocess.run([sys.executable, "-m", "atelier.launcher", "diagnostic"],
                            cwd=project, capture_output=True, text=True, check=True,
                            env={**os.environ,"PYTHONPATH":str(project / "backend"),"ATELIER_DATA":str(data),
                                 "ATELIER_PORT":"8793"})
    report = json.loads(result.stdout)
    assert report["migration"] == 4
    latest = max(int(item.name.split("_", 1)[0]) for item in migrations.glob("*.sql"))
    assert report["migration_attendue"] == latest
    assert report["integrite"] == "ok"
    assert report["serveur"] is False and report["worker"] is False
    assert database.read_bytes() == before
    assert set(data.iterdir()) == {database}
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (4,)
        assert conn.execute("SELECT name FROM workspace WHERE id=2").fetchone() == ("Restitution fictive",)
        assert conn.execute("SELECT state,attempt,sent FROM job").fetchone() == ("queued", 0, 0)
        assert not conn.execute("SELECT 1 FROM settings WHERE key='worker_heartbeat'").fetchone()
