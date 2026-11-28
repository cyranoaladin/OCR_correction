from atelier.jobs import claim, enqueue, set_budget
from atelier.providers import ProviderError
from atelier.worker import process

from test_assisted_workflow import assigned_copy
from test_receipts import browser


def test_partial_provider_response_has_no_application_and_expurgated_receipt(tmp_path, monkeypatch):
    store, copy_id, _ = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        set_budget(conn, "0.20")
        enqueued = enqueue(conn, "qualify_read", None, {"identity": "secret simulé"},
                           "chatgpt", "modèle-fictif", "0.10")
        task = claim(conn)

    def response(*_):
        raise ProviderError("incomplete", "réponse tronquée", request_id="req_fictive", usage={"input_tokens": 17})

    monkeypatch.setattr("atelier.worker.qualify", response)
    process(store, task)
    with browser(store) as client:
        result = client.get(f"/api/v1/jobs/{enqueued['id']}/receipts")
        assert result.status_code == 200, result.text
        [proof] = result.json()["receipts"]
        assert proof["status"] == "incomplete"
        assert proof["schema_validation"] == "non aboutie"
        assert proof["business_validation"] == "non appliquée"
        assert proof["request_id"] == "req_fictive"
        assert proof["consumption"]["input_tokens"] == 17
        assert proof["account_balance"] is None and proof["billed_cost"] is None
        assert "secret simulé" not in result.text
        copy = client.get(f"/api/v1/copies/{copy_id}").json()["copy"]
        assert copy["proposals"] == {} and copy["score"]["grade"] is None
