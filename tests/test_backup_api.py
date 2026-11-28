from concurrent.futures import ThreadPoolExecutor
import hashlib
import shutil
import subprocess

import pytest

from atelier import backup, archive_retention
from atelier.backup_tasks import recover_backup_tasks
from atelier.copies import current
from atelier.purge_registry import RegistryError
from atelier.jobs import claim, recover
from atelier.store import Store, load, one
from atelier.worker import process
from test_assisted_workflow import assigned_copy
from test_receipts import browser, signed_copy
from test_rescan import scan_bytes

pytestmark = pytest.mark.skipif(not (shutil.which('age') and shutil.which('age-keygen')), reason='age requis')


@pytest.fixture
def installation(tmp_path, monkeypatch):
    archives, keys, targets = [tmp_path / name for name in ('archives', 'keys', 'targets')]
    for folder in (archives, keys, targets):
        folder.mkdir(mode=0o700)
    monkeypatch.setenv('ATELIER_BACKUPS', str(archives))
    monkeypatch.setenv('ATELIER_BACKUP_IDENTITIES', str(keys))
    monkeypatch.setenv('ATELIER_RESTORE_ROOT', str(targets))
    monkeypatch.setenv('ATELIER_PURGE_REGISTRY', str(tmp_path / 'registry'))
    identity = keys / 'carnet.agekey'
    subprocess.run(['age-keygen', '-o', str(identity)], check=True, capture_output=True)
    recipient = subprocess.check_output(['age-keygen', '-y', str(identity)], text=True).strip()
    store, copy, page = assigned_copy(tmp_path / 'active', raw=scan_bytes('Copie fictive isolee'))
    signed_copy(store, copy, page)
    return store, copy, archives, targets, identity, recipient


def accept(client, url, payload, key):
    return client.post('/api/v1' + url, json=payload, headers={'Idempotency-Key': key})


def work(store):
    with store.transaction(write=True) as conn:
        job = claim(conn)
    assert job is not None
    process(store, job)
    return job['id']


def status(client, job):
    return client.get(f'/api/v1/jobs/{job}').json()


def test_archive_create_and_restore_are_durable_idempotent_and_isolated(installation):
    store, copy, archives, targets, identity, recipient = installation
    payload = {'recipient': recipient}
    with browser(store) as client:
        assert accept(client, '/backups', payload, 'save-copy-1234').status_code == 403
        client.get('/api/v1/health')
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = list(pool.map(lambda _: accept(client, '/backups', payload, 'save-copy-1234'), range(2)))
        assert all(response.status_code == 202 for response in calls), [item.text for item in calls]
        ids = {response.json()['id'] for response in calls}
        assert len(ids) == 1
        archive_job = ids.pop()
        assert accept(client, '/backups/restores', {'archive': 'a.age', 'identity': identity.name,
                      'target': 'restored-copy'}, 'save-copy-1234').status_code == 409
        assert work(store) == archive_job
        saved = status(client, archive_job)
        assert saved['state'] == 'succeeded' and saved['provider'] is None
        filename = saved['result']['archive']
        assert filename.endswith('.age') and len(list(archives.glob('*.age'))) == 1
        assert (archives / filename).stat().st_mode & 0o777 == 0o600
        digest = hashlib.sha256((archives / filename).read_bytes()).hexdigest()
        assert filename in [item['name'] for item in client.get('/api/v1/backups').json()['archives']]
        restored = accept(client, '/backups/restores', {'archive': filename, 'identity': identity.name,
                          'target': 'restored-copy'}, 'restore-copy-1234')
        assert restored.status_code == 202, restored.text
        restore_job = restored.json()['id']
        assert work(store) == restore_job
        completed = status(client, restore_job)
        assert completed['state'] == 'succeeded', completed
        assert completed['result']['restoration'] == 'restored-copy' and completed['result']['isolated'] is True
        assert (targets / 'restored-copy').stat().st_mode & 0o777 == 0o700
        restored_store = Store(targets / 'restored-copy')
        with store.transaction() as before, restored_store.transaction() as after:
            assert current(before, copy) == current(after, copy)
        assert not list(restored_store.config.iterdir())
        assert hashlib.sha256((archives / filename).read_bytes()).hexdigest() == digest
        assert identity.read_text().splitlines()[-1] not in str(saved) + str(completed)
    with browser(store) as new_session:
        new_session.get('/api/v1/health')
        assert accept(new_session, '/backups', payload, 'save-copy-1234').json()['id'] == archive_job
        assert status(new_session, archive_job)['result']['archive'] == filename
        reissue = accept(new_session, '/backups/restores', {'archive': filename, 'identity': identity.name,
                         'target': 'restored-copy'}, 'restore-copy-1234')
        assert reissue.json()['id'] == restore_job
    assert len(list(archives.glob('*.age'))) == 1
    assert len(list(targets.iterdir())) == 1


def test_invalid_paths_files_and_engine_failure_keep_active_copy(tmp_path, installation):
    store, copy, archives, targets, identity, recipient = installation
    (targets / 'exists').mkdir(mode=0o700)
    invalid = archives / 'corrupt.age'
    invalid.write_bytes(b'not an age archive')
    invalid.chmod(0o600)
    (archives / 'linked.age').symlink_to(invalid)
    with browser(store) as client:
        client.get('/api/v1/health')
        body = {'archive': 'corrupt.age', 'identity': identity.name, 'target': 'restored'}
        before = client.get(f'/api/v1/copies/{copy}').json()
        for edit, expected in [({'target': '../active'}, 422), ({'archive': '/etc/passwd'}, 422),
                               ({'identity': '../keys/carnet.agekey'}, 422), ({'target': 'exists'}, 409),
                               ({'archive': 'linked.age'}, 409)]:
            reply = accept(client, '/backups/restores', {**body, **edit}, f'bound-{str(edit)}'.encode().hex()[:100])
            assert reply.status_code == expected, reply.text
        identity.chmod(0o644)
        assert accept(client, '/backups/restores', body, 'restore-perms-01').status_code == 409
        identity.chmod(0o600)
        reply = accept(client, '/backups/restores', body, 'restore-invalid-01')
        assert reply.status_code == 202, reply.text
        job = reply.json()['id']
        assert work(store) == job
        assert status(client, job)['state'] == 'failed'
        assert not (targets / 'restored').exists()
        assert client.get(f'/api/v1/copies/{copy}').json() == before


def test_retry_recovers_published_archive_and_restart_recovers_restoration(installation, monkeypatch):
    store, copy, archives, targets, identity, recipient = installation
    register = archive_retention.record_archive

    def fail_catalog(*_):
        raise RegistryError('Erreur d’index temporaire injectée.')

    with browser(store) as client:
        client.get('/api/v1/health')
        submitted = accept(client, '/backups', {'recipient': recipient}, 'post-archive-987')
        identifier = submitted.json()['id']
        monkeypatch.setattr(archive_retention, 'record_archive', fail_catalog)
        assert work(store) == identifier
        failed = status(client, identifier)
        assert failed['state'] == 'failed' and 'index temporaire' in failed['error']
        [artifact] = list(archives.glob('*.age'))
        raw = artifact.read_bytes()
        monkeypatch.setattr(archive_retention, 'record_archive', register)
        resumed = client.post(f'/api/v1/jobs/{identifier}/control', json={'action': 'retry'})
        assert resumed.status_code == 200 and resumed.json()['id'] == identifier
        assert work(store) == identifier
        assert status(client, identifier)['state'] == 'succeeded'
        assert list(archives.glob('*.age')) == [artifact] and artifact.read_bytes() == raw

        target = targets / 'coupure-apres-publication'
        response = accept(client, '/backups/restores', {'archive': artifact.name, 'identity': identity.name,
                          'target': target.name}, 'post-restore-987')
        restore_job = response.json()['id']
        publish = backup._publish

        def interrupt(stage, destination):
            publish(stage, destination)
            if destination == target:
                raise KeyboardInterrupt

        monkeypatch.setattr(backup, '_publish', interrupt)
        with pytest.raises(KeyboardInterrupt):
            work(store)
        assert status(client, restore_job)['state'] == 'running' and target.is_dir()
        with store.transaction() as conn:
            entry = load(one(conn, 'SELECT payload FROM job WHERE id=?', (restore_job,))['payload'])
        private_staging = targets / f".atelier-tache-{entry['operation']}-interrompue"
        private_staging.mkdir(mode=0o700)
        (private_staging / 'fictif').write_text('reliquat fictif')
        sentinel = targets / 'autre-espace'
        sentinel.mkdir(mode=0o700)
        recover_backup_tasks(store)
        with store.transaction(write=True) as conn:
            recover(conn, all_running=True)
        assert status(client, restore_job)['state'] == 'succeeded'
        assert status(client, restore_job)['result']['restoration'] == target.name
        assert not private_staging.exists() and sentinel.is_dir()
        assert status(client, restore_job)['attempt'] == 1


def test_purge_watermark_blocks_restoration_and_different_keys_do_not_duplicate(installation):
    store, copy, archives, targets, identity, recipient = installation
    with browser(store) as client:
        client.get('/api/v1/health')
        created = accept(client, '/backups', {'recipient': recipient}, 'avant-purge-archive').json()['id']
        assert work(store) == created
        archive = status(client, created)['result']['archive']
        student = client.get(f'/api/v1/copies/{copy}').json()['copy']['student_id']
        privacy = f'/api/v1/students/{student}/privacy'
        impact = client.get(privacy + '/impact').json()
        assert impact['deletion_available'], impact.get('blockers')
        erased = client.post(privacy + '/purge', json={'preview_token': impact['preview_token'],
                             'acknowledge_external': True})
        assert erased.is_success, erased.text
        payload = {'archive': archive, 'identity': identity.name, 'target': 'vue-apres-purge'}
        submitted = accept(client, '/backups/restores', payload, 'essai-archive-perimee')
        assert submitted.status_code == 202, submitted.text
        assert accept(client, '/backups/restores', payload, 'essai-concurrent-archive').status_code == 409
        identifier = submitted.json()['id']
        assert work(store) == identifier
        refused = status(client, identifier)
        assert refused['state'] == 'failed' and 'précède une suppression' in refused['error']
        assert not (targets / payload['target']).exists()
        assert client.get(f'/api/v1/copies/{copy}').status_code == 404
        assert (archives / archive).is_file()


def test_archive_from_newer_schema_is_refused_by_exposed_route(installation, tmp_path):
    from contextlib import closing
    import sqlite3

    store, copy, archives, targets, identity, recipient = installation
    future = tmp_path / 'schema-futur.sqlite3'
    backup._snapshot_database(store, future)
    report = backup._manifest(future, store.blobs)
    with closing(sqlite3.connect(future)) as conn:
        conn.execute('PRAGMA user_version=999')
    report['schema_version'] = 999
    report['database']['sha256'] = hashlib.sha256(future.read_bytes()).hexdigest()
    report['database']['size'] = future.stat().st_size
    archive = archives / 'future.age'
    with archive.open('wb') as encrypted, subprocess.Popen(
        ['age', '--encrypt', '--recipient', recipient], stdin=subprocess.PIPE, stdout=encrypted,
        stderr=subprocess.DEVNULL,
    ) as process:
        backup._write_stream(process.stdin, report, future, store.blobs)
        process.stdin.close()
        assert process.wait(timeout=10) == 0
    archive.chmod(0o600)
    with browser(store) as client:
        client.get('/api/v1/health')
        before = client.get(f'/api/v1/copies/{copy}').json()
        submitted = accept(client, '/backups/restores', {'archive': archive.name, 'identity': identity.name,
                          'target': 'schema-futur'}, 'future-archive-001')
        assert submitted.status_code == 202, submitted.text
        identifier = submitted.json()['id']
        assert work(store) == identifier
        refused = status(client, identifier)
        assert refused['state'] == 'failed' and 'Version de base inconnue' in refused['error']
        assert not (targets / 'schema-futur').exists()
        assert client.get(f'/api/v1/copies/{copy}').json() == before


def test_archive_pause_before_publication_resumes_one_job(installation, monkeypatch):
    from atelier.jobs import control

    store, copy, archives, targets, identity, recipient = installation
    stream = backup._write_stream
    calls = []
    with browser(store) as client:
        client.get('/api/v1/health')
        identifier = accept(client, '/backups', {'recipient': recipient}, 'pause-archive-test').json()['id']

        def stop_after_stream(*args, **kwargs):
            stream(*args, **kwargs)
            calls.append(identifier)
            if len(calls) == 1:
                with store.transaction(write=True) as conn:
                    assert control(conn, identifier, 'pause')['state'] == 'pausing'

        monkeypatch.setattr(backup, '_write_stream', stop_after_stream)
        assert work(store) == identifier
        paused = status(client, identifier)
        assert paused['state'] == 'paused' and paused['result'] is None
        assert not list(archives.iterdir())
        assert client.post(f'/api/v1/jobs/{identifier}/control', json={'action': 'resume'}).json()['id'] == identifier
        assert work(store) == identifier
        done = status(client, identifier)
        assert done['state'] == 'succeeded' and done['attempt'] == 2
        assert len(list(archives.iterdir())) == 1 and calls == [identifier, identifier]
