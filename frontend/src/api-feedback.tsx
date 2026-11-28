import { useState } from 'react';
import { api } from './api.ts';
import { Feedback, Tag, useAction, useResource } from './ui.tsx';
import type { Copy, TextOrigin } from './types.ts';

type Evidence = { criterion_id: string; question: string; region_id: string; quote: string };
type SupportedText = { text: string; evidence: Evidence[] };
type Draft = { job_id: number; model: string; state: 'pending' | 'accepted' | 'rejected' | 'stale';
  content: { annotations: (Evidence & { text: string })[]; appreciation: SupportedText | null; summary: SupportedText | null } };
type DraftStatus = { version: number; draft: Draft | null };
type ReviewField = SupportedText & { key: string; index: number; label: string; replacing: boolean };

export function originLabel(origin: TextOrigin | undefined) {
  if (origin?.kind === 'api') return `Proposition de l’IA retenue · ${origin.model ?? 'modèle consigné'}`;
  if (origin?.kind === 'local') return 'Brouillon local retenu';
  return origin?.job_id ? 'Proposition de l’IA modifiée par le professeur' : 'Texte saisi ou révisé par l’enseignant';
}

function Proof({ items }: { items: Evidence[] }) {
  return <ul className="plain-list">{items.map(item =>
    <li key={`${item.criterion_id}:${item.region_id}:${item.quote}`}>
      {item.question} · {item.criterion_id} · zone {item.region_id} · « {item.quote} »
    </li>)}</ul>;
}

function ReviewDraft({ draft, copy, version, dirty, save }: {
  draft: Draft; copy: Copy; version: number; dirty: boolean; save: (body: object) => Promise<void>;
}) {
  const action = useAction();
  const [included, setIncluded] = useState<Record<string, boolean>>({});
  const [edits, setEdits] = useState<Record<string, string>>({});
  const current = draft.state === 'pending' && version === copy.version;
  const fields: ReviewField[] = draft.content.annotations.map((note, index) => ({ key: `note-${index}`, index,
    label: `Annotation · ${note.criterion_id}`, text: note.text, evidence: [note], replacing: false }));
  if (draft.content.appreciation) fields.push({ key: 'appreciation', index: -1, label: 'Appréciation proposée',
    ...draft.content.appreciation, replacing: Boolean(copy.feedback?.trim()) });
  if (draft.content.summary) fields.push({ key: 'summary', index: -1, label: 'Bilan de copie proposé',
    ...draft.content.summary, replacing: Boolean(copy.copy_summary?.trim()) });
  function submit(actionName: 'accept' | 'reject') {
    const chosen = fields.filter(item => included[item.key]);
    const text = (item: (typeof fields)[number]) => (edits[item.key] ?? item.text).trim();
    const extra: Record<string, unknown> = {};
    if (actionName === 'accept') {
      extra.annotations = chosen.filter(item => item.index >= 0).map(item => ({ index: item.index, text: text(item) }));
      for (const item of chosen.filter(item => item.index < 0)) {
        extra[item.key] = text(item);
        if (item.replacing) extra[`replace_${item.key}`] = true;
      }
    }
    void action.run(() => save({ version, job_id: draft.job_id, action: actionName, ...extra }),
      actionName === 'accept' ? 'Textes retenus dans la copie.' : 'Proposition écartée.');
  }
  const status = { pending: current ? 'À relire' : 'Actualisation nécessaire', accepted: 'Textes retenus', rejected: 'Écarté', stale: 'Périmètre modifié' };
  return <div className="proposal form-stack">
    <div className="row"><strong>Proposition de l’IA · {draft.model}</strong><Tag>{status[draft.state]}</Tag></div>
    <details><summary>Détails techniques</summary><p>Identifiant local <code>{draft.job_id}</code></p></details>
    {fields.map(item => <div key={item.key} className="form-stack tight">
      <label>{item.label}<textarea rows={3} value={edits[item.key] ?? item.text} readOnly={!current}
        onChange={event => setEdits(values => ({ ...values, [item.key]: event.target.value }))}/></label>
      <details><summary>Preuves citées</summary><Proof items={item.evidence}/></details>
      {current && <label className="check">
        <input type="checkbox" checked={included[item.key] ?? false}
          onChange={event => setIncluded(values => ({ ...values, [item.key]: event.target.checked }))}/>
        {item.replacing ? 'Remplacer le texte enregistré par ce texte relu' : 'Retenir ce texte'}
      </label>}
    </div>)}
    {current && <div className="row">
      <button type="button" className="primary" disabled={dirty || action.loading || !fields.some(item => included[item.key])}
        onClick={() => submit('accept')}>Enregistrer les textes retenus</button>
      <button type="button" disabled={dirty || action.loading} onClick={() => submit('reject')}>Écarter cette proposition</button>
    </div>}
    <Feedback {...action}/>
  </div>;
}

export function ApiFeedback({ copy, dirty, refreshCopy, editSummary }: {
  copy: Copy; dirty: boolean; refreshCopy: () => Promise<void>; editSummary: (text: string) => void;
}) {
  const path = `/copies/${copy.id}/feedback/api`;
  const resource = useResource<DraftStatus>(path, 2500);
  const draft = resource.data?.draft;
  async function save(body: object) {
    await api(path, 'POST', body);
    await refreshCopy();
    resource.refresh();
  }
  return <div className="form-stack">
    <h3>Retours pédagogiques de la copie</h3>
    <p className="hint">Préparez les brouillons dans Correction → Assistance par lot. Vérifiez les citations, le placement et les formulations avant de retenir les textes.</p>
    {copy.feedback?.trim() && <p className="hint">Appréciation · {originLabel(copy.feedback_origin)}</p>}
    <label>Bilan de copie retenu<textarea rows={4} value={copy.copy_summary ?? ''}
      onChange={event => editSummary(event.target.value)}/></label>
    {copy.copy_summary?.trim() && <p className="hint">{originLabel(copy.summary_origin)}</p>}
    {!!copy.summary_warnings?.length && <ul className="notice caution">{copy.summary_warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>}
    {copy.summary_needs_review && <div className="notice caution" role="status">
      <span>Relisez le bilan après la modification de la copie ou de sa correction.</span>
      <button type="button" onClick={() => editSummary(copy.copy_summary ?? '')}>Confirmer le bilan de copie</button>
    </div>}
    {draft && resource.data && <ReviewDraft key={`${copy.id}:${draft.job_id}`} draft={draft} copy={copy}
      version={resource.data.version} dirty={dirty} save={save}/>}
    <Feedback error={resource.error}/>
    <p className="hint">Le suivi de l’élève utilise les observations validées sur plusieurs évaluations. L’essai de rédaction porte sur le bilan d’une copie fictive.</p>
  </div>;
}
