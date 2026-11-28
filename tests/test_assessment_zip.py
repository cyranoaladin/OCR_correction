from concurrent.futures import ThreadPoolExecutor, TimeoutError
from io import BytesIO
import hashlib
import shutil
import subprocess
from threading import Event
import zipfile

import pytest

from atelier.documents import prepare_upload
from atelier.jobs import claim, control
from atelier.store import Store, load, one
from atelier.worker import apply_import, process
from test_privacy import final_copy, make_class, scans
from test_receipts import browser


@pytest.fixture
def evaluation(tmp_path, monkeypatch):
    monkeypatch.setenv('ATELIER_PURGE_REGISTRY', str(tmp_path / 'registre'))
    store = Store(tmp_path / 'donnees')
    store.init()
    assessment, first, neighbor = make_class(store)
    for student, literal in ((first, 'Première preuve fictive'), (neighbor, 'Seconde preuve fictive')):
        prepared = prepare_upload('scan-fictif.pdf', scans(literal), store.blobs)
        with store.transaction(write=True) as conn:
            page = apply_import(conn, assessment, prepared, 'scan')['page_ids'][0]
            final_copy(conn, assessment, student, page, literal)
    return store, assessment, first


def submit(client, assessment, version, key='assessment-zip-fictif'):
    return client.post(f'/api/v1/assessments/{assessment}/exports/zip', json={
        'version': version, 'separator': ';', 'decimal': ',',
    }, headers={'Idempotency-Key': key})


def work(store):
    with store.transaction(write=True) as conn:
        job = claim(conn)
    assert job is not None
    process(store, job)
    return job['id']


def current_version(client, assessment):
    return client.get(f'/api/v1/assessments/{assessment}').json()['assessment']['version']


def route(assessment, identifier):
    return f'/api/v1/assessments/{assessment}/exports/zip/{identifier}/download'


def test_zip_uses_one_local_job_and_same_bytes_as_legacy(evaluation):
    store, assessment, _ = evaluation
    with browser(store) as client:
        assert submit(client, assessment, 1).status_code == 403
        version = current_version(client, assessment)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: submit(client, assessment, version), range(2)))
        assert all(reply.status_code == 202 for reply in replies), [reply.text for reply in replies]
        first, second = [reply.json() for reply in replies]
        identifier = first['id']
        assert second['id'] == identifier and first['provider'] is None
        assert submit(client, assessment, version + 1).status_code == 409
        assert client.get(route(assessment, identifier)).status_code == 409
        assert work(store) == identifier
        ready = client.get(f'/api/v1/jobs/{identifier}').json()
        assert ready['state'] == 'succeeded' and ready['result']['copies'] == 2
        result = client.get(route(assessment, identifier))
        assert result.is_success, result.text
        assert result.headers['x-atelier-artifact-id'] == 'sha256:' + hashlib.sha256(result.content).hexdigest()
        direct = client.get(f'/api/v1/assessments/{assessment}/export?format=zip')
        assert direct.content == result.content
        with zipfile.ZipFile(BytesIO(result.content)) as archive:
            assert len(archive.namelist()) == 3 and 'releve.csv' in archive.namelist()
        partial = client.get(route(assessment, identifier), headers={'Range': 'bytes=0-3'})
        assert partial.status_code == 206 and partial.content == result.content[:4]
    with browser(store) as reopened:
        reopened.get('/api/v1/health')
        latest = reopened.get(f'/api/v1/assessments/{assessment}/exports/zip').json()
        assert latest['id'] == identifier and latest['result']['available'] is True
        assert reopened.get(route(assessment, identifier)).content == result.content
    with store.transaction() as conn:
        entry = load(one(conn, 'SELECT payload FROM job WHERE id=?', (identifier,))['payload'])
        assert 'snapshots' not in entry and 'student' not in entry


@pytest.mark.parametrize('action', ['pause', 'cancel'])
def test_zip_control_aborts_before_publication_and_pause_resumes(evaluation, monkeypatch, action):
    from atelier import assessment_zip

    store, assessment, _ = evaluation
    with browser(store) as client:
        job = submit(client, assessment, current_version(client, assessment)).json()['id']
        pdf = assessment_zip.snapshot_pdf
        calls = []

        def during_render(*args, **kwargs):
            calls.append(job)
            if len(calls) == 1:
                with store.transaction(write=True) as conn:
                    control(conn, job, action)
            return pdf(*args, **kwargs)

        monkeypatch.setattr(assessment_zip, 'snapshot_pdf', during_render)
        assert work(store) == job
        status = client.get(f'/api/v1/jobs/{job}').json()
        assert status['state'] == ('paused' if action == 'pause' else 'cancelled')
        assert client.get(route(assessment, job)).status_code == 409
        assert not list(assessment_zip.cache_directory(store).glob('*'))
        if action == 'pause':
            resumed = client.post(f'/api/v1/jobs/{job}/control', json={'action': 'resume'})
            assert resumed.json()['id'] == job
            assert work(store) == job
            assert client.get(route(assessment, job)).is_success


def purge(client, student):
    url = f'/api/v1/students/{student}/privacy'
    impact = client.get(url + '/impact').json()
    assert impact['deletion_available'], impact['blockers']
    erased = client.post(url + '/purge', json={'preview_token': impact['preview_token'], 'acknowledge_external': True})
    assert erased.is_success, erased.text


@pytest.mark.parametrize('when', ['ready', 'rendering'])
def test_purge_prevents_new_zip_download_and_physically_removes_managed_cache(evaluation, monkeypatch, when):
    from atelier import assessment_zip

    store, assessment, student = evaluation
    with browser(store) as client:
        identifier = submit(client, assessment, current_version(client, assessment)).json()['id']
        if when == 'rendering':
            pdf = assessment_zip.snapshot_pdf

            def purge_midway(*args, **kwargs):
                monkeypatch.setattr(assessment_zip, 'snapshot_pdf', pdf)
                original = pdf(*args, **kwargs)
                purge(client, student)
                return original

            monkeypatch.setattr(assessment_zip, 'snapshot_pdf', purge_midway)
        assert work(store) == identifier
        if when == 'ready':
            assert client.get(route(assessment, identifier)).is_success
            purge(client, student)
        expired = client.get(route(assessment, identifier))
        assert expired.status_code == 410, expired.text
        assert not list(assessment_zip.cache_directory(store).iterdir())
        replacement = submit(client, assessment, current_version(client, assessment), key='zip-after-purge')
        next_zip = replacement.json()['id']
        assert next_zip != identifier and work(store) == next_zip
        with zipfile.ZipFile(BytesIO(client.get(route(assessment, next_zip)).content)) as archive:
            assert len(archive.namelist()) == 2


def test_zip_open_and_purge_share_one_registry_boundary(evaluation, monkeypatch):
    from atelier import assessment_zip

    store, assessment, student = evaluation
    with browser(store) as client:
        identifier = submit(client, assessment, current_version(client, assessment)).json()['id']
        assert work(store) == identifier
        privacy = f'/api/v1/students/{student}/privacy'
        plan = client.get(privacy + '/impact').json()
        path = route(assessment, identifier)
        original = assessment_zip._open_ready
        opened, release, purging = Event(), Event(), Event()

        def hold_first_open(*args):
            result = original(*args)
            if not opened.is_set():
                opened.set()
                assert release.wait(5)
            return result

        def erase():
            purging.set()
            return client.post(privacy + '/purge', json={'preview_token': plan['preview_token'],
                               'acknowledge_external': True})

        monkeypatch.setattr(assessment_zip, '_open_ready', hold_first_open)
        with ThreadPoolExecutor(max_workers=2) as pool:
            downloading = pool.submit(client.get, path)
            assert opened.wait(5)
            erasing = pool.submit(erase)
            assert purging.wait(5)
            try:
                with pytest.raises(TimeoutError):
                    erasing.result(timeout=.15)
            finally:
                release.set()
            assert downloading.result(timeout=5).status_code == 200
            assert erasing.result(timeout=5).is_success
        assert client.get(path).status_code == 410
        assert not list(assessment_zip.cache_directory(store).iterdir())


def test_startup_removes_interrupted_stage_and_expired_ready_artifacts(evaluation):
    from atelier import assessment_zip

    store, assessment, _ = evaluation
    with browser(store) as client:
        identifier = submit(client, assessment, current_version(client, assessment)).json()['id']
        assert work(store) == identifier
        directory = assessment_zip.cache_directory(store)
        artifact = assessment_zip.artifact_path(store, identifier)
        assert artifact.stat().st_mode & 0o777 == 0o600
        abandoned = directory / f'.{identifier}-aabbccdd.part'
        abandoned.write_bytes(b'abandon fictif')
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE job SET result=json_set(result,'$.expires_at','2000-01-01T00:00:00+00:00') WHERE id=?",
                         (identifier,))
        assert client.get(route(assessment, identifier)).status_code == 410
        assessment_zip.maintain_assessment_zips(store, startup=True)
        assert not artifact.exists() and not abandoned.exists()
        repeated = submit(client, assessment, current_version(client, assessment))
        assert repeated.json()['id'] == identifier and repeated.json()['state'] == 'failed'


@pytest.mark.skipif(not (shutil.which('age') and shutil.which('age-keygen')), reason='age requis')
def test_restored_data_keeps_job_history_but_zip_is_not_restored_or_reopened(evaluation, tmp_path):
    from atelier import assessment_zip
    from atelier.backup import create_backup, restore_backup

    store, assessment, _ = evaluation
    with browser(store) as client:
        identifier = submit(client, assessment, current_version(client, assessment)).json()['id']
        assert work(store) == identifier
    identity = tmp_path / 'cle-fictive.agekey'
    subprocess.run(['age-keygen', '-o', str(identity)], capture_output=True, check=True)
    recipient = subprocess.check_output(['age-keygen', '-y', str(identity)], text=True).strip()
    archive = tmp_path / 'fictive.age'
    create_backup(store, recipient, archive)
    target = tmp_path / 'restauration'
    restore_backup(archive, identity, target)
    restored = Store(target)
    restored.init()
    assert not assessment_zip.artifact_path(restored, identifier).exists()
    copied = assessment_zip.cache_directory(restored, create=True) / f'{identifier}.zip'
    shutil.copy2(assessment_zip.artifact_path(store, identifier), copied)
    with browser(restored) as client:
        current_version(client, assessment)
        latest = client.get(f'/api/v1/assessments/{assessment}/exports/zip').json()
        assert latest['id'] == identifier and latest['result']['available'] is False
        assert client.get(route(assessment, identifier)).status_code == 410
    assessment_zip.maintain_assessment_zips(restored, startup=True)
    assert not copied.exists()


def test_old_zip_replay_and_status_become_unavailable_after_reopening_copy(evaluation):
    store, assessment, _ = evaluation
    with browser(store) as client:
        version = current_version(client, assessment)
        identifier = submit(client, assessment, version).json()['id']
        assert work(store) == identifier
        assert client.get(route(assessment, identifier)).is_success
        copy = client.get(f'/api/v1/assessments/{assessment}').json()['copies'][0]
        reopened = client.patch(f"/api/v1/copies/{copy['id']}", json={
            'version': copy['version'], 'feedback': 'Retouche fictive après préparation du ZIP.',
        })
        assert reopened.is_success and reopened.json()['copy']['final_id'] is None
        assert client.get(route(assessment, identifier)).status_code == 410
        latest = client.get(f'/api/v1/assessments/{assessment}/exports/zip').json()
        repeated = submit(client, assessment, version).json()
        assert latest['id'] == repeated['id'] == identifier
        assert latest['result']['available'] is repeated['result']['available'] is False
