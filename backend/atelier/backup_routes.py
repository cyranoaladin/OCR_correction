"""Soumission des opérations longues de sauvegarde, depuis une session locale."""

import os
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .archive_retention import _installation, archive_catalog
from .backup import BackupError, RECIPIENT
from .backup_tasks import (ARCHIVE_PATTERN, KEY_PATTERN, NAME_PATTERN, SCHEDULE_ERROR, backup_policy_status,
                           configured_paths, restore_stamps, save_backup_policy)
from .idempotency import Mutation, replay_job
from .jobs import enqueue
from .provider_storage import ProviderError
from .purge_registry import RegistryError

router = APIRouter()
ArchiveKey = Annotated[str, Header(alias='Idempotency-Key', pattern=KEY_PATTERN,
                                 description='Clé stable à réutiliser pour retrouver cette opération.')]


class ArchiveInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    recipient: str = Field(pattern=RECIPIENT.pattern + '$', description='Clé publique age, jamais une clé privée.')


class RestoreInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    archive: str = Field(pattern=ARCHIVE_PATTERN, description='Nom simple de l’archive dans ATELIER_BACKUPS.')
    identity: str = Field(pattern=NAME_PATTERN, description='Nom simple de la clé dans ATELIER_BACKUP_IDENTITIES.')
    target: str = Field(pattern=NAME_PATTERN, description='Nouveau nom de dossier sous ATELIER_RESTORE_ROOT.')


class BackupPolicyInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: int = Field(ge=1, strict=True)
    selected_directory: str = Field(max_length=1000, pattern=r'^[^\x00-\x1f\x7f]*$')
    cadence_days: Literal[1, 7, 30] | None
    recipient: str = Field(default='', pattern=r'^(?:age1[ac-hj-np-z02-9]{58})?$')


def _policy_status(store):
    with store.transaction() as conn:
        status = backup_policy_status(store, conn)
    last = archive_catalog(store, include_path=True)
    return {**status, 'last_archive': last[0] if last else None}


@router.get('/backups/configuration')
def query_backup_configuration(request: Request):
    if not request.state.local_session or request.headers.get('sec-fetch-site') in {'cross-site', 'same-site'}:
        raise HTTPException(403, 'Ouvrez la configuration des sauvegardes depuis l’Atelier local.')
    try:
        return _policy_status(request.app.state.store)
    except (RegistryError, ProviderError, OSError) as error:
        raise HTTPException(409, 'La configuration des sauvegardes est indisponible.') from None


@router.put('/backups/configuration')
def configure_backups(request: Request, payload: BackupPolicyInput):
    if not request.state.local_session or request.headers.get('sec-fetch-site') in {'cross-site', 'same-site'}:
        raise HTTPException(403, 'Ouvrez la configuration des sauvegardes depuis l’Atelier local.')
    store = request.app.state.store
    try:
        save_backup_policy(store, payload.model_dump(exclude={'version'}), payload.version)
        with store.transaction(write=True) as conn:
            conn.execute('DELETE FROM settings WHERE key=?', (SCHEDULE_ERROR,))
        return _policy_status(store)
    except BackupError as error:
        raise HTTPException(409, str(error)) from None
    except (RegistryError, ProviderError, OSError):
        raise HTTPException(409, 'Le dossier doit exister et être privé. Vérifiez le support choisi.') from None


def _queue(request, kind, payload, key):
    if not request.state.local_session:
        raise HTTPException(403, 'Ouvrez une session locale avant de lancer une opération d’archive.')
    store = request.app.state.store
    values = payload.model_dump()
    installation = _installation(store)
    mutation = Mutation.for_request(key, kind, [installation, values], 'job')
    try:
        with store.transaction(write=True) as conn:
            existing = replay_job(conn, mutation)
            if existing is not None:
                return existing
            paths, fingerprints = configured_paths(store, kind, create=True)
            operation = uuid4().hex
            if kind == 'backup_create':
                values['archive'] = f'atelier-{operation}.age'
            else:
                if os.path.lexists(paths['target'] / values['target']):
                    raise BackupError('La destination existe déjà. Choisissez un nouveau nom.')
                if conn.execute('''SELECT 1 FROM job WHERE kind='backup_restore'
                        AND state IN ('queued','running','pausing','paused','cancelling')
                        AND json_extract(payload,'$.target')=? AND json_extract(payload,'$.installation')=?''',
                                (values['target'], installation)).fetchone():
                    raise BackupError('Une opération de restauration utilise déjà ce nom de destination.')
                values['inputs'] = restore_stamps(paths, values)
            job = enqueue(conn, kind, None, {**values, 'operation': operation, 'roots': fingerprints,
                                             'installation': installation})
            mutation.record(conn, job['id'])
            return job
    except BackupError as error:
        raise HTTPException(409, str(error)) from None
    except OSError:
        raise HTTPException(409, 'Dossiers d’archive absents ou inaccessibles. Vérifiez leur configuration locale.') from None


@router.post('/backups', status_code=202, summary='Préparer une sauvegarde chiffrée locale')
def enqueue_backup(request: Request, payload: ArchiveInput, key: ArchiveKey):
    """Retourne une tâche locale sans fournisseur. Interrogez `GET /api/v1/jobs/{id}` pour son résultat."""
    return _queue(request, 'backup_create', payload, key)


@router.post('/backups/restores', status_code=202, summary='Restaurer une archive dans un nouveau dossier isolé')
def enqueue_restore(request: Request, payload: RestoreInput, key: ArchiveKey):
    """Vérifie la clé sur disque et la filiation du registre courant. Le service actif garde sa base."""
    return _queue(request, 'backup_restore', payload, key)
