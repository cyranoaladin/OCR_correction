from concurrent.futures import ThreadPoolExecutor
import hashlib
import shutil
import subprocess

import pytest

from atelier.copies import CopyInput, create_copy
from atelier.documents import prepare_upload
from atelier.jobs import control
from atelier.store import Store, load, one
from atelier.worker import apply_import
from test_assessment_zip import purge, work
from test_privacy import make_class, scans
from test_receipts import browser, signed_copy


@pytest.fixture
def copy_with_many_pages(tmp_path, monkeypatch):
    monkeypatch.setenv('ATELIER_PURGE_REGISTRY', str(tmp_path / 'registre'))
    store = Store(tmp_path / 'donnees')
    store.init()
    assessment, student, _ = make_class(store)
    source = scans(*(f'Page fictive differente {index}' for index in range(1, 13)))
    staged = prepare_upload('copie-fictive.pdf', source, store.blobs)
    with store.transaction(write=True) as conn:
        pages = apply_import(conn, assessment, staged, 'scan')['page_ids']
        copy = create_copy(conn, assessment, CopyInput(student_id=student, complete=True, page_ids=pages))['id']
    snapshot = signed_copy(store, copy, pages[0])
    return store, copy, student, snapshot['id'], len(pages)


def prefix(copy):
    return f'/api/v1/copies/{copy}/exports/pdf'


def download(client, copy, job):
    return client.get(f'{prefix(copy)}/{job}/download')


def version(client, copy):
    return client.get(f'/api/v1/copies/{copy}').json()['copy']['version']


def submit(client, copy, version, *, key='pdf-fictif-1234', **parameters):
    return client.post(prefix(copy), json={'version': version, **parameters}, headers={'Idempotency-Key': key})


def prepare(client, store, copy, version, **options):
    accepted = submit(client, copy, version, **options)
    assert accepted.status_code == 202, accepted.text
    identifier = accepted.json()['id']
    assert work(store) == identifier
    return identifier


def test_async_pdf_preserves_all_three_scopes_and_legacy_bytes(copy_with_many_pages):
    store, copy, _, snapshot, pages = copy_with_many_pages
    with browser(store) as client:
        assert submit(client, copy, 1).status_code == 403
        live_version = version(client, copy)
        with ThreadPoolExecutor(max_workers=2) as pool:
            simultaneous = list(pool.map(lambda _: submit(client, copy, live_version), range(2)))
        assert all(item.status_code == 202 for item in simultaneous), [item.text for item in simultaneous]
        first, second = [response.json() for response in simultaneous]
        identifier = first['id']
        assert second['id'] == identifier and first['provider'] is None
        assert submit(client, copy, live_version + 1).status_code == 409
        assert download(client, copy, identifier).status_code == 409
        assert work(store) == identifier
        current = client.get(prefix(copy)).json()
        assert current['result']['available'] and current['result']['pages'] == pages == 12
        annotated = download(client, copy, identifier)
        assert annotated.content.startswith(b'%PDF-')
        assert annotated.content == client.get(f'/api/v1/copies/{copy}/export?mode=annotated').content
        assert annotated.headers['x-atelier-artifact-id'] == f'sha256:{hashlib.sha256(annotated.content).hexdigest()}'

        dossier = prepare(client, store, copy, live_version, key='dossier-courant-fixture', mode='dossier', snapshot=snapshot)
        assert download(client, copy, dossier).content == client.get(f'/api/v1/copies/{copy}/export?mode=dossier&snapshot={snapshot}').content
        edited = client.patch(f'/api/v1/copies/{copy}', json={'version': live_version, 'feedback': 'Appréciation fictive reprise.'})
        assert edited.is_success and edited.json()['copy']['final_id'] is None
        open_version = edited.json()['copy']['version']
        assert download(client, copy, identifier).status_code == 410
        assert download(client, copy, dossier).status_code == 410
        historical = prepare(client, store, copy, open_version, key='historique-admissible', mode='dossier', snapshot=snapshot)
        assert download(client, copy, historical).content == client.get(f'/api/v1/copies/{copy}/export?mode=dossier&snapshot={snapshot}').content
        provisional = prepare(client, store, copy, open_version, key='brouillon-rapide', provisional=True)
        draft = download(client, copy, provisional)
        assert draft.content == client.get(f'/api/v1/copies/{copy}/export?provisional=true').content
        assert f'brouillon-{open_version}' in draft.headers['content-disposition']
        assert client.get(f'{prefix(copy)}?job_id={historical}').json()['result']['available']

    with browser(store) as reopened:
        version(reopened, copy)
        assert reopened.get(prefix(copy)).json()['id'] == provisional
        assert download(reopened, copy, historical).is_success
    with store.transaction() as conn:
        payload = load(one(conn, 'SELECT payload FROM job WHERE id=?', (provisional,))['payload'])
        assert 'student' not in payload and 'document' not in payload


@pytest.mark.parametrize('command', ['pause', 'cancel'])
def test_pdf_observes_control_between_scan_pages(copy_with_many_pages, monkeypatch, command):
    from atelier import assessment_zip, exports

    store, copy, _, _, pages = copy_with_many_pages
    with browser(store) as client:
        identifier = submit(client, copy, version(client, copy)).json()['id']
        draw = exports._scan_page
        visited = []

        def stop_at_first_scan(*args):
            visited.append(args[4])
            draw(*args)
            if len(visited) == 1:
                with store.transaction(write=True) as conn:
                    control(conn, identifier, command)

        monkeypatch.setattr(exports, '_scan_page', stop_at_first_scan)
        assert work(store) == identifier
        assert visited == [1]
        stopped = client.get(f'/api/v1/jobs/{identifier}').json()
        assert stopped['state'] == ('paused' if command == 'pause' else 'cancelled')
        assert download(client, copy, identifier).status_code == 409
        assert not list(assessment_zip.cache_directory(store).iterdir())
        if command == 'pause':
            resumed = client.post(f'/api/v1/jobs/{identifier}/control', json={'action': 'resume'})
            assert resumed.json()['id'] == identifier and work(store) == identifier
            assert download(client, copy, identifier).is_success and visited[1:] == list(range(1, pages + 1))


def test_purge_removes_pdf_from_cache_and_disallows_new_open(copy_with_many_pages):
    from atelier import assessment_zip

    store, copy, student, _, _ = copy_with_many_pages
    with browser(store) as client:
        live_version = version(client, copy)
        queued = submit(client, copy, live_version, key='annuler-avant-purge').json()['id']
        impact = client.get(f'/api/v1/students/{student}/privacy/impact').json()
        assert any(item['code'] == 'active_jobs' for item in impact['blockers'])
        cancelled = client.post(f'/api/v1/jobs/{queued}/control', json={'action': 'cancel'})
        assert cancelled.json()['state'] == 'cancelled'
        identifier = prepare(client, store, copy, live_version)
        assert download(client, copy, identifier).is_success
        assert list(assessment_zip.cache_directory(store).glob('*.pdf'))
        purge(client, student)
        assert download(client, copy, identifier).status_code == 404
        assert client.get(f'/api/v1/jobs/{identifier}').status_code == 404
        assert submit(client, copy, live_version).status_code == 410
        assert not list(assessment_zip.cache_directory(store).iterdir())


@pytest.mark.skipif(not (shutil.which('age') and shutil.which('age-keygen')), reason='age requis')
def test_restoration_does_not_reuse_pdf_cache(copy_with_many_pages, tmp_path):
    from atelier import assessment_zip
    from atelier.backup import create_backup, restore_backup

    store, copy, _, _, _ = copy_with_many_pages
    with browser(store) as client:
        identifier = prepare(client, store, copy, version(client, copy))
    original, = list(assessment_zip.cache_directory(store).glob('*.pdf'))
    secret = tmp_path / 'fictive.agekey'
    subprocess.run(['age-keygen', '-o', str(secret)], check=True, capture_output=True)
    recipient = subprocess.check_output(['age-keygen', '-y', str(secret)], text=True).strip()
    archive = tmp_path / 'restauration-fictive.age'
    create_backup(store, recipient, archive)
    target = tmp_path / 'restauration'
    restore_backup(archive, secret, target)
    restored = Store(target)
    restored.init()
    new_cache = assessment_zip.cache_directory(restored, create=True)
    assert not list(new_cache.iterdir())
    artifact = new_cache / original.name
    shutil.copy2(original, artifact)
    with browser(restored) as client:
        version(client, copy)
        assert download(client, copy, identifier).status_code == 410
        assert client.get(prefix(copy)).json()['result']['available'] is False
    assessment_zip.maintain_assessment_zips(restored, startup=True)
    assert not artifact.exists()
