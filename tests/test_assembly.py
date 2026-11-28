from atelier.assessment_routes import update_rubric
from atelier.copies import CopyInput, create_copy, get_assessment, page_records
from atelier.grading import RubricInput
from atelier.store import all_rows, dump, one

from test_assisted_workflow import assigned_copy
from test_receipts import browser


def fixture(tmp_path, both=False):
    store, first, first_page = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        aid = one(conn, 'SELECT assessment_id FROM submission WHERE id=?', (first,))['assessment_id']
        assessment = get_assessment(conn, aid)
        update_rubric(conn, aid, RubricInput(version=assessment['version'], rubric=[
            {'id': 'A', 'question': 'Q1', 'label': 'Méthode', 'max': '1'},
            {'id': 'B', 'question': 'Q2', 'label': 'Conclusion', 'max': '1'},
        ]))
        pages = [page['id'] for page in all_rows(conn, 'SELECT id FROM source_page ORDER BY number')]
        assert pages[0] == first_page
        students = []
        for identifier, attendance in [('002', 'not_imported'), ('003', 'absent')]:
            item = one(conn, 'INSERT INTO student(workspace_id,student_id,nom,prenom) VALUES (1,?, ?, ?) RETURNING id,student_id,nom,prenom',
                       (identifier, 'Fictif', identifier))
            conn.execute('INSERT INTO roster(assessment_id,student_id,identity,attendance) VALUES (?,?,?,?)',
                         (aid, item['id'], dump(item), attendance))
            students.append(item['id'])
        second = create_copy(conn, aid, CopyInput(page_ids=[pages[-1]], complete=True))['id'] if both else None
    return store, aid, (first, second), pages, students


def live(client, identifier):
    return client.get(f'/api/v1/copies/{identifier}').json()


def patch(client, identifier, **changes):
    response = client.patch(f'/api/v1/copies/{identifier}', json={'version': live(client, identifier)['copy']['version'], **changes})
    assert response.status_code == 200, response.text
    return response.json()


def region(identifier, page, question, continuation=None):
    return {'id': identifier, 'page_id': page, 'question': question, 'box': [0, 0, .8, .25],
            'text': f'Réponse {identifier}', 'validated': True, 'continuation': continuation}


def point(client, copy, criterion_id, region_id):
    return client.post(f'/api/v1/copies/{copy}/decisions',
                       json={'version': live(client, copy)['copy']['version'], 'criterion_id': criterion_id,
                             'points': '1' if region_id else '0', 'region_id': region_id, 'motive': 'Lecture contrôlée'})


def placed(page, role='answer', printed_number=None):
    return {'page_id': page, 'role': role, 'printed_number': printed_number}


def test_missing_page_continuation_and_absent_have_distinct_evidence(tmp_path):
    store, aid, (copy, _), pages, (_, absent) = fixture(tmp_path)
    with browser(store) as client:
        patch(client, copy, page_ids=pages, complete=True,
              regions=[region('d1', pages[1], 'Q2'), region('d2', pages[2], 'Q2', 'd1')])
        gaps = [{'kind': 'missing_page', 'label': 'Feuillet 1 attendu', 'questions': ['Q1']}]
        view = patch(client, copy, pagination_gaps=gaps)['copy']
        assert view['pagination_gaps'] == gaps
        assert not view['complete'] and view['score']['blocked'] == ['A']
        assert point(client, copy, 'A', None).status_code == 409
        assert point(client, copy, 'B', 'd2').status_code == 200
        view = live(client, copy)['copy']
        assert view['score']['grade'] is None and view['score']['total'] == '1'
        assert client.patch(f'/api/v1/copies/{copy}', json={'version': view['version'], 'complete': True}).status_code == 409
        roster = client.get(f'/api/v1/assessments/{aid}').json()['roster']
        assert next(item for item in roster if item['id'] == absent)['attendance'] == 'absent'
        assert client.get(f'/api/v1/assessments/{aid}/report').json()['count'] == 0
        view = patch(client, copy, pagination_gaps=[], complete=True)['copy']
        assert not view['score']['blocked']
        assert point(client, copy, 'A', None).status_code == 200


def test_page_transfer_checks_both_versions_and_preserves_only_literal_evidence(tmp_path):
    store, aid, (source, target), (first, middle, last), _ = fixture(tmp_path, both=True)
    with browser(store) as client:
        patch(client, source, page_ids=[first, middle], complete=True,
              regions=[region('r1', first, 'Q1'), region('r2', middle, 'Q2')])
        patch(client, target, regions=[region('r2', last, 'Q2')])
        assert point(client, source, 'A', 'r1').status_code == 200
        assert point(client, source, 'B', 'r2').status_code == 200
        assert point(client, target, 'B', 'r2').status_code == 200
        entry = live(client, source)['copy']
        assert client.post(f'/api/v1/copies/{source}/finalize', json={'version': entry['version']}).status_code == 200
        s, t = live(client, source)['copy'], live(client, target)['copy']
        before = {page: client.get(f'/api/v1/pages/{page}/image').content for page in (first, middle, last)}
        endpoint = f'/api/v1/assessments/{aid}/assembly'
        draft = {'placements': [
            {'copy_id': source, 'version': s['version'], 'pages': [placed(first, printed_number=1)]},
            {'copy_id': target, 'version': t['version'] - 1, 'pages': [placed(last, 'answer', 1), placed(middle, 'continuation', 3)]},
        ]}
        assert client.post(endpoint, json=draft).status_code == 409
        assert live(client, source)['copy']['page_ids'] == [first, middle]
        draft['placements'][1]['version'] = t['version']
        result = client.post(endpoint, json=draft)
        assert result.status_code == 200, result.text
        moved = live(client, target)
        assert [p['id'] for p in moved['pages']] == [last, middle]
        assert moved['pages'][1]['role'] == 'continuation'
        assert moved['copy']['pagination_warnings'] == ['Numéro non rencontré sur les pages présentes : 2.']
        assert {r['text'] for r in moved['copy']['regions']} == {'Réponse r2'}
        assert {r['page_id'] for r in moved['copy']['regions']} == {middle, last}
        assert len({r['id'] for r in moved['copy']['regions']}) == 2
        assert moved['copy']['decisions']['B']['status'] == 'a_revoir'
        remaining = live(client, source)['copy']
        assert remaining['decisions']['A']['status'] == 'evalue'
        assert remaining['decisions']['B']['status'] == 'a_revoir'
        assert remaining['final_id'] is None and not remaining['complete']
        for page, raw in before.items():
            assert client.get(f'/api/v1/pages/{page}/image').content == raw


def test_reassignment_rechecks_accommodations_without_new_reading(tmp_path):
    store, aid, (copy, _), pages, (second, _) = fixture(tmp_path)
    with browser(store) as client:
        patch(client, copy, regions=[region('r1', pages[0], 'Q1'), region('r2', pages[0], 'Q2')])
        assert point(client, copy, 'A', 'r1').status_code == 200
        assert point(client, copy, 'B', 'r2').status_code == 200
        before = live(client, copy)['copy']
        assert client.post(f'/api/v1/copies/{copy}/finalize', json={'version': before['version']}).status_code == 200
        route = f'/api/v1/assessments/{aid}/roster/{second}/conditions'
        rules = [{'criterion_id': 'B', 'instruction': 'Accepter une conclusion orale transcrite.'}]
        assert client.put(route, json={'version': 1, 'expected_variant': 'B', 'accommodations': rules}).status_code == 200
        assert client.patch(f'/api/v1/copies/{copy}', json={'version': live(client, copy)['copy']['version'],
                            'student_id': second}).status_code == 409
        assert client.put(route, json={'version': 2, 'expected_variant': 'A', 'accommodations': rules}).status_code == 200
        old_student = before['student_id']
        assert client.get(f'/api/v1/students/{old_student}/history').json()['history']
        after = patch(client, copy, student_id=second)['copy']
        assert after['attempt'] == before['attempt']
        assert after['accommodations'] == rules and after['regions'] == before['regions']
        assert after['page_ids'] == before['page_ids']
        assert after['decisions']['A']['status'] == 'evalue'
        assert after['decisions']['B']['status'] == 'a_revoir'
        assert not after['finalized'] and after['score']['grade'] is None
        assert client.get(f'/api/v1/copies/{copy}/export').status_code == 409
        assert not client.get(f'/api/v1/students/{old_student}/history').json()['history']
        assert client.get(f'/api/v1/assessments/{aid}/report').json()['count'] == 0
        assert point(client, copy, 'B', 'r2').status_code == 200
        final = client.post(f'/api/v1/copies/{copy}/finalize', json={'version': live(client, copy)['copy']['version']})
        assert final.status_code == 200 and final.json()['student']['id'] == second
        assert client.get(f'/api/v1/students/{second}/history').json()['history']
        with store.transaction() as conn:
            assert one(conn, 'SELECT count(*) as n FROM job')['n'] == 0


def test_exact_duplicate_requires_an_explicit_reason_and_keeps_the_source(tmp_path):
    from atelier.documents import prepare_upload
    from atelier.worker import apply_import
    from test_workflow import multi_pdf

    store, aid, (source, _), (first, *_), _ = fixture(tmp_path)
    imported = prepare_upload('autre-lot.pdf', multi_pdf() + b'\n% second conteneur\n', store.blobs)
    with store.transaction(write=True) as conn:
        clone = apply_import(conn, aid, imported, 'scan')['page_ids'][0]
    with browser(store) as client:
        listing = client.get(f'/api/v1/assessments/{aid}').json()['pages']
        assert {page['id'] for page in listing if page['duplicate']} >= {first, clone}
        route = f'/api/v1/assessments/{aid}/copies'
        assert client.post(route, json={'page_ids': [clone]}).status_code == 409
        accepted = client.post(route, json={'page_ids': [clone], 'duplicate_reason': 'Double signalé et vérifié.'})
        assert accepted.status_code == 200, accepted.text
        assert live(client, source)['copy']['page_ids'] == [first]
    with store.transaction() as conn:
        row = one(conn, "SELECT data FROM audit WHERE kind='conservation de doublon'")
        assert 'Double signalé et vérifié.' in row['data']


def test_atomic_split_and_merge_maintain_roles_and_do_not_invent_missing_pages(tmp_path):
    store, aid, (copy, _), pages, _ = fixture(tmp_path)
    with browser(store) as client:
        patch(client, copy, page_ids=pages, complete=True)
        entry = live(client, copy)['copy']
        endpoint = f'/api/v1/assessments/{aid}/assembly'
        response = client.post(endpoint, json={'placements': [
            {'copy_id': copy, 'version': entry['version'], 'pages': [placed(pages[0])]},
            {'pages': [placed(pages[1], 'continuation'), placed(pages[2], 'annex')]},
        ]})
        assert response.status_code == 200, response.text
        first, second = response.json()['copies']
        assert first['page_ids'] == pages[:1] and second['page_ids'] == pages[1:]
        assert not first['complete'] and not second['complete']
        assert not first['pagination_gaps'] and not second['pagination_gaps']
        assert [page['role'] for page in live(client, second['id'])['pages']] == ['continuation', 'annex']
        response = client.post(endpoint, json={'placements': [
            {'copy_id': first['id'], 'version': first['version'], 'pages': [
                placed(pages[0]), placed(pages[1], 'continuation'), placed(pages[2], 'annex')]},
            {'copy_id': second['id'], 'version': second['version'], 'pages': []},
        ]})
        assert response.status_code == 200, response.text
        first, second = response.json()['copies']
        assert first['page_ids'] == pages and second['page_ids'] == []
        assert [page['role'] for page in live(client, first['id'])['pages']] == ['answer', 'continuation', 'annex']
