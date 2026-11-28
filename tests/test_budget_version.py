from concurrent.futures import ThreadPoolExecutor

from atelier import provider_siwc
from atelier.provider_storage import load_record, save_record
from test_assisted_workflow import assigned_copy
from test_receipts import browser


def test_budget_version_is_required_and_persisted_with_a_single_concurrent_winner(tmp_path, monkeypatch):
    store, _, _ = assigned_copy(tmp_path)
    monkeypatch.setattr('atelier.operations.provider_status', lambda _: {
        'openai': {'configured': False}, 'chatgpt': {'configured': False, 'active_account': None},
    })
    with store.transaction(write=True) as conn:
        conn.execute("UPDATE settings SET value='1250000' WHERE key='budget'")
    with browser(store) as client:
        current = client.get('/api/v1/providers').json()['budget']
        assert current['limit'] == '1.25' and current['version'] == 1
        assert client.put('/api/v1/budget', json={'limit': '9'}).status_code == 422
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda limit: client.put('/api/v1/budget', json={
                'limit': limit, 'version': current['version'],
            }), ['2.25', '3.50']))
        assert sorted(response.status_code for response in responses) == [200, 409]
        saved = next(response.json() for response in responses if response.is_success)
        rejected = next(response.json()['detail'] for response in responses if not response.is_success)
        assert saved['version'] == rejected['current_version'] == 2
        assert 'plafond' in rejected['message'].lower()
        assert saved['reserved'] == saved['used'] == '0'
    with browser(store) as later:
        assert later.get('/api/v1/providers').json()['budget']['limit'] == saved['limit']
        same = later.put('/api/v1/budget', json={'version': 2, 'limit': saved['limit']})
        assert same.status_code == 200 and same.json()['version'] == 2
        assert later.put('/api/v1/budget', json={'version': 1, 'limit': '99'}).status_code == 409
        reset = later.put('/api/v1/budget', json={'version': 2, 'limit': '0'})
        assert reset.status_code == 200 and reset.json()['version'] == 3 and reset.json()['limit'] == '0'


def test_reselecting_same_usable_account_preserves_generation_without_touching_credentials(tmp_path, monkeypatch):
    save_record(tmp_path, provider_siwc.INDEX, {'accounts': ['fixture-a', 'fixture-b'], 'active_account': 'fixture-a',
                                                'generation': 'generation-active'})
    monkeypatch.setattr(provider_siwc, '_account', lambda _, identifier: {'fictitious': identifier})
    monkeypatch.setattr(provider_siwc, '_session_usable', lambda account: bool(account))
    provider_siwc.select_account(tmp_path, 'fixture-a')
    assert load_record(tmp_path, provider_siwc.INDEX)['generation'] == 'generation-active'
    provider_siwc.select_account(tmp_path, 'fixture-b')
    changed = load_record(tmp_path, provider_siwc.INDEX)
    assert changed['generation'] != 'generation-active' and changed['active_account'] == 'fixture-b'
    provider_siwc.select_account(tmp_path, 'fixture-b')
    assert load_record(tmp_path, provider_siwc.INDEX) == changed
