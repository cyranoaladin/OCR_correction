from test_audit_pedagogie import copy_from_image, patch_copy, printed
from test_receipts import browser


def test_complete_copy_can_record_absence_for_unanswered_criterion_in_same_question(tmp_path):
    store, copy_id, page_id = copy_from_image(tmp_path, printed('Dérivée : 2x'), rubric=[
        {'id': 'C1', 'question': 'Q1', 'label': 'Dérivée', 'max': '1'},
        {'id': 'C2', 'question': 'Q1', 'label': 'Signe de la dérivée', 'max': '1'},
    ])
    path = f'/api/v1/copies/{copy_id}'
    region = {'id': 'R1', 'page_id': page_id, 'box': [.1, .1, .5, .15], 'question': 'Q1',
              'text': 'Dérivée : 2x', 'criterion_ids': ['C1'], 'validated': True}
    with browser(store) as client:
        first = patch_copy(client, path, {'version': 1, 'regions': [region]})
        result = client.post(path + '/decisions', json={
            'version': first['version'], 'criterion_id': 'C2', 'points': '0',
            'region_id': None, 'motive': 'Pages complètes et réponse au signe absente.',
        })
        assert result.status_code == 200, result.text
        assert result.json()['copy']['decisions']['C2']['points'] == '0'
        version = result.json()['copy']['version']
        denied = client.post(path + '/decisions', json={
            'version': version, 'criterion_id': 'C1', 'points': '0',
            'region_id': None, 'motive': 'Pages complètes, présence de réponse contestée.',
        })
        assert denied.status_code == 422, denied.text
        assert client.get(path).json()['copy']['version'] == version
