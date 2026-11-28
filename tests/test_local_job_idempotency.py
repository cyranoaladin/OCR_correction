from concurrent.futures import ThreadPoolExecutor

import pytest

from atelier.jobs import transition
from test_assisted_workflow import assigned_copy
from test_receipts import browser


def submit(client, route, data, key):
    return client.post('/api/v1' + route, json=data, headers={'Idempotency-Key': key})


@pytest.mark.parametrize('kind', ['python', 'math', 'read-local'])
def test_key_replays_local_check_after_source_version_moves_and_engine_is_unavailable(tmp_path, monkeypatch, kind):
    store, copy, page = assigned_copy(tmp_path)
    monkeypatch.setattr('atelier.check_routes.isolation_available', lambda: True)
    monkeypatch.setattr('atelier.operations.local_ocr_available', lambda: True)
    endpoint = f'/copies/{copy}'
    with browser(store) as client:
        version = 1
        if kind == 'python':
            made = client.patch('/api/v1' + endpoint, json={'version': version, 'regions': [{
                'id': 'L1', 'page_id': page, 'kind': 'code', 'text': 'print(2)', 'question': 'Q1',
                'box': [.1, .1, .5, .2], 'validated': True,
            }]})
            assert made.is_success, made.text
            version = made.json()['copy']['version']
            data = {'version': version, 'region_id': 'L1', 'cases': [{'input': '', 'expected': '2\n'}]}
        elif kind == 'math':
            data = {'version': version, 'left': '1 + 1', 'right': '2', 'assumptions': {}}
        else:
            data = {'version': version, 'page_id': page}
        route = endpoint + ('/read-local' if kind == 'read-local' else f'/checks/{kind}')
        with ThreadPoolExecutor(max_workers=2) as executor:
            replies = list(executor.map(lambda _: submit(client, route, data, 'same-local-check'), range(2)))
        assert [reply.status_code for reply in replies] == [202, 202]
        first, simultaneous = [reply.json()['id'] for reply in replies]
        assert simultaneous == first
        with store.transaction(write=True) as conn:
            transition(conn, first, 'failed', error='Moteur fictif indisponible.')
        changed = client.patch('/api/v1' + endpoint, json={'version': version, 'feedback': 'Relecture fictive'})
        assert changed.is_success, changed.text
        assert changed.json()['copy']['version'] > version
    with browser(store) as reopened:
        replayed = submit(reopened, route, data, 'same-local-check')
        assert replayed.status_code == 202 and replayed.json()['id'] == first, replayed.text
        assert replayed.json()['state'] == 'failed'
        conflict = submit(reopened, route, {**data, 'version': version + 1}, 'same-local-check')
        assert conflict.status_code == 409 and 'clé d’idempotence' in conflict.json()['detail']
        assert submit(reopened, route, data, 'new-but-stale-key').status_code == 409
        monkeypatch.setattr('atelier.check_routes.isolation_available', lambda: False)
        monkeypatch.setattr('atelier.operations.local_ocr_available', lambda: False)
        assert submit(reopened, route, data, 'same-local-check').json()['id'] == first
    with store.transaction() as conn:
        assert conn.execute('SELECT count(*) FROM job').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM job WHERE provider IS NOT NULL').fetchone()[0] == 0


def test_variant_replays_failed_id_and_new_key_can_start_a_new_attempt(tmp_path):
    store, _, page = assigned_copy(tmp_path)
    route = f'/pages/{page}/variants'
    with browser(store) as client:
        first = submit(client, route, {'rotation': 90}, 'variant-command-first')
        assert first.status_code == 202, first.text
        origin = first.json()['id']
        with store.transaction(write=True) as conn:
            transition(conn, origin, 'failed', error='Arrêt fictif.')
        retried_request = submit(client, route, {'rotation': 90}, 'variant-command-first')
        assert retried_request.status_code == 202 and retried_request.json()['id'] == origin
        assert retried_request.json()['state'] == 'failed'
        conflict = submit(client, route, {'rotation': 180}, 'variant-command-first')
        assert conflict.status_code == 409 and 'clé d’idempotence' in conflict.json()['detail']
        deliberate = submit(client, route, {'rotation': 90}, 'variant-command-second')
        assert deliberate.status_code == 202 and deliberate.json()['id'] != origin


def test_job_control_retry_replay_preserves_the_child_task(tmp_path, monkeypatch):
    store, copy, _ = assigned_copy(tmp_path)
    monkeypatch.setattr('atelier.check_routes.isolation_available', lambda: True)
    with browser(store) as client:
        first = submit(client, f'/copies/{copy}/checks/math', {'version': 1, 'left': '1', 'right': '1'},
                       'fictitious-math-check')
        assert first.status_code == 202, first.text
        original = first.json()['id']
        with store.transaction(write=True) as conn:
            transition(conn, original, 'failed', error='Arrêt fictif.')
        route = f'/jobs/{original}/control'
        repeat = lambda: submit(client, route, {'action': 'retry'}, 'first-retry-command')
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda _: repeat(), range(2)))
        assert all(item.is_success for item in responses)
        child = responses[0].json()['id']
        assert child != original and responses[1].json()['id'] == child
        with store.transaction(write=True) as conn:
            transition(conn, child, 'succeeded', result={'status': 'equivalent'})
        replay = repeat()
        assert replay.json()['id'] == child and replay.json()['state'] == 'succeeded'
        conflict = submit(client, route, {'action': 'retry', 'priority': 1}, 'first-retry-command')
        assert conflict.status_code == 409 and 'clé d’idempotence' in conflict.json()['detail']
    with store.transaction() as conn:
        assert conn.execute('SELECT count(*) FROM job').fetchone()[0] == 2


def test_qualification_replays_failed_local_records_without_reserving_again(tmp_path, monkeypatch):
    from atelier.jobs import budget, set_budget

    store, _, _ = assigned_copy(tmp_path)
    monkeypatch.setattr('atelier.operations.connected_identity', lambda *_: 'compte-de-recette-fictif')
    with store.transaction(write=True) as conn:
        set_budget(conn, '1')
    data = {'provider': 'chatgpt', 'model': 'modele-fictif', 'estimate': '0.20'}
    route = '/providers/qualify'
    with browser(store) as client:
        first = submit(client, route, data, 'qualification-fictive-1')
        assert first.status_code == 202, first.text
        identifiers = [job['id'] for job in first.json()['jobs']]
        assert len(identifiers) == 2
        with store.transaction(write=True) as conn:
            for identifier in identifiers:
                transition(conn, identifier, 'failed', error='Arrêt avant tout appel fictif.')
        repeat = submit(client, route, data, 'qualification-fictive-1')
        assert [job['id'] for job in repeat.json()['jobs']] == identifiers
        assert all(job['state'] == 'failed' for job in repeat.json()['jobs'])
        assert submit(client, route, {**data, 'model': 'autre'}, 'qualification-fictive-1').status_code == 409
        monkeypatch.setattr('atelier.operations.connected_identity', lambda *_: pytest.fail('Le replay a visé un fournisseur.'))
        assert submit(client, route, data, 'qualification-fictive-1').status_code == 202
    with store.transaction() as conn:
        assert budget(conn)['reserved'] == budget(conn)['used'] == '0'
        assert conn.execute('SELECT count(*) FROM job').fetchone()[0] == 2
