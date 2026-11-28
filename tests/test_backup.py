import hashlib
import importlib
import json
import shutil
import subprocess

import pytest

from atelier.copies import current
from atelier.demo import seed
from atelier.exports import snapshot_pdf
from atelier.store import Store, dump

pytestmark = pytest.mark.skipif(not shutil.which("age") or not shutil.which("age-keygen"),
                                reason="age et age-keygen requis")


@pytest.fixture(scope="module", autouse=True)
def registry_environment(tmp_path_factory):
    with pytest.MonkeyPatch.context() as settings:
        settings.setenv("ATELIER_PURGE_REGISTRY", str(tmp_path_factory.mktemp("registre-sauvegarde")))
        yield


@pytest.fixture
def backup_module():
    return importlib.import_module("atelier.backup")


@pytest.fixture
def access_keys(tmp_path):
    identity = tmp_path / "cle.age"
    subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
    recipient = subprocess.check_output(["age-keygen", "-y", str(identity)], text=True).strip()
    return identity, recipient


def test_backup_restaure_un_circuit_et_son_journal(tmp_path, backup_module, access_keys):
    from atelier.circuit_preparation import circuit_base
    from atelier.circuit_runtime import charger_module
    from test_circuit_preparation import _client, _confirm, _evaluation, _instructions, _preview

    store = Store(tmp_path / "original")
    store.init()
    identifier, _, _ = _evaluation(store)
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        assert _confirm(client, identifier, _preview(client, identifier)["revision"]).status_code == 200
    dossier = circuit_base(store, identifier)
    copie, = (dossier / "01_pages").iterdir()
    circuit = charger_module("modele").Circuit(dossier)
    circuit.enregistrer_saisie(copie.name, {question: 0 for question in circuit.questions}, {})
    circuit.verrouiller(copie.name)

    key, recipient = access_keys
    archive = tmp_path / "circuit.age"
    report = backup_module.create_backup(store, recipient, archive)
    assert report["format"] == 2
    assert any(item["path"] == f"{identifier}/prive/circuit/journal.jsonl" for item in report["circuits"])
    restauration = tmp_path / "restauration"
    assert backup_module.restore_backup(archive, key, restauration) == report
    restaure = charger_module("modele").Circuit(circuit_base(Store(restauration), identifier))
    assert restaure.verifier_journal() == []
    assert restaure.saisie(copie.name) == circuit.saisie(copie.name)


def test_backup_reconcilie_un_ajout_interrompu_avant_sa_premiere_lecture(tmp_path, backup_module, access_keys):
    from atelier.circuit_preparation import INTENTION_AJOUT, circuit_base
    from test_circuit_preparation import _client, _confirm, _evaluation, _extra_copy, _instructions, _interrompre_ajout, _preview, _route

    store = Store(tmp_path / "original")
    store.init()
    identifier, _, _ = _evaluation(store, extra_students="\n002;FICTIFB;Charlie;TD")
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        assert _confirm(client, identifier, _preview(client, identifier)["revision"]).status_code == 200
        copie = _extra_copy(store, identifier, "002")
        [candidate] = client.get(_route(identifier)).json()["copies_to_add"]
    dossier = circuit_base(store, identifier)
    _interrompre_ajout(store, identifier, {"submission_id": copie, "revision": candidate["revision"]}, "avant")
    marqueur = dossier / "00_references" / INTENTION_AJOUT
    assert marqueur.is_dir()

    key, recipient = access_keys
    archive, destination = tmp_path / "circuit.age", tmp_path / "restauration"
    report = backup_module.create_backup(store, recipient, archive)
    assert not marqueur.exists()
    assert backup_module.restore_backup(archive, key, destination) == report
    projection = circuit_base(Store(destination), identifier)
    assert {path.name for path in (projection / "01_pages").iterdir()} == {"C001"}


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    root = tmp_path_factory.mktemp("atelier-source")
    store = Store(root)
    store.init()
    demo = seed(store)
    marker = b"CONTENU NON REFERENCE A EXCLURE"
    (store.blobs / hashlib.sha256(marker).hexdigest()).write_bytes(marker)
    (store.config / "fictif.json").write_text("SECRET DE CONNEXION ABSENT DE L ARCHIVE")
    (store.tmp / "session.txt").write_text("TEMPORAIRE ABSENT DE L ARCHIVE")
    with store.transaction(write=True) as conn:
        pending = b"FICHIER FICTIF D UN IMPORT EN ATTENTE"
        digest = hashlib.sha256(pending).hexdigest()
        (store.blobs / digest).write_bytes(pending)
        conn.execute("""INSERT INTO job(kind,target,fingerprint,payload,created_at,updated_at)
                        VALUES ('import',?,'test-backup',?,'test','test')""",
                     (demo["assessment_id"], dump({"digest": digest, "name": "test.pdf", "document_kind": "scan"})))
        page = conn.execute("SELECT id FROM source_page ORDER BY id LIMIT 1").fetchone()[0]
        variant = b"DERIVE FICTIF DE RECETTE"
        digest = hashlib.sha256(variant).hexdigest()
        (store.blobs / digest).write_bytes(variant)
        conn.execute("""INSERT INTO image_transform(page_id,digest,parameters,geometry,created_at)
                        VALUES (?,?,'{}','{}','test')""", (page, digest))
    return store


def test_restores_a_finalized_copy_and_history_in_a_new_installation(
    backup_module, source, access_keys, tmp_path
):
    identity, recipient = access_keys
    archive = tmp_path / "atelier.age"
    target = tmp_path / "atelier-restaure"
    report = backup_module.create_backup(source, recipient, archive)
    assert report["database"]["sha256"]
    assert len(report["blobs"]) >= 7
    assert archive.stat().st_mode & 0o777 == 0o600
    assert b"SECRET DE CONNEXION" not in archive.read_bytes()
    assert not target.exists()

    restored_report = backup_module.restore_backup(archive, identity, target)
    assert restored_report == report
    restored = Store(target)
    restored.init()

    with source.transaction() as before, restored.transaction() as after:
        copy_id = before.execute("SELECT copy_id FROM snapshot ORDER BY id LIMIT 1").fetchone()[0]
        original, saved = current(before, copy_id), current(after, copy_id)
        assert saved == original
        assert saved["copy"]["regions"][0]["validated"]
        assert saved["copy"]["annotations"][0]["text"]
        assert len(saved["history"]) >= 3
        assert saved["copy"]["score"]["grade"] == "20.00"
        assert saved["snapshots"]
        snapshot = json.loads(after.execute("SELECT data FROM snapshot WHERE copy_id=?", (copy_id,)).fetchone()[0])
        assert snapshot_pdf(snapshot, restored.blobs).startswith(b"%PDF-")
    assert not list(restored.config.iterdir())
    assert not list(restored.tmp.iterdir())
    assert {path.name for path in restored.blobs.iterdir()} == {item["sha256"] for item in report["blobs"]}
    for path in restored.blobs.iterdir():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == path.name


def test_preserves_a_committed_wal_update_while_a_writer_is_busy(
    backup_module, source, access_keys, tmp_path
):
    identity, recipient = access_keys
    with source.connect() as author:
        author.execute("INSERT INTO settings VALUES ('committed_backup','oui')")
        author.execute("BEGIN IMMEDIATE")
        author.execute("INSERT INTO settings VALUES ('uncommitted_backup','non')")
        try:
            backup_module.create_backup(source, recipient, tmp_path / "atelier.age")
        finally:
            author.rollback()
    target = tmp_path / "new"
    backup_module.restore_backup(tmp_path / "atelier.age", identity, target)
    with Store(target).transaction() as check:
        assert check.execute("SELECT value FROM settings WHERE key='committed_backup'").fetchone()[0] == "oui"
        assert check.execute("SELECT value FROM settings WHERE key='uncommitted_backup'").fetchone() is None


def test_restored_provider_jobs_keep_their_reservations_until_a_new_preflight(backup_module, access_keys, tmp_path):
    from fastapi import HTTPException
    from atelier.jobs import budget, claim, control, enqueue, set_budget

    source = Store(tmp_path / 'active')
    source.init()
    with source.transaction(write=True) as conn:
        set_budget(conn, '1')
        remote = enqueue(conn, 'qualify_read', None, {'api_qualification_run': 'fictif', 'single_send': True},
                         'openai', 'modele-fictif', '0.20')
        conn.execute("INSERT INTO settings VALUES ('openai.preflights','[\"jeton-fictif\"]')")
    archive = tmp_path / 'current.age'
    identity, recipient = access_keys
    backup_module.create_backup(source, recipient, archive)
    target = tmp_path / 'restore'
    backup_module.restore_backup(archive, identity, target)
    restored = Store(target)
    restored.init()
    with restored.transaction(write=True) as conn:
        assert budget(conn)['reserved'] == '0.2'
        assert conn.execute("SELECT value FROM settings WHERE key='openai.preflights'").fetchone()[0] == '["jeton-fictif"]'
        assert claim(conn) is None, 'Une tâche distante archivée ne peut reprendre implicitement.'
        assert control(conn, remote['id'], 'pause')['state'] == 'paused'
        with pytest.raises(HTTPException, match='nouvel aperçu'):
            control(conn, remote['id'], 'resume')
        assert control(conn, remote['id'], 'cancel')['state'] == 'cancelled'
        assert budget(conn)['reserved'] == '0'
        new = enqueue(conn, 'qualify_read', None, {'api_qualification_run': 'nouvelle-autorisée', 'single_send': True},
                      'openai', 'modele-fictif', '0.20')
        assert claim(conn)['id'] == new['id']


def test_configures_backup_destination_and_schedules_one_local_task_per_period(access_keys, tmp_path, monkeypatch):
    from atelier.backup_tasks import schedule_backup
    from atelier.jobs import claim
    from atelier.worker import process
    from test_receipts import browser

    source = Store(tmp_path / 'source')
    source.init()
    directory = tmp_path / 'support-choisi'
    directory.mkdir(mode=0o700)
    monkeypatch.setenv('ATELIER_BACKUPS', str(tmp_path / 'par-defaut'))
    _, recipient = access_keys
    with browser(source) as client:
        assert client.get('/api/v1/backups/configuration').status_code == 403
        client.get('/')
        response = client.get('/api/v1/backups/configuration')
        assert response.status_code == 200
        initial = response.json()
        assert initial['cadence_days'] is None and not initial['selected_directory']
        assert not list(directory.iterdir())
        request = {'version': initial['version'], 'selected_directory': str(directory),
                   'cadence_days': 7, 'recipient': recipient}
        saved = client.put('/api/v1/backups/configuration', json=request)
        assert saved.status_code == 200, saved.text
        policy = saved.json()
        assert policy['destination'] == str(directory) and policy['cadence_days'] == 7
        assert client.put('/api/v1/backups/configuration', json=request).status_code == 409
    with source.transaction(write=True) as conn:
        schedule_backup(source, conn, policy['next_due_epoch'] - 1)
        assert claim(conn) is None
        schedule_backup(source, conn, policy['next_due_epoch'] + 1)
        schedule_backup(source, conn, policy['next_due_epoch'] + 2)
        task = claim(conn)
        assert task['kind'] == 'backup_create' and task['provider'] is None
        assert claim(conn) is None
        assert not list(directory.iterdir()), 'La réservation du créneau précède la publication.'
    process(source, task)
    [archive] = directory.iterdir()
    assert archive.suffix == '.age' and archive.stat().st_mode & 0o777 == 0o600
    with browser(source) as client:
        client.get('/')
        status = client.get('/api/v1/backups/configuration').raise_for_status().json()
        assert status['last_archive']['name'] == archive.name and status['last_archive']['available']
        assert status['next_due_epoch'] == policy['next_due_epoch'] + 7 * 86400
    directory.rename(tmp_path / 'volume-debranche')
    directory.mkdir(mode=0o700)
    with source.transaction(write=True) as conn:
        schedule_backup(source, conn, status['next_due_epoch'] + 1)
        assert claim(conn) is None
    assert not list(directory.iterdir()), 'Un dossier de remplacement ne doit pas recevoir de données.'


def test_restore_reopens_recent_api_draft_decision_snapshot_and_receipt(backup_module, access_keys, tmp_path, monkeypatch):
    import httpx
    from atelier import providers
    from atelier.jobs import budget, claim
    from atelier.worker import process
    from test_api_pedagogical_drafts import prepared_job
    from test_providers import response, transport
    from test_receipts import browser

    store, copy_id, job, output = prepared_job(tmp_path / 'fictif', providers)
    calls = []

    def reply(request):
        calls.append(request.url.path)
        return httpx.Response(200, json=response(output), headers={'x-request-id': 'req_reprise_fictive'})

    transport(monkeypatch, providers, reply)
    process(store, job)
    path = f'/api/v1/copies/{copy_id}'
    campaign = '/api/v1/providers/openai/qualification'
    with browser(store) as client:
        client.get('/')
        review = client.get(path + '/feedback/api').raise_for_status().json()
        accepted = client.post(path + '/feedback/api', json={'version': review['version'], 'job_id': job['id'],
            'action': 'accept', 'summary': 'Vérifier les deux solutions. Intervention de l’enseignant.'}).raise_for_status().json()
        snapshot = client.post(path + '/finalize', json={'version': accepted['copy']['version']}).raise_for_status().json()
        pdf = client.get(path + '/export', params={'snapshot': snapshot['id']}).raise_for_status().content
        receipt_url = f"/api/v1/jobs/{job['id']}/receipts"
        receipt = client.get(receipt_url).raise_for_status().json()
        quote = client.post(campaign + '/preview', json={'model': 'fictionnel-01', 'ceiling': '5',
                                                        'allowance': '0.50'}).raise_for_status().json()
        with store.transaction() as conn:
            saved_quote = conn.execute("SELECT value FROM settings WHERE key='qualification.openai.preview'").fetchone()[0]
            assert json.loads(saved_quote)['token'] == quote['token']

    key, recipient = access_keys
    archive = tmp_path / 'api-schema-actuel.age'
    restored_path = tmp_path / 'restaure'
    created = backup_module.create_backup(store, recipient, archive)
    restored_report = backup_module.restore_backup(archive, key, restored_path)
    with store.transaction() as conn:
        assert created == restored_report and created['schema_version'] == conn.execute('PRAGMA user_version').fetchone()[0]
    restored = Store(restored_path)
    restored.init()
    with browser(restored) as client:
        client.get('/')
        assert client.get(path + '/feedback/api').raise_for_status().json()['draft']['state'] == 'accepted'
        copy = client.get(path).raise_for_status().json()['copy']
        assert copy['decisions']['C1']['points'] == '1' and copy['final_id'] == snapshot['id']
        assert copy['summary_origin']['kind'] == 'human'
        assert client.get(path + '/export', params={'snapshot': snapshot['id']}).raise_for_status().content == pdf
        assert client.get(receipt_url).raise_for_status().json() == receipt
        assert not client.get('/api/v1/providers').raise_for_status().json()['openai']['configured']
    with restored.transaction(write=True) as conn:
        assert conn.execute("SELECT value FROM settings WHERE key='qualification.openai.preview'").fetchone()[0] == saved_quote
        assert budget(conn)['used'] == '0.1'
        assert claim(conn) is None
    assert calls == ['/v1/responses']


def test_refuses_existing_archive_and_even_empty_restore_target(
    backup_module, source, access_keys, tmp_path
):
    identity, recipient = access_keys
    archive = tmp_path / "archive.age"
    archive.write_bytes(b"fichier a conserver")
    with pytest.raises(backup_module.BackupError, match="existe"):
        backup_module.create_backup(source, recipient, archive)
    assert archive.read_bytes() == b"fichier a conserver"
    fresh_archive = tmp_path / "fresh.age"
    backup_module.create_backup(source, recipient, fresh_archive)
    target = tmp_path / "already-present"
    target.mkdir()
    stat = target.stat()
    with pytest.raises(backup_module.BackupError, match="existe"):
        backup_module.restore_backup(fresh_archive, identity, target)
    assert target.stat().st_ino == stat.st_ino
    assert not list(target.iterdir())


def test_refuses_wrong_key_or_truncated_encrypted_stream_without_publishing(
    backup_module, source, access_keys, tmp_path
):
    identity, recipient = access_keys
    archive = tmp_path / "archive.age"
    backup_module.create_backup(source, recipient, archive)
    wrong = tmp_path / "wrong.age"
    subprocess.run(["age-keygen", "-o", str(wrong)], check=True, capture_output=True)
    target = tmp_path / "new"
    with pytest.raises(backup_module.BackupError):
        backup_module.restore_backup(archive, wrong, target)
    assert not target.exists()
    with archive.open("rb+") as stream:
        stream.truncate(archive.stat().st_size - 16)
    with pytest.raises(backup_module.BackupError):
        backup_module.restore_backup(archive, identity, target)
    assert not target.exists()


def test_rejects_bad_manifest_and_size_before_publication(backup_module, access_keys, tmp_path):
    identity, recipient = access_keys
    archive = tmp_path / "archive.age"
    digest = "0" * 64
    base = {"format": 1, "schema_version": 1, "created_at": "2026-11-21T12:00:00+00:00",
            "database": {"sha256": digest, "size": 1024}, "blobs": []}
    attacks = (
        {**base, "blobs": [{"sha256": "../hors-du-dossier", "size": 1}]},
        {**base, "database": {"sha256": digest, "size": 1024**4}},
        {**base, "blobs": [{"sha256": digest, "size": 1}, {"sha256": digest, "size": 1}]},
    )
    for malformed in attacks:
        header = json.dumps(malformed).encode()
        raw = backup_module.MAGIC + len(header).to_bytes(4, "big") + header
        subprocess.run(["age", "-r", recipient, "-o", str(archive)], input=raw,
                       check=True, capture_output=True)
        with pytest.raises(backup_module.BackupError, match="manifeste|limite"):
            backup_module.restore_backup(archive, identity, tmp_path / "new")
        assert not (tmp_path / "new").exists()
        assert not (tmp_path / "hors-du-dossier").exists()


def test_missing_and_corrupted_referenced_blobs_block_backup(
    backup_module, tmp_path, access_keys
):
    _, recipient = access_keys
    store = Store(tmp_path / "store")
    store.init()
    with store.transaction(write=True) as conn:
        raw = b"Scan fictif et empreinte stable"
        key = hashlib.sha256(raw).hexdigest()
        conn.execute("""INSERT INTO job(kind,fingerprint,payload,created_at,updated_at)
                        VALUES ('import','test-backup',?,'test','test')""", (dump({"digest": key}),))
    archive = tmp_path / "archive.age"
    with pytest.raises(backup_module.BackupError, match="manquant"):
        backup_module.create_backup(store, recipient, archive)
    assert not archive.exists()
    (store.blobs / key).write_bytes(b"Un contenu autre que l'original")
    with pytest.raises(backup_module.BackupError, match="empreinte"):
        backup_module.create_backup(store, recipient, archive)
    assert not archive.exists()


def test_unhashable_import_reference_is_a_controlled_error(backup_module, tmp_path, access_keys):
    _, recipient = access_keys
    store = Store(tmp_path / "store")
    store.init()
    with store.transaction(write=True) as conn:
        conn.execute("""INSERT INTO job(kind,fingerprint,payload,created_at,updated_at)
                        VALUES ('import','bad-ref',?,'test','test')""", (dump({"digest": []}),))
    with pytest.raises(backup_module.BackupError, match="empreinte"):
        backup_module.create_backup(store, recipient, tmp_path / "bad.age")


def test_manifest_with_missing_referenced_blobs_is_rejected(
    backup_module, source, tmp_path, access_keys
):
    identity, recipient = access_keys
    archive = tmp_path / "complete.age"
    report = backup_module.create_backup(source, recipient, archive)
    cleartext = subprocess.check_output(["age", "-d", "-i", str(identity), str(archive)])
    offset = len(backup_module.MAGIC)
    length = int.from_bytes(cleartext[offset:offset + 4], "big")
    start = offset + 4 + length
    database = cleartext[start:start + report["database"]["size"]]
    report["blobs"] = []
    metadata = json.dumps(report).encode()
    filtered = backup_module.MAGIC + len(metadata).to_bytes(4, "big") + metadata + database
    altered = tmp_path / "missing.age"
    subprocess.run(["age", "-r", recipient, "-o", str(altered)], input=filtered, check=True,
                   capture_output=True)
    target = tmp_path / "new"
    with pytest.raises(backup_module.BackupError, match="référencés"):
        backup_module.restore_backup(altered, identity, target)
    assert not target.exists()


def test_sauvegarde_restaure_les_archives_de_verification_ecartee(tmp_path, backup_module, access_keys):
    from atelier.circuit_preparation import circuit_base
    from atelier.circuit_runtime import charger_circuit, charger_module
    from test_circuit_preparation import _client, _confirm, _evaluation, _instructions, _preview

    store = Store(tmp_path / "original")
    store.init()
    identifier, _, _ = _evaluation(store)
    with _client(store) as client:
        assert _instructions(client, identifier).status_code == 200
        assert _confirm(client, identifier, _preview(client, identifier)["revision"]).status_code == 200
    base = circuit_base(store, identifier)
    modele = charger_module("modele")
    circuit = charger_circuit(store, identifier, base)
    circuit.enregistrer_saisie("C001", {"Q1": 0}, {})
    circuit.verrouiller("C001")
    resultat = circuit._fichier_ia("C001")
    modele.ecrire_json(resultat, {**circuit.fiche_verification("C001"), "criteres": [{"id": "C1", "unites": 0}]})
    circuit.confronter("C001")
    circuit.annuler_confrontation("C001", "Motif de l’exclusion de la vérification.")
    archives = {"prive/circuit/confrontation/C001.annulee-1.json.bak", "03_corrections/C001/decisions_finales.annulee-1.json.bak"}
    commentaires = "prive/commentaires_types.json"
    (base / commentaires).write_text('[{"id":"temoin","texte":"Justifier les étapes."}]', encoding="utf-8")
    (base / "prive/circuit/confrontation/C001.annulee-0.json.bak").write_text("archive hors motif attendu")
    key, recipient = access_keys
    sauvegarde, destination = tmp_path / "circuit.age", tmp_path / "restauration"
    report = backup_module.create_backup(store, recipient, sauvegarde)
    paths = {item["path"] for item in report["circuits"]}
    assert {f"{identifier}/{path}" for path in archives | {commentaires}} <= paths
    assert not any("annulee-0" in path for path in paths)
    assert backup_module.restore_backup(sauvegarde, key, destination) == report
    restaure = circuit_base(Store(destination), identifier)
    assert all((restaure / path).read_bytes() == (base / path).read_bytes() for path in archives | {commentaires})
    assert charger_circuit(Store(destination), identifier, restaure).verifier_journal() == []
