import pytest
from fastapi import HTTPException

from atelier import sandbox, worker
from atelier.copies import current
from atelier.jobs import claim, control, enqueue, set_budget
from atelier.local_ocr import LocalOCRError
from atelier.store import dump, load, one
from test_assisted_workflow import assigned_copy
from test_reading_impact import scored_copy
from test_receipts import browser


def job_row(store, identifier):
    with store.transaction() as conn:
        return one(conn, 'SELECT * FROM job WHERE id=?', (identifier,))


def next_job(store):
    with store.transaction(write=True) as conn:
        return claim(conn)


@pytest.mark.parametrize('kind', ['python_check', 'math_check', 'read_local', 'image_variant'])
@pytest.mark.parametrize('action', ['pause', 'cancel'])
def test_local_control_wins_before_publication_and_pause_reuses_id(tmp_path, monkeypatch, kind, action):
    if kind == 'python_check':
        store, copy_id, initial, job_id, _ = scored_copy(tmp_path)
        result = {'status': 'completed', 'code_sha256': 'f' * 64, 'cases': []}
        operation = 'atelier.worker.run_python'
    else:
        store, copy_id, page = assigned_copy(tmp_path)
        with browser(store) as client:
            if kind == 'math_check':
                response = client.post(f'/api/v1/copies/{copy_id}/checks/math',
                                       json={'version': 1, 'left': '2 + 3', 'right': '5', 'assumptions': {}})
                operation, result = 'atelier.worker.check_math', {'status': 'equivalent'}
            elif kind == 'read_local':
                monkeypatch.setattr('atelier.operations.local_ocr_available', lambda: True)
                response = client.post(f'/api/v1/copies/{copy_id}/read-local', json={'version': 1, 'page_id': page})
                operation, result = 'atelier.worker.read_page', []
            else:
                response = client.post(f'/api/v1/pages/{page}/variants', json={'rotation': 90})
                operation, result = 'atelier.image_variants.prepare_variant', {'jpeg': b'fictive', 'transform': []}
            assert response.status_code == 202, response.text
            job_id = response.json()['id']
        with store.transaction() as conn:
            initial = current(conn, copy_id)['copy']
    job = next_job(store)
    assert job['id'] == job_id
    original_blobs = set(store.blobs.iterdir())
    calls = []

    def work(*args, **kwargs):
        calls.append(job['id'])
        if len(calls) == 1:
            with store.transaction(write=True) as conn:
                assert control(conn, job['id'], action)['state'] == ('pausing' if action == 'pause' else 'cancelling')
        return result.copy()

    monkeypatch.setattr(operation, work)
    worker.process(store, job)
    stopped = job_row(store, job['id'])
    assert stopped['state'] == ('paused' if action == 'pause' else 'cancelled')
    assert stopped['result'] is None and stopped['attempt'] == 1 and stopped['charged'] == 0
    assert set(store.blobs.iterdir()) == original_blobs
    with store.transaction() as conn:
        assert conn.execute('SELECT count(*) FROM image_transform').fetchone()[0] == 0
        assert current(conn, copy_id)['copy'] == initial
    if action == 'pause':
        with store.transaction(write=True) as conn:
            queued = control(conn, job['id'], 'resume')
            assert queued['id'] == job['id'] and queued['state'] == 'queued'
        resumed = next_job(store)
        assert resumed['id'] == job['id'] and resumed['attempt'] == 2
        worker.process(store, resumed)
        finished = job_row(store, job['id'])
        assert finished['state'] == ('awaiting_review' if kind == 'read_local' else 'succeeded')
        assert load(finished['result']) and calls == [job['id'], job['id']]
    else:
        assert next_job(store) is None


@pytest.mark.parametrize('action', ['pause', 'cancel'])
def test_local_error_cannot_overwrite_a_concurrent_control(tmp_path, monkeypatch, action):
    store, copy_id, page = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        queued = enqueue(conn, 'math_check', copy_id, {'left': '2', 'right': '2', 'assumptions': {}})
    job = next_job(store)

    def work(*_):
        with store.transaction(write=True) as conn:
            control(conn, job['id'], action)
        raise LocalOCRError('Erreur fictive injectée à la fin du traitement')

    monkeypatch.setattr(worker, 'check_math', work)
    worker.process(store, job)
    outcome = job_row(store, queued['id'])
    assert outcome['state'] == ('paused' if action == 'pause' else 'cancelled')
    assert outcome['result'] is None and outcome['error'] is None


@pytest.mark.parametrize('action', ['pause', 'cancel'])
def test_python_does_not_start_the_next_sandbox_case_after_control(tmp_path, monkeypatch, action):
    store, _, _, identifier, _ = scored_copy(tmp_path)
    with store.transaction(write=True) as conn:
        job = one(conn, 'SELECT payload FROM job WHERE id=?', (identifier,))
        payload = load(job['payload'])
        payload['cases'].append({'input': '2', 'expected': '10\n'})
        conn.execute('UPDATE job SET payload=? WHERE id=?', (dump(payload), identifier))
    job = next_job(store)
    started = []

    def case(_code, parameters):
        started.append(parameters['input'])
        if len(started) == 1:
            with store.transaction(write=True) as conn:
                control(conn, identifier, action)
        return {'passed': True}

    monkeypatch.setattr(sandbox, 'isolation_available', lambda: True)
    monkeypatch.setattr(sandbox, '_run_case', case)
    worker.process(store, job)
    assert started == ['']
    assert job_row(store, identifier)['state'] == ('paused' if action == 'pause' else 'cancelled')


def test_stop_between_claim_and_work_never_starts_a_local_check(tmp_path, monkeypatch):
    store, identifier, _, task, _ = scored_copy(tmp_path)
    job = next_job(store)
    with store.transaction(write=True) as conn:
        assert control(conn, task, 'cancel')['state'] == 'cancelling'
    monkeypatch.setattr(worker, 'run_python', lambda *_args, **_kwargs: pytest.fail('Une tâche annulée a démarré.'))
    worker.process(store, job)
    assert job_row(store, task)['state'] == 'cancelled'


@pytest.mark.parametrize('stage', ['before', 'after', 'uncertain'])
def test_remote_control_respects_send_and_accounting_boundary(tmp_path, monkeypatch, stage):
    store, copy_id, _ = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        set_budget(conn, '1')
        queued = enqueue(conn, 'read', copy_id, {'plan': {}}, 'openai', 'simulation', '0.1')
    job = next_job(store)
    monkeypatch.setattr(worker, 'still_current', lambda *_: True)
    monkeypatch.setattr(worker, 'apply_analysis', lambda *_: pytest.fail('Une réponse distante annulée a été appliquée.'))

    def local_double(_store, _job, _plan, before_send):
        if stage == 'before':
            with store.transaction(write=True) as conn:
                assert control(conn, job['id'], 'pause')['state'] == 'pausing'
            assert before_send() is False
            return None
        assert before_send() is True
        with store.transaction(write=True) as conn:
            with pytest.raises(HTTPException) as rejected:
                control(conn, job['id'], 'pause')
            assert rejected.value.status_code == 409
            assert control(conn, job['id'], 'cancel')['state'] == 'cancelling'
        if stage == 'uncertain':
            raise worker.ProviderError('outcome_unknown', 'Simulation, aucun client appelé')
        return {'result': {'regions': []}, 'usage': {'input_tokens': 3}, 'request_id': 'req_fictif',
                'response_id': 'res_fictif'}

    monkeypatch.setattr(worker, 'run_inference', local_double)
    worker.process(store, job)
    row = job_row(store, queued['id'])
    assert row['state'] == {'before': 'paused', 'after': 'cancelled', 'uncertain': 'outcome_unknown'}[stage]
    assert row['charged'] == (0 if stage == 'before' else 100_000)
    with store.transaction() as conn:
        receipts = conn.execute("SELECT data FROM audit WHERE kind='provider_attempt' AND entity=?", (row['id'],)).fetchall()
        assert len(receipts) == (0 if stage == 'before' else 1)
        if stage == 'after':
            receipt = load(receipts[0]['data'])
            assert receipt['request_id'] == 'req_fictif' and receipt['consumption'] == {'input_tokens': 3}
