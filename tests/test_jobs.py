import pytest
from fastapi import HTTPException


def modules():
    try:
        from atelier.jobs import budget, claim, enqueue, recover, set_budget, transition
        from atelier.store import Store
    except ImportError as exc:
        raise AssertionError("La file persistante doit être disponible") from exc
    return Store, budget, claim, enqueue, recover, set_budget, transition


def test_budget_reserves_and_unknown_is_not_retried_or_refunded(tmp_path):
    Store, budget, claim, enqueue, recover, set_budget, transition = modules()
    store = Store(tmp_path)
    store.init()
    with store.transaction(write=True) as conn:
        set_budget(conn, "1.00")
        first = enqueue(conn, "grade", 1, {"version": 2}, "openai", "test", "0.70")
        assert enqueue(conn, "grade", 1, {"version": 2}, "openai", "test", "0.70")["id"] == first["id"]
        with pytest.raises(HTTPException) as error:
            enqueue(conn, "grade", 1, {"version": 3}, "openai", "test", "0.40")
        assert error.value.status_code == 409
        job = claim(conn)
        assert job["id"] == first["id"]
        conn.execute("UPDATE job SET sent=1,lease=0 WHERE id=?", (job["id"],))
        recover(conn)
        assert claim(conn) is None
        totals = budget(conn)
        assert float(totals["reserved"]) == 0
        assert float(totals["unknown"]) == .70
        assert float(totals["remaining"]) == .30


def test_interrupted_local_job_replays(tmp_path):
    Store, _, claim, enqueue, recover, _, transition = modules()
    store = Store(tmp_path)
    store.init()
    with store.transaction(write=True) as conn:
        row = enqueue(conn, "import", 1, {"digest": "test"})
        assert claim(conn)["id"] == row["id"]
        conn.execute("UPDATE job SET lease=0 WHERE id=?", (row["id"],))
    with Store(tmp_path).transaction(write=True) as conn:
        recover(conn)
        assert claim(conn)["attempt"] == 2
        transition(conn, row["id"], "succeeded")
        assert claim(conn) is None


def test_lowering_budget_halts_already_reserved_remote_work(tmp_path):
    Store, budget, claim, enqueue, _, set_budget, _ = modules()
    store = Store(tmp_path)
    store.init()
    with store.transaction(write=True) as conn:
        set_budget(conn, "2")
        row = enqueue(conn, "grade", 1, {"version": 2}, "openai", "test", "1.5")
        set_budget(conn, "1")
        assert claim(conn) is None
        assert conn.execute("SELECT state FROM job WHERE id=?", (row["id"],)).fetchone()["state"] == "paused"
        assert budget(conn)["used"] == "0"
