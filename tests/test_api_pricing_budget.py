from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from fastapi import HTTPException

from atelier import worker
from atelier.jobs import budget, claim, control, enqueue, recover, set_budget
from atelier.providers import ProviderError, _inference_body, _usage
from atelier.store import Store, all_rows, load, one


MODEL = 'gpt-6-astra'
READ = {'page_ids': ['P1'], 'profile': 'maths', 'question_ids': ['Q1'], 'language': 'fr'}
USAGE = {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120,
         'input_tokens_details': {'cached_tokens': 20, 'cache_write_tokens': 30},
         'output_tokens_details': {'reasoning_tokens': 15}}


def test_prevol_pricing_uses_high_image_tokens_and_output_cap():
    from atelier.api_pricing import api_cost, api_quote

    quote = api_quote(MODEL, 'read', READ, [(2048, 2048)])
    assert quote['mode'] == 'Standard'
    assert quote['assumptions']['image_tokens'] == [3000]
    assert quote['assumptions']['max_output_tokens'] == 5000
    assert Decimal(quote['cost_usd']) > Decimal('0.25')
    assert quote['source'].startswith('https://developers.openai.com/')
    assert api_cost(quote, USAGE, reported_model=MODEL, service_tier='default') == '0.001895'
    assert api_cost(quote, USAGE, reported_model=MODEL, service_tier='priority') is None
    assert api_cost(quote, {**USAGE, 'input_tokens': 300000}, reported_model=MODEL,
                    service_tier='default') is None  # Grand total incohérent avec les sous-totaux
    assert api_cost(quote, {**USAGE, 'input_tokens': 300000, 'total_tokens': 300020},
                    reported_model=MODEL, service_tier='default') == '6.00129'
    assert api_quote('gpt-6.2-sol', 'grade', {})['cost_usd'] is not None
    assert api_quote('gpt-6.2-sol', 'read', READ, [(1200, 480)])['cost_usd'] is None
    assert api_quote('modele-sans-fiche', 'grade', {})['cost_usd'] is None


def test_transport_requests_standard_and_preserves_cache_counter():
    assert _inference_body('openai', MODEL, 'grade', {}, [])['service_tier'] == 'default'
    assert 'service_tier' not in _inference_body('chatgpt', MODEL, 'grade', {}, [])
    assert _usage(USAGE) == USAGE


def test_incomplete_cache_counters_do_not_create_a_computed_price():
    from atelier.api_pricing import api_cost, api_quote

    quote = api_quote(MODEL, 'grade', {})
    usage = _usage({**USAGE, 'input_tokens_details': {'cached_tokens': 20, 'cache_write_tokens': -1}})
    assert api_cost(quote, usage, reported_model=MODEL, service_tier='default') is None


def make_task(store, *, estimate='0.5', pricing=True):
    entry = {'plan': {}, 'single_send': True}
    if pricing:
        from atelier.api_pricing import api_quote
        entry['pricing'] = api_quote(MODEL, 'grade', {})
    with store.transaction(write=True) as conn:
        set_budget(conn, '1')
        task = enqueue(conn, 'grade', 1, entry, 'openai', MODEL, estimate)
        claim_task = claim(conn)
    return claim_task, task['id']


def stored(conn, identifier):
    job = one(conn, 'SELECT * FROM job WHERE id=?', (identifier,))
    receipts = [load(row['data']) for row in all_rows(conn, '''SELECT data FROM audit
                  WHERE kind='provider_attempt' AND entity=? ORDER BY id''', (identifier,))]
    return job, receipts


def test_refused_response_charges_reported_usage_and_keeps_receipt(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init()
    job, identifier = make_task(store)
    monkeypatch.setattr(worker, 'still_current', lambda *_: True)

    def refuse(_store, _job, _entry, before_send):
        assert before_send()
        err = ProviderError('refusal', 'Refus simulé', usage=USAGE)
        err.details.update(model=MODEL, service_tier='default')
        raise err

    monkeypatch.setattr(worker, 'run_inference', refuse)
    worker.process(store, job)
    with store.transaction() as conn:
        final, (receipt,) = stored(conn, identifier)
        assert final['state'] == 'failed'
        assert budget(conn)['used'] == '0.001895'
        assert budget(conn)['unknown'] == '0'
        assert budget(conn)['reserved'] == '0'
        assert receipt['consumption'] == USAGE
        assert receipt['calculated_cost_usd'] == '0.001895'
        assert receipt['billed_cost'] is None


def test_late_response_reconciles_once_without_applying(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init()
    job, identifier = make_task(store)
    monkeypatch.setattr(worker, 'still_current', lambda *_: True)
    monkeypatch.setattr(worker, 'apply_analysis', lambda *_: pytest.fail('Application tardive'))

    def late(_store, _job, _entry, before_send):
        assert before_send()
        with store.transaction(write=True) as conn:
            recover(conn, all_running=True)
            final, (receipt,) = stored(conn, identifier)
            assert final['state'] == 'outcome_unknown' and receipt['status'] == 'outcome_unknown'
            sealed = load(job['payload'])['pricing']
            assert receipt['cost_estimate'] == sealed['cost_usd']
            assert receipt['pricing_version'] == sealed['pricing_version']
            assert budget(conn)['used'] == budget(conn)['unknown'] == '0.5'
            with pytest.raises(HTTPException, match='nouvel aperçu'):
                control(conn, identifier, 'retry')
        return {'model': MODEL, 'service_tier': 'default', 'usage': USAGE, 'result': {}}

    monkeypatch.setattr(worker, 'run_inference', late)
    worker.process(store, job)
    worker.process(store, job)
    with store.transaction() as conn:
        final, (first, followup) = stored(conn, identifier)
        assert final['state'] == 'outcome_unknown' and first['status'] == 'outcome_unknown'
        assert followup['late'] and followup['calculated_cost_usd'] == '0.001895'
        assert load(final['usage']) == USAGE
        assert budget(conn)['used'] == '0.001895' and budget(conn)['unknown'] == '0'


def test_send_rechecks_all_reservations_after_claim(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init()
    job, identifier = make_task(store, estimate='0.4', pricing=False)
    monkeypatch.setattr(worker, 'still_current', lambda *_: True)
    with store.transaction(write=True) as conn:
        enqueue(conn, 'grade', 2, {}, 'openai', MODEL, '0.5')
        set_budget(conn, '0.8')

    def prepare(_store, _job, _entry, before_send):
        assert not before_send()
        return None

    monkeypatch.setattr(worker, 'run_inference', prepare)
    worker.process(store, job)
    with store.transaction(write=True) as conn:
        assert one(conn, 'SELECT sent,state FROM job WHERE id=?', (identifier,)) == {'sent': 0, 'state': 'paused'}
        assert control(conn, identifier, 'cancel')['state'] == 'cancelled'
        assert budget(conn)['used'] == '0' and budget(conn)['reserved'] == '0.5'


def test_reserve_below_priced_prevol_cannot_be_enqueued(tmp_path):
    from atelier.api_pricing import api_quote

    store = Store(tmp_path)
    store.init()
    with store.transaction(write=True) as conn:
        set_budget(conn, '1')
        quote = api_quote(MODEL, 'grade', {})
        with pytest.raises(HTTPException, match='montant prévu.*coût estimé'):
            enqueue(conn, 'grade', 1, {'pricing': quote}, 'openai', MODEL, '0.01')
        assert budget(conn)['reserved'] == '0'


def test_local_error_after_send_keeps_evidence_of_unknown_consumption(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init()
    job, identifier = make_task(store, pricing=False)
    monkeypatch.setattr(worker, 'still_current', lambda *_: True)

    def interrupted(_store, _job, _entry, before_send):
        assert before_send()
        raise ValueError('Interruption locale de lecture du retour simulé')

    monkeypatch.setattr(worker, 'run_inference', interrupted)
    worker.process(store, job)
    with store.transaction() as conn:
        final, (receipt,) = stored(conn, identifier)
        assert final['state'] == 'outcome_unknown'
        assert receipt['consumption_unknown'] and receipt['status'] == 'outcome_unknown'
        assert budget(conn)['used'] == budget(conn)['unknown'] == '0.5'


def test_concurrent_lots_do_not_both_reserve_all_available_budget(tmp_path):
    store = Store(tmp_path)
    store.init()
    with store.transaction(write=True) as conn:
        set_budget(conn, '1')
    start = Barrier(2)

    def reserve(target):
        start.wait(timeout=3)
        try:
            with store.transaction(write=True) as conn:
                enqueue(conn, 'grade', target, {}, 'openai', MODEL, '0.60')
            return 202
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(reserve, [1, 2])) == [202, 409]
    with store.transaction() as conn:
        assert budget(conn)['reserved'] == '0.6'
        assert budget(conn)['remaining'] == '0.4'


SOL = 'gpt-6.2-sol'
MIXED_USAGE = {
    'input_tokens': 12_000, 'output_tokens': 400, 'total_tokens': 12_400,
    'input_tokens_details': {
        'cached_tokens': 4_000, 'cache_write_tokens': 7_000,
        'cache_write_tokens_details': {'ttl_30m_tokens': 3_000, 'ttl_12h_tokens': 4_000},
    },
    'output_tokens_details': {'reasoning_tokens': 100},
}


def sol_cost(usage, *, model=SOL, tier='default'):
    from atelier.api_pricing import api_cost, api_quote

    return api_cost(api_quote(SOL, 'grade', {}), _usage(usage), reported_model=model, service_tier=tier)


def test_sealed_quote_and_short_or_long_cache_writes():
    from atelier.api_pricing import api_cost, api_quote

    quote = api_quote(SOL, 'grade', {})
    assert quote['pricing_version']
    assert Decimal(quote['rates_usd_per_million']['cache_write_12h']) == Decimal('5')
    assert _usage(MIXED_USAGE) == MIXED_USAGE
    assert Decimal(sol_cost(MIXED_USAGE)) == Decimal('0.033900')
    # Une ancienne grille ne contient que le tarif 30 minutes scellé.
    old_quote = {key: value for key, value in quote.items() if key != 'pricing_version'}
    old_quote['rates_usd_per_million'] = {'input': '2', 'cached_input': '0.10', 'cache_write': '2.50', 'output': '10'}
    assert api_cost(old_quote, MIXED_USAGE, reported_model=SOL, service_tier='default') is None
    assert api_cost(old_quote, USAGE, reported_model=SOL, service_tier='default') == '0.000377'


@pytest.mark.parametrize('updates', [
    {'total_tokens': -1}, {'total_tokens': False},
    {'output_tokens_details': {'reasoning_tokens': -1}},
    {'output_tokens_details': {'reasoning_tokens': 401}},
    {'input_tokens_details': {'cached_tokens': 0}}, {'input_tokens_details': {'cache_write_tokens': 0}},
    {'input_tokens_details': {'cached_tokens': 6_000, 'cache_write_tokens': 7_000}},
    *[{'input_tokens_details': {**MIXED_USAGE['input_tokens_details'], 'cache_write_tokens_details': split}}
      for split in ({'ttl_30m_tokens': 7_000}, {'ttl_30m_tokens': True, 'ttl_12h_tokens': 6_999},
                    {'ttl_30m_tokens': 3_001, 'ttl_12h_tokens': 4_000}, None)],
])
def test_incomplete_or_inconsistent_reported_usage_remains_unpriced(updates):
    assert sol_cost({**MIXED_USAGE, **updates}) is None


def test_zero_absent_and_reported_model_or_tier():
    zero = {'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0,
            'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 0},
            'output_tokens_details': {'reasoning_tokens': 0}}
    assert sol_cost(zero) == '0'
    assert sol_cost(None) is None
    assert sol_cost(MIXED_USAGE, model='gpt-6.2-astra') is None
    assert sol_cost(MIXED_USAGE, tier='priority') is None
    # Le total de sortie suffit. La décomposition de raisonnement reste inconnue.
    no_reasoning = {key: value for key, value in MIXED_USAGE.items() if key != 'output_tokens_details'}
    assert 'output_tokens_details' not in _usage(no_reasoning)
    assert Decimal(sol_cost(no_reasoning)) == Decimal('0.033900')


@pytest.mark.parametrize(('inputs', 'expected'), [(272_000, '0.553900'), (272_001, '1.105804')])
def test_long_context_applies_to_full_request_including_write_lifetimes(inputs, expected):
    usage = {**MIXED_USAGE, 'input_tokens': inputs, 'total_tokens': inputs + 400}
    assert Decimal(sol_cost(usage)) == Decimal(expected)


def test_legacy_quote_without_output_cap_uses_reported_totals():
    from atelier.api_pricing import api_cost, api_quote

    historical = api_quote(SOL, 'grade', {})
    historical['assumptions'].pop('max_output_tokens')
    usage = {**MIXED_USAGE, 'output_tokens': 5001, 'total_tokens': 17_001}
    assert api_cost(historical, usage, reported_model=SOL, service_tier='default') == '0.07991'


@pytest.mark.parametrize(('outgoing', 'expected_cost'), [(400, '0.0339'), (5000, '0.0799'), (5001, None)])
def test_http_refusal_with_cache_breakdown_reconciles_reserved_budget(tmp_path, monkeypatch, outgoing, expected_cost):
    import httpx
    from atelier import providers
    from atelier.api_pricing import api_quote

    store = Store(tmp_path)
    store.init()
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-project-key')
    quote = api_quote(SOL, 'grade', {})
    assert quote['assumptions']['max_output_tokens'] == 5000
    usage = {**MIXED_USAGE, 'output_tokens': outgoing, 'total_tokens': 12_000 + outgoing}
    entry = {'identity': providers.provider_identity(store.config, 'openai'),
             'plan': {'payload': {}, 'images': []}, 'single_send': True, 'pricing': quote}
    with store.transaction(write=True) as conn:
        set_budget(conn, '1')
        identifier = enqueue(conn, 'grade', 1, entry, 'openai', SOL, '0.5')['id']
        job = claim(conn)
    monkeypatch.setattr(worker, 'still_current', lambda *_: True)
    sends = []

    def refusal(request):
        sends.append((request.method, request.url.path))
        return httpx.Response(200, json={
            'id': 'resp_fictif', 'model': SOL, 'service_tier': 'default', 'status': 'completed',
            'usage': usage, 'output': [{'type': 'message', 'content': [{'type': 'refusal'}]}],
        })

    monkeypatch.setattr(providers, '_http_client', lambda: httpx.Client(transport=httpx.MockTransport(refusal)))
    worker.process(store, job)
    with store.transaction() as conn:
        final, (receipt,) = stored(conn, identifier)
        assert sends == [('POST', '/v1/responses')]
        assert final['state'] == 'failed' and receipt['status'] == 'refusal'
        assert receipt['consumption'] == usage
        assert receipt['cost_estimate'] == quote['cost_usd']
        assert receipt['pricing_version'] == quote['pricing_version']
        assert receipt['local_reserved_estimate'] == '0.5'
        assert receipt['calculated_cost_usd'] == expected_cost
        assert receipt['billed_cost'] is None and receipt['business_validation'] == 'non appliquée'
        figures = budget(conn)
        assert figures['reserved'] == '0'
        assert figures['used'] == (expected_cost if expected_cost is not None else '0.5')
        assert figures['unknown'] == ('0' if expected_cost is not None else '0.5')
