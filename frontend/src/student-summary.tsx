import { useState } from 'react';
import { api, ApiError } from './api.ts';
import { formatScore, textDate } from './logic.ts';
import { ButtonLink, Feedback, Section, Tag, useAction, useResource } from './ui.tsx';
import type { ProviderInfo } from './types.ts';

const qualificationPath = '/providers/openai/student-summary';
const states: Record<string, string> = { queued: 'En file', running: 'En cours', paused: 'En pause',
  pausing: 'Mise en pause', cancelling: 'Annulation en cours', cancelled: 'Annulée',
  succeeded: 'Témoin vérifié', awaiting_review: 'Brouillon à relire', failed: 'Échec',
  outcome_unknown: 'Réponse non confirmée' };
const activeStates = ['queued', 'running', 'paused', 'pausing', 'cancelling'];

type Evaluation = { assessment_id: number; title: string; date: string; variant?: string };
type Scope = Evaluation & { included: boolean; evaluation_version: number };
type Task = { id: number; state: string; model?: string; error?: string };
type Preview = { preview_token: string; account_stamp: string; account: string; model: string; scope: Scope[];
  pricing: { cost_usd: string | null; source?: string; checked_at?: string }; observations: number;
  reserve: string; budget: { limit: string; remaining: string }; maximum_sends: number; send_blocker: string | null };
type Source = { observation_id: string; copy_id: number; snapshot_id: number; question: string; criterion_id: string };
type Draft = { job_id: number; model: string; state: 'pending' | 'accepted' | 'stale';
  sections: { text: string; evidence: { observation_id: string }[] }[]; sources: Source[] };
type Accepted = { job_id: number; version: number; text: string; model: string; state: 'current' | 'stale'; sources: Source[] };
type Summary = { task?: Task | null; draft: Draft | null; accepted: Accepted | null };

function TaskStatus({ task }: { task?: Task | null }) {
  return task && <div className="row"><Tag>{states[task.state] ?? task.state}</Tag>
    {task.state === 'outcome_unknown' && <span>Vérifiez le budget avant de renvoyer.</span>}
    {task.error && <span>{task.error}</span>}
    <details><summary>Détails techniques</summary><p>Envoi n° <code>{task.id}</code></p></details>
    <ButtonLink to="/parametres/taches">Traitements et reçus</ButtonLink></div>;
}

function PreflightForm({ path, models, evaluations, task, launch, qualification = false }: {
  path: string; models: string[]; evaluations?: Evaluation[]; task?: Task | null;
  launch: (job: Task) => void; qualification?: boolean;
}) {
  const action = useAction();
  const [model, setModel] = useState('');
  const [reserve, setReserve] = useState('0,30');
  const [picked, setPicked] = useState<number[]>([]);
  const [preview, setPreview] = useState<Preview>();
  const pending = task && activeStates.includes(task.state);
  const ready = !pending && models.includes(model) && !!reserve.trim();
  const payload = { model, estimate: reserve.trim().replace(',', '.'), assessment_ids: picked };

  return <form className="form-stack" onSubmit={event => {
    event.preventDefault();
    if (!ready || preview?.send_blocker) return;
    void action.run(async () => {
      if (!preview) setPreview(await api<Preview>(path + '/preview', 'POST', payload));
      else try {
        const job = await api<Task>(path, 'POST', { ...payload, preview_token: preview.preview_token, account_stamp: preview.account_stamp });
        setPreview(undefined);
        launch(job);
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) setPreview(undefined);
        throw error;
      }
    });
  }}>
    <div className="fields">
      <label>Modèle de synthèse<select required value={model} disabled={!!pending || action.loading} onChange={event => {
        setModel(event.target.value); setPreview(undefined);
      }}><option value="">Choisir un modèle</option>{models.map(item => <option key={item}>{item}</option>)}</select></label>
      <label>Montant à prévoir pour la synthèse (USD)<input required value={reserve} maxLength={13} inputMode="decimal"
        disabled={!!pending || action.loading} onChange={event => { setReserve(event.target.value); setPreview(undefined); }}/></label>
    </div>
    {evaluations && <details><summary>Choisir les évaluations · {picked.length || 'toutes'}</summary>
      <div className="choice-list">{evaluations.map(item => <label className="check" key={item.assessment_id}>
        <input type="checkbox" checked={picked.includes(item.assessment_id)} disabled={!!pending || action.loading} onChange={e => {
          setPicked(values => e.target.checked ? [...values, item.assessment_id] : values.filter(id => id !== item.assessment_id));
          setPreview(undefined);
        }}/>{item.title} · {textDate(item.date)} · variante {item.variant}</label>)}</div>
      <p className="hint">Sans sélection, l’aperçu examine toutes les évaluations du dossier.</p>
    </details>}
    {preview && <div className="notice caution" role="status"><div>
      <strong>{qualification ? 'Essai textuel sur deux observations fictives' : 'Rédaction de la synthèse d’élève'} · {preview.maximum_sends} tentative maximum</strong>
      <p>OpenAI Responses API · {preview.account} · {preview.model}</p>
      <p>{preview.observations} observation(s) structurée(s) · extrait de copie, identité et PAP conservés dans l’Atelier</p>
      <p>Plafond {formatScore(preview.budget.limit)} USD · disponible {formatScore(preview.budget.remaining)} USD · budget prévu pour cet envoi {formatScore(preview.reserve)} USD</p>
      <p>Estimation tarifaire {preview.pricing.cost_usd == null ? 'indisponible' : `${formatScore(preview.pricing.cost_usd)} USD`}
        {preview.pricing.source && <> · <a href={preview.pricing.source} target="_blank" rel="noreferrer">Tarif officiel</a> · {preview.pricing.checked_at}</>}</p>
      {!!preview.scope.length && <ul>{preview.scope.map(item => <li key={item.assessment_id}>{item.title} · variante {item.variant} ·
        références v{item.evaluation_version} · {item.included ? 'observations incluses' : 'aucune observation admissible'}</li>)}</ul>}
      {preview.send_blocker && <p>{preview.send_blocker}</p>}
    </div></div>}
    <div className="row">
      <button className="primary" disabled={!ready || action.loading || !!preview?.send_blocker}>
        {preview ? qualification ? 'Lancer l’essai de synthèse fictive' : 'Lancer la rédaction de la synthèse' : 'Préparer l’aperçu de la synthèse'}</button>
      {preview && <button type="button" onClick={() => setPreview(undefined)}>Fermer l’aperçu</button>}
    </div>
    <Feedback {...action}/>
  </form>;
}

export function StudentSummaryQualification({ info, refresh }: { info?: ProviderInfo; refresh: () => void }) {
  const action = useAction();
  const [catalog, setCatalog] = useState<{ models: string[]; revision: string | null | undefined }>();
  const [submitted, setSubmitted] = useState<{ task: Task; revision: ProviderInfo['revision'] }>();
  const status = useResource<{ task: Task | null }>(qualificationPath, 2200);
  const current = status.data?.task;
  const task = submitted && submitted.revision === info?.revision && submitted.task.id > (current?.id ?? 0)
    ? submitted.task : current;
  const qualified = Object.entries(info?.qualified ?? {}).filter(([, record]) => record.student_summary).map(([model]) => model);
  const models = catalog?.revision === info?.revision ? (catalog?.models ?? []).filter(model => !qualified.includes(model)) : [];
  return <Section title="Qualification de la synthèse d’élève">
    <div className="form-stack">
      <p>Une demande textuelle sur données fictives vérifie la rédaction de retours étayés pour plusieurs évaluations. Cet essai est distinct de la qualification du bilan de copie.</p>
      {!!qualified.length && <p>Modèles qualifiés pour le projet actif · {qualified.join(', ')}</p>}
      <div className="row"><button type="button" disabled={!info?.configured || action.loading} onClick={() => void action.run(async () => {
        const result = await api<{ models: (string | { id: string })[] }>('/providers/openai/models');
        setCatalog({ models: result.models.map(item => typeof item === 'string' ? item : item.id).sort(), revision: info?.revision });
      })}>Charger les modèles de synthèse accessibles</button></div>
      {!!models.length && <PreflightForm key={catalog?.revision} qualification path={qualificationPath} models={models}
        task={task} launch={job => { setSubmitted({ task: job, revision: info?.revision }); status.refresh(); refresh(); }}/>}
      <TaskStatus task={task}/>
      <Feedback error={action.error || status.error}/>
    </div>
  </Section>;
}

function SourceLinks({ sources }: { sources: Source[] }) {
  return <ul className="plain-list">{sources.map(item => <li key={item.observation_id}>
    <a href={`#/copies/${item.copy_id}/validation`} className="text-link">{item.observation_id} · {item.question} · {item.criterion_id} · instantané {item.snapshot_id}</a>
  </li>)}</ul>;
}

function ReviewDraft({ draft, version, path, refresh }: { draft: Draft; version: number; path: string; refresh: () => void }) {
  const action = useAction();
  const [text, setText] = useState(draft.sections.map(section => section.text).join('\n\n'));
  const readings = draft.sections.flatMap(section => section.evidence.map(evidence => evidence.observation_id));
  return <div className="form-stack">
    <h3>Brouillon de suivi · {draft.model}</h3>
    <SourceLinks sources={draft.sources.filter(source => readings.includes(source.observation_id))}/>
    {draft.state === 'stale' && <p>Les observations ont changé. Préparez une nouvelle synthèse.</p>}
    {draft.state === 'accepted' && <p>Le brouillon a été relu. Le texte retenu est affiché ci-dessus.</p>}
    {draft.state === 'pending' && <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      void action.run(async () => {
        await api(path, 'PUT', { job_id: draft.job_id, version, text });
        refresh();
      }, 'Texte retenu dans le dossier.');
    }}><label>Texte de synthèse à retenir<textarea value={text} rows={6} maxLength={6000} required
      onChange={event => setText(event.target.value)}/></label>
      <button className="primary" disabled={action.loading || !text.trim()}>{version ? 'Retenir et remplacer la synthèse' : 'Retenir la synthèse'}</button>
    </form>}
    <Feedback {...action}/>
  </div>;
}

export function StudentSummary({ studentId, evaluations }: { studentId: number; evaluations: Evaluation[] }) {
  const path = `/students/${studentId}/summary`;
  const [submitted, setSubmitted] = useState<Task>();
  const status = useResource<Summary>(path, 2400);
  const project = useResource<{ openai: ProviderInfo }>('/providers', 6000);
  const models = Object.entries(project.data?.openai.qualified ?? {}).filter(([, record]) => record.student_summary).map(([model]) => model);
  const data = status.data;
  const task = submitted && submitted.id > (data?.task?.id ?? 0) ? submitted : data?.task;
  return <Section title="Synthèse rédigée de l’élève">
    <div className="form-stack">
      <p>La synthèse demande des preuves validées sur au moins deux évaluations. Les observations et agrégats locaux restent consultables indépendamment du fournisseur.</p>
      {data?.accepted && <div className="form-stack">
        <h3>Texte retenu · version {data.accepted.version}</h3>
        {data.accepted.state === 'stale' && <Tag tone="warn">Ancien · observations modifiées</Tag>}
        <div className="reference-text">{data.accepted.text}</div><SourceLinks sources={data.accepted.sources}/>
      </div>}
      {data?.draft && <ReviewDraft key={data.draft.job_id} draft={data.draft} version={data.accepted?.version ?? 0} path={path} refresh={status.refresh}/>}
      {models.length ? <PreflightForm key={project.data?.openai.revision} path={path} models={models} evaluations={evaluations}
        task={task} launch={job => { setSubmitted(job); status.refresh(); }}/>
        : <div><ButtonLink to="/parametres">Qualifier la synthèse d’élève dans Paramètres</ButtonLink></div>}
      <TaskStatus task={task}/><Feedback error={status.error || project.error}/>
    </div>
  </Section>;
}
