import { useState } from 'react';
import { ClipboardCheck, Sparkles } from 'lucide-react';
import { api } from './api.ts';
import { batchValidationVersions, copyStatus, formatScore, grade } from './logic.ts';
import { ButtonLink, Feedback, Section, Tag, useAction, useResource } from './ui.tsx';
import type { Providers } from './settings.tsx';
import type { AssessmentData, Copy } from './types.ts';

type ValidationResult = { completed: { copy_id: number; snapshot_id: number }[]; skipped: { copy_id: number; reason: string }[] };
export type PreflightScope = {
  workspace: { id: number; name: string };
  assessment: { id: number; title: string; version: number };
};
export type PreflightCopy = {
  copy_id: number; condition_version: number; variant: string; criteria: string[];
  copy_version?: number; reference_version?: number; page_ids?: string[]; region_ids?: string[];
  operation?: string; reserve?: string; reused_job_id?: number;
  visual_evidence?: { region_id: string; page_id: string; image_index: number }[];
  visual_review_criteria?: string[];
  reference_review_criteria?: string[];
  verification?: { copy_version: number; reference_version: number; question: string };
  pricing?: { cost_usd: string | null; source: string; checked_at: string; unavailable_reason?: string };
};
type BatchPreview = { tasks: number; pages: number; criteria: number; provider: string; model: string; estimate: string;
  budget: { remaining?: string; limit?: string }; account: { label: string; stamp: string | null }; data_categories: string[];
  maximum_sends?: number; preview_token?: string; preview_nonce?: string; send_blocker?: string;
  scope?: PreflightScope; planned?: PreflightCopy[]; cost_estimate?: string | null;
  excluded?: { copy_id: number; reason: string }[] };
type JobKind = 'read' | 'grade' | 'verify' | 'feedback';
const verificationReasons = {
  unknown_method: 'Méthode inconnue',
  reference_conflict: 'Contradiction entre corrigé et copie',
  insufficient_evidence: 'Preuve insuffisante',
  scoring_disagreement: 'Désaccord sur la notation',
  high_impact_doubt: 'Doute à fort impact',
};
const prerequisites: Record<string, string> = {
  read: 'Lecture · attribution et masquage des pages confirmés',
  grade: 'Correction · lecture validée et références courantes',
  verify: 'Seconde analyse · preuve relue et motif sélectionné',
  feedback: 'Brouillons · décisions retenues et preuves relues',
};

function copyLabel(data: AssessmentData, copy: Copy) {
  const student = data.roster.find(item => item.id === copy.student_id);
  return student ? `${student.prenom} ${student.nom} · ${student.student_id}` : `Copie ${copy.id}`;
}
function toggle(selected: Set<number> | undefined, id: number, initial: number[]) {
  const values = new Set(selected ?? initial);
  if (values.has(id)) values.delete(id);
  else values.add(id);
  return values;
}

export function PreflightDetails({ scope, copies }: { scope?: PreflightScope; copies?: PreflightCopy[] }) {
  return <>
    {scope && <p>{scope.workspace.name} · {scope.assessment.title} · Évaluation v{scope.assessment.version}</p>}
    {!!copies?.length && <ul className="plain-list" aria-label="Copies retenues">{copies.map(item =>
      <li key={item.copy_id}>Copie {item.copy_id} · lecture v{item.copy_version ?? item.verification?.copy_version}
        {' · barème v'}{item.reference_version ?? item.verification?.reference_version}
        {' · aménagements v'}{item.condition_version} · variante {item.variant}
        {!!item.page_ids?.length && <div>Pages JPEG · {item.page_ids.join(', ')}</div>}
        {!!item.region_ids?.length && <div>Régions de preuve · {item.region_ids.join(', ')}</div>}
        {!!item.visual_evidence?.length && <div>Extraits JPEG masqués · {item.visual_evidence.map(evidence =>
          `image ${evidence.image_index}, région ${evidence.region_id}, page ${evidence.page_id}`).join(' · ')}</div>}
        {!!item.visual_review_criteria?.length && <div>Critères visuels en attente de masquage · {item.visual_review_criteria.join(', ')}</div>}
        {!!item.reference_review_criteria?.length && <div>Critères en attente d’arbitrage des références · {item.reference_review_criteria.join(', ')}</div>}
        {item.operation && <div>{prerequisites[item.operation]} · {item.reused_job_id
          ? `Analyse déjà confirmée n° ${item.reused_job_id} · montant supplémentaire prévu 0 USD`
          : `Montant prévu sur le budget · ${item.reserve} USD`}</div>}
        {item.pricing?.cost_usd && <div>Estimation tarifaire · {item.pricing.cost_usd} USD</div>}
        {!!item.criteria.length && <div>Critères · {item.criteria.join(', ')}</div>}</li>)}</ul>}
  </>;
}

export function PreflightTariff({ estimate, copies }: { estimate?: string | null; copies?: PreflightCopy[] }) {
  const pricing = copies?.find(item => item.pricing)?.pricing;
  if (!pricing) return null;
  const reason = copies?.find(item => item.pricing?.unavailable_reason)?.pricing?.unavailable_reason;
  return <p>{estimate === null ? `Estimation tarifaire indisponible. ${reason ?? ''}` :
    `Estimation tarifaire de ${formatScore(estimate)} USD.`}
    {' '}<a className="text-link" href={pricing.source} target="_blank" rel="noreferrer">Tarifs relevés le {pricing.checked_at} ↗</a></p>;
}

export function BatchValidate({ data, refresh }: { data: AssessmentData; refresh: () => void }) {
  const action = useAction();
  const [selection, setSelection] = useState<Set<number>>();
  const [result, setResult] = useState<ValidationResult>();
  const ready = batchValidationVersions(data.copies);
  const candidates = data.copies.filter(copy => copy.id in ready);
  const ids = candidates.map(copy => copy.id);
  const versions = batchValidationVersions(candidates, selection);
  const count = Object.keys(versions).length;
  const waiting = data.copies.filter(copy => !copy.finalized && !(copy.id in ready));
  function label(id: number) {
    const copy = data.copies.find(item => item.id === id);
    return copy ? copyLabel(data, copy) : `Copie ${id}`;
  }
  return <Section title="Validation de plusieurs copies" actions={<Tag>{candidates.length} prête(s)</Tag>}>
    <div className="form-stack">
      {candidates.length ? <>
        <div className="choice-list" aria-label="Copies prêtes à valider">
          {candidates.map(copy => <label key={copy.id} className="check">
            <input type="checkbox" checked={selection ? selection.has(copy.id) : true} onChange={() => setSelection(values => toggle(values, copy.id, ids))}/>
            <span>{copyLabel(data, copy)}</span><strong>{grade(copy.score)} / 20</strong>
          </label>)}
        </div>
        <button type="button" className="primary" disabled={!count || action.loading} onClick={() => {
          if (!window.confirm(`Valider les ${count} copie(s) sélectionnée(s) ?`)) return;
          void action.run(async () => {
            setResult(await api<ValidationResult>(`/assessments/${data.assessment.id}/finalize`, 'POST', { versions }));
            refresh();
          });
        }}><ClipboardCheck size={17}/> Valider la sélection</button>
      </> : <p className="hint">Les copies prêtes à valider apparaissent ici.</p>}
      {!!waiting.length && <details><summary>{waiting.length} copie(s) à examiner</summary><ul className="plain-list">
        {waiting.map(copy => <li key={copy.id}><a className="text-link" href={`#/copies/${copy.id}/validation`}>{copyLabel(data, copy)}</a> · {copyStatus(copy)}</li>)}
      </ul></details>}
      {result && <div className="notice success" role="status">
        <div><strong>{result.completed.length} copie(s) validée(s), {result.skipped.length} à examiner.</strong>
          {!!result.skipped.length && <ul>{result.skipped.map(copy => <li key={copy.copy_id}>{label(copy.copy_id)} · {copy.reason}</li>)}</ul>}
        </div>
      </div>}
      <Feedback {...action}/>
    </div>
  </Section>;
}

export function BatchAssist({ data, mode }: { data: AssessmentData; mode: 'lecture' | 'correction' }) {
  const resource = useResource<Providers>('/providers');
  const action = useAction();
  const [kind, setKind] = useState<JobKind>(mode === 'lecture' ? 'read' : 'grade');
  const [provider, setProvider] = useState<'openai' | 'chatgpt'>('openai');
  const [chosenModel, setModel] = useState<string>();
  const [estimate, setEstimate] = useState('');
  const [question, setQuestion] = useState('');
  const [criterion, setCriterion] = useState('');
  const [reason, setReason] = useState('');
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [review, setReview] = useState<{ key: string; preview: BatchPreview }>();
  const structured = !!data.assessment.structured_rubric && (kind === 'grade' || kind === 'verify');
  const capability = structured ? (kind === 'grade' ? 'grade_structured' : 'verify_structured') : kind;
  const info = resource.data?.[provider];
  const models = Object.entries(info?.qualified ?? {}).filter(([, capabilities]) => Boolean(capabilities[capability]));
  const preferred = kind === 'feedback' ? null : info?.default_models?.[kind]?.model;
  const model = chosenModel ?? (models.some(([id]) => id === preferred) ? preferred ?? '' : '');
  const candidates = data.copies.filter(copy => copy.attendance === 'present' && Boolean(copy.page_ids?.length) &&
    (kind === 'verify' || kind === 'feedback' || !copy.finalized) && (provider !== 'openai' || copy.student_id !== null));
  const questions = [...new Set(data.assessment.rubric.map(criterion => criterion.question))];
  const entries = candidates.filter(copy => selected.has(copy.id)).map(copy => ({ copy_id: copy.id, version: copy.version }));
  const payload = { kind, model, provider, estimate: estimate.trim().replace(',', '.'), entries,
    ...(question && (kind === 'grade' || kind === 'verify') ? { question } : {}),
    ...(kind === 'verify' ? { verification_reason: reason, criterion_id: criterion || null } : {}) };
  const key = JSON.stringify(payload);
  const preview = review?.key === key ? review.preview : undefined;
  const endpoint = `/assessments/${data.assessment.id}/jobs`;
  const available = Object.values(resource.data?.openai?.qualified ?? {}).some(result => Boolean(result[capability])) ||
    !structured && Object.values(resource.data?.chatgpt?.qualified ?? {}).some(result => Boolean(result[capability]));
  if (!resource.data || !data.copies.length) return null;
  return <Section title="Assistance par lot">
    <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      void action.run(async () => {
        if (!preview) {
          const result = await api<BatchPreview>(endpoint + '/preview', 'POST', payload);
          setReview({ key, preview: result });
        } else {
          try {
            const result = await api<{ jobs: unknown[] }>(endpoint, 'POST', {
              ...payload, account_stamp: preview.account.stamp, preview_token: preview.preview_token, preview_nonce: preview.preview_nonce,
            });
            setSelected(new Set()); setReview(undefined);
            if (result.jobs.length !== preview.tasks) throw new Error('La file contient un nombre d’analyses inattendu. Vérifiez-la avant de relancer.');
          } catch (error) {
            if (typeof error === 'object' && error && 'status' in error && error.status === 409) setReview(undefined);
            throw error;
          }
        }
      }, preview ? `Suivi disponible pour ${preview.tasks} ${preview.tasks === 1 ? 'analyse' : 'analyses'}.` : 'Aperçu prêt à relire.');
    }}>
      {mode === 'correction' && <label>Analyse<select aria-label="Type d’analyse" value={kind} onChange={e => {
        setKind(e.target.value as JobKind); setModel(undefined); setReview(undefined);
      }}><option value="grade">Correction</option><option value="verify">Seconde analyse</option>
        {provider === 'openai' && <option value="feedback">Annotations, appréciation et bilan</option>}</select></label>}
      {available || kind === 'verify' ? <>
        <div className="fields">
          <label>Connexion<select value={provider} onChange={e => { setProvider(e.target.value as 'openai' | 'chatgpt'); setModel(undefined); }}>
            <option value="openai">OpenAI Responses API</option><option value="chatgpt" disabled={structured || kind === 'feedback' || Boolean(resource.data.chatgpt?.plan_trial)}>Sign in with ChatGPT</option>
          </select></label>
          {kind === 'verify' && !models.length
            ? <label>Modèle envisagé<input required maxLength={180} value={model} onChange={e => setModel(e.target.value)}/></label>
            : <label>Modèle qualifié<select aria-label="Modèle qualifié" required value={model} onChange={e => setModel(e.target.value)}>
              <option value="">Sélectionner</option>{models.map(([id]) => <option key={id}>{id}</option>)}
            </select></label>}
          <label>Montant à prévoir par copie (USD)<input inputMode="decimal" value={estimate} onChange={e => setEstimate(e.target.value)} required/></label>
          {(kind === 'grade' || kind === 'verify') && !!questions.length && <label>Question<select aria-label="Question du lot" value={question} required={kind === 'verify'} onChange={e => { setQuestion(e.target.value); setCriterion(''); }}>
            <option value="">{kind === 'verify' ? 'Choisir une question' : 'Toutes les questions'}</option>{questions.map(q => <option key={q}>{q}</option>)}
          </select></label>}
          {kind === 'verify' && <>
            <label>Motif de la seconde analyse<select aria-label="Motif de la seconde analyse" required value={reason} onChange={e => setReason(e.target.value)}>
              <option value="">Choisir le motif</option>
              {Object.entries(verificationReasons).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select></label>
            {question && <label>Critère à réexaminer<select aria-label="Critère à réexaminer" value={criterion} onChange={e => setCriterion(e.target.value)}>
              <option value="">Tous les critères de la question</option>
              {data.assessment.rubric.filter(item => item.question === question).map(item =>
                <option key={item.id} value={item.id}>{item.label} ({item.id})</option>)}
            </select></label>}
          </>}
        </div>
        {candidates.length ? <details><summary>Choisir les copies<span className="hint"> · {entries.length} sélectionnée(s)</span></summary>
          <div className="choice-list">{candidates.map(copy => <label className="check" key={copy.id}>
            <input type="checkbox" checked={selected.has(copy.id)} onChange={() => setSelected(values => toggle(values, copy.id, []))}/>{copyLabel(data, copy)}
          </label>)}</div>
        </details> : <p className="hint">Aucune copie disponible pour ce traitement. Vérifiez l’affectation et la présence des pages.</p>}
        {preview && <div className="notice caution" role="status"><div>
          <strong>{preview.tasks} {preview.tasks === 1 ? 'analyse' : 'analyses'} · {preview.pages} image(s) · {preview.criteria} critère(s)</strong><br/>
          Compte · {preview.account.label} · Modèle {preview.model}<br/>
          {preview.data_categories.join(' · ')}<br/>
          Montant total prévu de {formatScore(preview.estimate)} USD. Budget disponible {formatScore(preview.budget.remaining)} USD.
          {preview.budget.limit && <> Plafond {formatScore(preview.budget.limit)} USD.</>}
          {preview.maximum_sends !== undefined && <p><strong>{preview.maximum_sends} envoi(s) maximum</strong>
            {kind === 'verify' && <> · {verificationReasons[reason as keyof typeof verificationReasons]}</>}</p>}
          <PreflightTariff estimate={preview.cost_estimate} copies={preview.planned}/>
          <PreflightDetails scope={preview.scope} copies={preview.planned}/>
          {preview.excluded?.length ? <details><summary>{preview.excluded.length} copie(s) exclue(s)</summary>
            <ul className="plain-list">{preview.excluded.map(item =>
              <li key={item.copy_id}>Copie {item.copy_id} · {item.reason}</li>)}</ul></details> : null}
          {preview.send_blocker && <p>{preview.send_blocker}</p>}
        </div></div>}
        <div className="row">
          <button type="submit" className="primary" disabled={!model || !entries.length || entries.length > 100 || action.loading ||
            (kind === 'verify' && (!question || !reason)) || Boolean(preview && (!preview.tasks || preview.send_blocker))}><Sparkles size={16}/>{preview ? preview.tasks > 0 && preview.maximum_sends === 0 ? 'Reprendre le suivi' : 'Lancer le lot' : 'Estimer le lot'}</button>
          {preview && <button type="button" onClick={() => setReview(undefined)}>Fermer l’aperçu</button>}
          <ButtonLink to="/parametres/taches">Consulter les traitements</ButtonLink>
        </div>
      </> : <p className="hint">Qualifiez un modèle pour ce traitement dans les <a href="#/parametres" className="text-link">paramètres de connexion</a>.</p>}
      <Feedback {...action}/>
    </form>
  </Section>;
}
