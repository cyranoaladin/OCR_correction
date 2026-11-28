from io import BytesIO

from reportlab.pdfgen.canvas import Canvas

from atelier.jobs import claim
from atelier.store import load, one
from atelier.worker import process
from test_assembly import fixture, live, patch, placed, point, region
from test_receipts import browser


def scan_bytes(label):
    output = BytesIO()
    pdf = Canvas(output)
    pdf.drawString(72, 740, label)
    pdf.save()
    return output.getvalue()


def import_scan(client, store, assessment, label):
    uploaded = client.post(f'/api/v1/assessments/{assessment}/upload',
                           files={'file': (f'{label}.pdf', scan_bytes(label), 'application/pdf')})
    assert uploaded.status_code == 202, uploaded.text
    with store.transaction(write=True) as conn:
        job = claim(conn)
    assert job['id'] == uploaded.json()['id']
    process(store, job)
    result = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert result['state'] == 'succeeded', result
    return job['id'], result['result']['page_ids'][0]


def test_rescan_replaces_at_the_same_position_and_keeps_historical_evidence(tmp_path):
    store, aid, (copy_id, _), (old, neighbor, untracked), _ = fixture(tmp_path)
    copy_url = f'/api/v1/copies/{copy_id}'
    request_url = f'{copy_url}/pages/{old}/nouveau-scan'
    with browser(store) as client:
        before = live(client, copy_id)['copy']
        assembly = client.post(f'/api/v1/assessments/{aid}/assembly', json={'placements': [{
            'copy_id': copy_id, 'version': before['version'],
            'pages': [{**placed(old, 'continuation', 1), 'note': 'Recto contrôlé'}, placed(neighbor, 'annex', 2)],
        }]})
        assert assembly.status_code == 200, assembly.text
        patch(client, copy_id, complete=True, regions=[region('old', old, 'Q1'), region('neighbor', neighbor, 'Q2')])
        assert point(client, copy_id, 'A', 'old').is_success
        assert point(client, copy_id, 'B', 'neighbor').is_success
        version = live(client, copy_id)['copy']['version']
        final = client.post(copy_url + '/finalize', json={'version': version})
        assert final.is_success, final.text
        snapshot_url = f'{copy_url}/export?snapshot={final.json()["id"]}'
        assert client.get(snapshot_url).content.startswith(b'%PDF')
        historical_snapshot = final.json()
        before = live(client, copy_id)
        old_images = {page['id']: client.get(f'/api/v1/pages/{page["id"]}/image').content for page in before['pages']}

        requested = client.post(request_url, json={'version': before['copy']['version'], 'reason': 'Coin plié'})
        assert requested.is_success, requested.text
        current = requested.json()['copy']
        request = current['rescan_requests'][0]
        action = f'{request_url}/{request["version"]}'
        candidates_url = action + '/candidats'
        empty = client.get(candidates_url)
        assert empty.status_code == 200, empty.text
        assert empty.json() == {'pages': []}
        assert request['status'] == 'open' and request['date']
        assert current['final_id'] == before['copy']['final_id']
        assert client.post(request_url, json={'version': current['version'], 'reason': 'Autre demande'}).status_code == 409

        other = client.post('/api/v1/assessments', json={
            'group_id': before['assessment']['group_id'], 'title': 'Autre destination', 'date': '2026-11-22',
            'profile': before['assessment']['profile'],
        })
        assert other.is_success, other.text
        _, elsewhere = import_scan(client, store, other.json()['id'], 'Autre evaluation')
        job, replacement = import_scan(client, store, aid, 'Rescan coin deplie')
        candidates = client.get(candidates_url).json()['pages']
        assert [page['id'] for page in candidates] == [replacement]
        assert candidates[0]['import_job_id'] == job
        resolve_url = action + '/resoudre'
        values = {'version': current['version'], 'replacement_page_id': replacement,
                  'replacement_digest': candidates[0]['digest'], 'reason': 'Numéro et pagination vérifiés'}
        for change, status in [({'version': current['version'] - 1}, 409), ({'reason': ' '}, 422),
                               ({'replacement_page_id': elsewhere}, 409), ({'replacement_page_id': neighbor}, 409),
                               ({'replacement_page_id': untracked}, 409), ({'replacement_digest': '0' * 64}, 409)]:
            rejected = client.post(resolve_url, json={**values, **change})
            assert rejected.status_code == status, rejected.text
            assert live(client, copy_id)['copy']['version'] == current['version']

        closed = client.post(resolve_url, json=values)
        assert closed.is_success, closed.text
        after = closed.json()
        assert [page['id'] for page in after['pages']] == [replacement, neighbor]
        assert after['pages'][0]['role'] == 'continuation' and after['pages'][0]['printed_number'] == 1
        assert after['pages'][0]['note'] == 'Recto contrôlé' and after['pages'][1] == before['pages'][1]
        assert after['copy']['regions'] == [before['copy']['regions'][1]]
        assert after['copy']['decisions']['A']['status'] == 'a_revoir'
        assert after['copy']['decisions']['B'] == before['copy']['decisions']['B']
        assert after['copy']['final_id'] is None and not after['copy']['complete']
        closed_request = after['copy']['rescan_requests'][0]
        assert closed_request['status'] == 'resolved' and closed_request['reason'] == 'Coin plié'
        resolution = closed_request['resolution']
        assert resolution['replacement_page_id'] == replacement and resolution['import_job_id'] == job
        assert resolution['old_digest'] == before['pages'][0]['digest']
        assert resolution['replacement_digest'] == candidates[0]['digest']
        assert resolution['reason'] == values['reason'] and resolution['date'] and resolution['author']
        assert resolution['version'] == after['copy']['version']
        assert client.post(resolve_url, json={**values, 'version': after['copy']['version']}).status_code == 409
        assert client.get(candidates_url).status_code == 409
        historical = client.get(f'{copy_url}/history/{request["version"]}').json()['data']
        assert historical['pages'] == before['pages'] and historical['rescan_requests'][0]['status'] == 'open'
        for page_id, raw in old_images.items():
            assert client.get(f'/api/v1/pages/{page_id}/image').content == raw
        assert client.get(snapshot_url).content.startswith(b'%PDF')
        with store.transaction() as conn:
            saved = one(conn, 'SELECT data FROM snapshot WHERE id=? AND copy_id=?',
                        (historical_snapshot['id'], copy_id))
            assert load(saved['data']) == historical_snapshot
            assert conn.execute('SELECT COUNT(*) FROM job WHERE provider IS NOT NULL').fetchone()[0] == 0
