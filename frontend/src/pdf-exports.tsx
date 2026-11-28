import { useEffect, useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { api, apiRoot } from './api.ts';
import { textDate } from './logic.ts';
import { Download, Feedback, Tag, useAction, useResource } from './ui.tsx';
import type { Copy, CopyData, Job } from './types.ts';

type PdfJob = Omit<Job, 'result'> & { result?: { preparation?: { pages: number; total: number }; available?: boolean;
  pages?: number; mode?: 'annotated' | 'dossier'; snapshot?: string | number } | null };
type Choice = { mode?: 'annotated' | 'dossier'; snapshot?: number; provisional?: boolean };
const labels: Record<string, string> = {
  queued: 'PDF en file', running: 'PDF en préparation', pausing: 'Mise en pause', paused: 'En pause',
  cancelling: 'Annulation en cours', cancelled: 'Préparation annulée', failed: 'Préparation arrêtée', succeeded: 'PDF prêt',
};

export function CopyPdfExports({ copy, snapshots, dirty }: { copy: Copy; snapshots?: CopyData['snapshots']; dirty: boolean }) {
  const endpoint = `/copies/${copy.id}/exports/pdf`;
  const [submitted, setSubmitted] = useState<PdfJob>();
  const [interval, setIntervalMs] = useState(6000);
  const status = useResource<PdfJob | null>(submitted ? `${endpoint}?job_id=${submitted.id}` : endpoint, interval);
  const job = submitted && status.data?.id !== submitted.id ? submitted : status.data;
  const busy = Boolean(job && ['queued', 'running', 'pausing', 'paused', 'cancelling'].includes(job.state));
  const action = useAction();
  useEffect(() => { setIntervalMs(busy ? 1200 : 6000); }, [busy]);
  async function prepare(choice: Choice) {
    setSubmitted(await api<PdfJob>(endpoint, 'POST', { version: copy.version, ...choice }));
    status.refresh();
  }
  async function control(command: 'pause' | 'resume' | 'cancel') {
    if (!job) return;
    await api(`/jobs/${job.id}/control`, 'POST', { action: command });
    status.refresh();
  }
  return <>
    {copy.finalized && <div className="row">
      <button type="button" disabled={dirty || busy || action.loading} onClick={() => void action.run(() => prepare({ mode: 'annotated' }))}>Préparer le PDF annoté</button>
      <button type="button" disabled={dirty || busy || action.loading} onClick={() => void action.run(() => prepare({ mode: 'dossier' }))}>Préparer le dossier de correction</button>
    </div>}
    {!copy.finalized && !dirty && !!(copy.page_ids ?? copy.pages ?? []).length && <div className="row">
      <button type="button" disabled={busy || action.loading} onClick={() => void action.run(() => prepare({ provisional: true }))}>Préparer le PDF provisoire</button>
    </div>}
    {!!snapshots?.length && <details><summary><RotateCcw size={15}/> Versions validées</summary><ul className="plain-list">
      {snapshots.map(snapshot => <li className="row" key={snapshot.id}>
        <span>Version {snapshot.id} · {textDate(snapshot.created_at)}</span>
        {snapshot.id === copy.final_id && <Tag tone="ready">Courante</Tag>}
        <button type="button" disabled={busy || action.loading} onClick={() => void action.run(() =>
          prepare({ mode: 'annotated', snapshot: snapshot.id }))}>Préparer le PDF annoté · version {snapshot.id}</button>
        <button type="button" disabled={busy || action.loading} onClick={() => void action.run(() =>
          prepare({ mode: 'dossier', snapshot: snapshot.id }))}>Préparer le dossier · version {snapshot.id}</button>
      </li>)}
    </ul></details>}
    {job && <div className="form-stack" aria-label="Préparation du PDF">
      <p role="status">{job.state === 'succeeded' && !job.result?.available ? 'PDF expiré ou indisponible' : labels[job.state]}
        {job.result?.preparation && ` · ${job.result.preparation.pages} / ${job.result.preparation.total} page(s) scannée(s)`}</p>
      <div className="row">
        {['queued', 'running'].includes(job.state) && <button type="button" disabled={action.loading}
          onClick={() => void action.run(() => control('pause'))}>Mettre en pause</button>}
        {job.state === 'paused' && <button type="button" disabled={action.loading}
          onClick={() => void action.run(() => control('resume'))}>Reprendre</button>}
        {['queued', 'running', 'pausing', 'paused'].includes(job.state) && <button type="button" disabled={action.loading}
          onClick={() => void action.run(() => control('cancel'))}>Annuler</button>}
        {job.state === 'succeeded' && job.result?.available && <>
          <Download url={`${apiRoot}${endpoint}/${job.id}/download`}>Télécharger le PDF</Download>
          <small>{typeof job.result.snapshot === 'number' ? `Version validée ${job.result.snapshot}` : 'Brouillon'}
            {' · '}{job.result.mode === 'dossier' ? 'Dossier de correction' : 'PDF annoté'} · {job.result.pages} page(s) scannée(s)</small>
        </>}
      </div>
    </div>}
    <Feedback error={action.error || status.error || job?.error || undefined}/>
  </>;
}
