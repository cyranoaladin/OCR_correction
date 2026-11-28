import { useState } from 'react';
import { api, apiRoot } from './api.ts';
import { Feedback, useAction } from './ui.tsx';
import type { Page, RescanRequest } from './types.ts';

type RescanCandidate = { id: number; digest: string; number: number; name: string; import_job_id: number };

function ResolveRescan({ path, version, anonymous, busy, confirm }: { path: string; version: number; anonymous: boolean;
  busy: boolean; confirm: (page: RescanCandidate, reason: string, version: number) => void }) {
  const action = useAction();
  const [options, setOptions] = useState<{ version: number; pages: RescanCandidate[] }>();
  const [chosen, setChosen] = useState(0);
  const [reason, setReason] = useState('');
  const pages = options?.version === version ? options.pages : undefined;
  const selected = pages?.find(page => page.id === chosen);
  return <div className="form-stack">
    <p>Importez le nouveau scan dans cette évaluation et laissez sa page sans attribution.</p>
    <div><button type="button" disabled={busy || action.loading} onClick={() => void action.run(async () => {
      const { pages } = await api<{ pages: RescanCandidate[] }>(path + '/candidats');
      setOptions({ version, pages }); setChosen(0);
    })}>{options ? 'Actualiser les scans candidats' : 'Rechercher les scans candidats'}</button></div>
    <Feedback error={action.error}/>
    {pages && (pages.length ? <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      if (selected && reason.trim()) confirm(selected, reason, version);
    }}>
      <label>Nouveau scan à vérifier<select value={chosen || ''} onChange={event => setChosen(Number(event.target.value))} required>
        <option value="">Choisir une page importée</option>
        {pages.map(page => <option key={page.id} value={page.id}>
          {anonymous ? `Scan ${page.id}` : page.name} · page {page.number} · import {page.import_job_id}
        </option>)}
      </select></label>
      {selected && <a href={`${apiRoot}/pages/${selected.id}/image`} target="_blank" rel="noopener">Ouvrir l’image du nouveau scan</a>}
      <label>Motif du remplacement<textarea value={reason} onChange={event => setReason(event.target.value)} maxLength={1000} rows={2} required/></label>
      <p>Le remplacement conserve l’ancien scan dans l’historique. Les preuves liées à la page devront être revues.</p>
      <button type="submit" disabled={!selected || !reason.trim() || busy || action.loading}>Confirmer le remplacement</button>
    </form> : <p>Aucune nouvelle page disponible dans les imports de cette évaluation.</p>)}
  </div>;
}

function RequestRescan({ busy, request }: { busy: boolean; request: (reason: string) => void }) {
  const [reason, setReason] = useState('');
  return <form className="form-stack" onSubmit={event => {
    event.preventDefault();
    if (reason.trim()) request(reason);
  }}>
    <label>Motif du nouveau scan<textarea value={reason} onChange={event => setReason(event.target.value)}
      maxLength={1000} rows={2} required/></label>
    <button type="submit" disabled={busy || !reason.trim()}>Demander un nouveau scan</button>
  </form>;
}

export function StudioRescan({ page, pages, requests, base, version, anonymous, busy, run, mutate, replaced }: {
  page?: Page; pages: Page[]; requests: RescanRequest[]; base: string; version: number; anonymous: boolean; busy: boolean;
  run: ReturnType<typeof useAction>['run']; mutate: (path: string, body: object, expectedVersion?: number) => Promise<void>;
  replaced: (id: number) => void;
}) {
  if (!page && !requests.length) return null;
  const pageRescan = requests.find(item => item.page_id === page?.id && item.status !== 'resolved');
  return <details className="copy-controls">
    <summary>Nouveau scan de la page</summary>
    {page && !pageRescan && <RequestRescan key={page.id} busy={busy} request={reason => void run(
      () => mutate(`/pages/${page.id}/nouveau-scan`, { reason }), 'Demande de nouveau scan enregistrée.')}/>}
    {requests.map(item => {
      const path = `/pages/${item.page_id}/nouveau-scan/${item.version}`;
      const resolution = item.resolution;
      const source = pages.find(page => page.id === item.page_id);
      return <div className="form-stack" key={item.version}>
        <p><strong>{resolution ? 'Demande résolue' : 'Demande ouverte'}</strong> · Scan {item.page_id} · {item.reason} · {item.author.replaceAll('_', ' ')} · version {item.version}
          {item.date && <> · <time dateTime={item.date}>{new Date(item.date).toLocaleString('fr-FR', { timeZone: 'Africa/Tunis' })}</time></>}</p>
        {resolution ? <>
          <p>{resolution.reason} · {resolution.author.replaceAll('_', ' ')} · import {resolution.import_job_id} · version {resolution.version} · <time dateTime={resolution.date}>{new Date(resolution.date).toLocaleString('fr-FR', { timeZone: 'Africa/Tunis' })}</time></p>
          <div className="row">
            <a href={`${apiRoot}/pages/${item.page_id}/image`} target="_blank" rel="noopener">Ouvrir l’ancien scan</a>
            <a href={`${apiRoot}/pages/${resolution.replacement_page_id}/image`} target="_blank" rel="noopener">Ouvrir le scan de remplacement</a>
          </div>
        </> : source ? <ResolveRescan path={base + path} version={version} anonymous={anonymous}
          busy={busy} confirm={(replacement, reason, expectedVersion) => void run(async () => {
            await mutate(path + '/resoudre', { replacement_page_id: replacement.id,
              replacement_digest: replacement.digest, reason }, expectedVersion);
            replaced(replacement.id);
          }, 'Remplacement du scan confirmé.')}/>
          : <p>Rétablissez la page dans cette copie pour poursuivre la demande.</p>}
      </div>;
    })}
  </details>;
}
