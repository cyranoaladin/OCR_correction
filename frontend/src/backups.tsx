import { useState } from 'react';
import { api } from './api.ts';
import { formatScore, textDate } from './logic.ts';
import { ButtonLink, Feedback, Loading, Section, Tag, useAction, useResource } from './ui.tsx';
import type { Job } from './types.ts';

type ArchiveEntry = { name: string; kind: string; created_at: string; bytes: number; available: boolean };
type ArchiveJob = Job & { result?: { archive: string; restoration?: string; files: number; schema_version: number } | null };
const operationStates: Record<string, string> = { queued: 'En file', running: 'En cours', pausing: 'Mise en pause',
  paused: 'En pause', cancelling: 'Annulation en cours', cancelled: 'Annulé', failed: 'Échec', succeeded: 'Terminé' };

type BackupPolicy = { version: number; selected_directory: string; cadence_days: number | null; recipient: string };
type BackupStatus = BackupPolicy & { destination: string; same_device: boolean | null; next_due_epoch: number | null;
  last_archive?: (ArchiveEntry & { directory: string }) | null; error?: string };

function BackupConfiguration() {
  const resource = useResource<BackupStatus>('/backups/configuration', 5000);
  const action = useAction();
  const [draft, setDraft] = useState<BackupPolicy>();
  const status = resource.data;
  const form = draft ?? status;
  const changed = Boolean(draft && status && draft.version !== status.version);
  function edit(values: Partial<BackupPolicy>) {
    if (form) setDraft({ version: form.version, selected_directory: form.selected_directory,
      cadence_days: form.cadence_days, recipient: form.recipient, ...values });
  }
  return <div className="form-stack">
    <h3>Destination et cadence</h3>
    {status && <>
      <p>Destination active · <code>{status.destination}</code>
        {status.same_device === true && ' · même volume que les données actives'}
        {status.same_device === false && ' · volume distinct'}</p>
      <p>Cadence · {status.cadence_days ? `tous les ${status.cadence_days} jour(s)` : 'manuelle'}
        {status.next_due_epoch != null && ` · prochaine échéance ${textDate(new Date(status.next_due_epoch * 1000).toISOString())}`}</p>
      <p>{status.last_archive ? <>Dernière archive · {status.last_archive.name} · {textDate(status.last_archive.created_at)}
        {' · '}<code>{status.last_archive.directory}</code> · {status.last_archive.available ? 'présente' : 'support indisponible'}</>
        : 'Aucune archive indexée'}</p>
    </>}
    {form && <details><summary>Choisir le support et la cadence</summary>
      <form className="form-stack" onSubmit={event => {
        event.preventDefault();
        if (!draft || changed) return;
        void action.run(async () => {
          await api('/backups/configuration', 'PUT', draft);
          setDraft(undefined); resource.refresh();
        }, 'Configuration de sauvegarde enregistrée.');
      }}>
        <label>Dossier privé du support<input value={form.selected_directory} maxLength={1000}
          placeholder="Chemin du dossier sur le support choisi" onChange={event => edit({ selected_directory: event.target.value })}/></label>
        <label>Cadence de sauvegarde<select value={form.cadence_days ?? ''} onChange={event =>
          edit({ cadence_days: event.target.value ? Number(event.target.value) : null })}>
          <option value="">Manuelle</option><option value="1">Chaque jour</option><option value="7">Chaque semaine</option>
          <option value="30">Tous les 30 jours</option></select></label>
        {form.cadence_days != null && <label>Clé publique age pour la cadence<input value={form.recipient}
          required autoComplete="off" spellCheck={false} maxLength={62} onChange={event => edit({ recipient: event.target.value.trim() })}/></label>}
        <p className="hint">Choisissez un dossier existant et conservez la clé privée sur un support séparé. La planification s’exécute quand l’Atelier fonctionne.</p>
        <div className="row"><button type="submit" disabled={!draft || changed || action.loading}>Enregistrer le support et la cadence</button>
          {draft && <button type="button" onClick={() => { setDraft(undefined); resource.refresh(); }}>Relire la configuration active</button>}</div>
      </form>
    </details>}
    <Feedback error={action.error || resource.error || status?.error || (changed ? 'La configuration active a changé.' : '')} message={action.message}/>
    <p className="hint">L’archive contient les données administrées et les fichiers référencés. Les PDF et manifestes qui restent en réception externe sont à conserver sur leur propre support.</p>
  </div>;
}

export function Backups() {
  const [recipient, setRecipient] = useState('');
  const [archive, setArchive] = useState('');
  const [identity, setIdentity] = useState('');
  const [target, setTarget] = useState('');
  const [job, setJob] = useState<ArchiveJob>();
  const status = useResource<ArchiveJob>(job ? `/jobs/${job.id}` : undefined, 900);
  const active = status.data?.id === job?.id ? status.data : job;
  const inventory = useResource<{ archives: ArchiveEntry[] }>('/backups', 2500);
  const action = useAction();
  async function submit(path: string, values: object) {
    setJob(await api<ArchiveJob>(path, 'POST', values));
    inventory.refresh();
  }
  return <Section title="Sauvegardes locales">
    <div className="form-stack">
      <BackupConfiguration/>
      <form className="form-stack" onSubmit={event => { event.preventDefault();
        void action.run(() => submit('/backups', { recipient: recipient.trim() })); }}>
        <label>Clé publique age<input value={recipient} onChange={event => setRecipient(event.target.value)}
          required autoComplete="off" spellCheck={false} maxLength={62} placeholder="age1…"/></label>
        <div><button type="submit" disabled={action.loading}>Créer une sauvegarde chiffrée</button></div>
      </form>
      <details>
        <summary>Restaurer dans un dossier isolé</summary>
        <p className="hint">L’Atelier vérifie l’archive et le registre des suppressions avant de créer le dossier. Pour reprendre un envoi en attente dans l’archive, annulez-le et préparez un nouvel aperçu.</p>
        <form className="form-stack" onSubmit={event => { event.preventDefault(); void action.run(() =>
          submit('/backups/restores', { archive: archive.trim(), identity: identity.trim(), target: target.trim() })); }}>
          <label>Nom de l’archive<input value={archive} onChange={event => setArchive(event.target.value)}
            required maxLength={120} list="atelier-archives" placeholder="atelier-….age"/></label>
          <datalist id="atelier-archives">{Array.from(new Set(inventory.data?.archives.filter(item => item.available)
            .map(item => item.name))).map(name => <option key={name} value={name}/>)}</datalist>
          <label>Nom de la clé de restauration sur disque<input value={identity} onChange={event => setIdentity(event.target.value)}
            required maxLength={120} autoComplete="off" spellCheck={false}/></label>
          <p className="hint">Saisissez seulement le nom de la clé déjà placée dans le répertoire privé configuré. Sa valeur reste sur le disque.</p>
          <label>Nom du nouveau dossier<input value={target} onChange={event => setTarget(event.target.value)}
            required maxLength={120} autoComplete="off"/></label>
          <div><button type="submit" disabled={action.loading}>Restaurer l’archive</button></div>
        </form>
      </details>
      <Feedback error={action.error || status.error || active?.error || inventory.error}/>
      {active && <div className="row" role="status">
        <Tag tone={active.state === 'succeeded' ? 'ready' : ''}>{operationStates[active.state] ?? active.state}</Tag>
        {active.state === 'succeeded' && active.result && <span>{active.result.restoration
          ? `Dossier isolé ${active.result.restoration}` : `Archive ${active.result.archive}`} · {active.result.files} fichier(s) vérifié(s)</span>}
        <ButtonLink to="/parametres/taches">File de traitements</ButtonLink>
      </div>}
      {active && <details><summary>Détails techniques</summary><p>Traitement n° <code>{active.id}</code></p></details>}
      {!inventory.data && !inventory.error && <Loading/>}
      {inventory.data && (inventory.data.archives.length ? <ul className="plain-list">
        {inventory.data.archives.map((entry, index) => <li key={entry.created_at + entry.name + index}>
          <strong>{entry.name}</strong><small>{textDate(entry.created_at)} · {entry.kind} · {formatScore(entry.bytes / 1024 ** 2)} Mio</small>
          <Tag tone={entry.available ? 'ready' : 'warn'}>{entry.available ? 'Archive présente' : 'À contrôler sur le support'}</Tag>
        </li>)}
      </ul> : <p className="hint">Aucune archive indexée pour cette installation.</p>)}
    </div>
  </Section>;
}
