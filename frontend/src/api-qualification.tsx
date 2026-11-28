import { useState } from 'react';
import { api, apiRoot, ApiError } from './api.ts';
import { Feedback, Section, Tag, useAction, useResource } from './ui.tsx';
import type { ProviderInfo } from './types.ts';

type CampaignScope = 'core' | 'verification' | 'structured';
type CaseDetails = {
  support: {id: string; kind: 'image' | 'transcription' | 'decisions'; text: string; sha256: string};
  references: {role: string; text: string}[]; reference_version?: number | null; reference_sha256?: string | null;
  prompt_version: string; schema_version: string; oracle_sha256: string; prompt_sha256: string; schema_sha256: string;
  review: {before: string; after: string}; expected: {criterion_id: string; points: string; quote: string}[];
};
type Operation = { kind: 'read' | 'grade' | 'feedback' | 'verify'; fixture: 'math' | 'python' | 'python-partial' | 'math-verification' | 'math-structured-rubric'; reserve: string;
  maximum_images: number; dependency?: string | null; case: CaseDetails; pricing?: { cost_usd: string | null; source?: string; checked_at?: string;
    mode?: string; unavailable_reason?: string; assumptions?: { input_text_tokens: number; image_tokens: (number | null)[] } } };
type Preview = { token: string; nonce: string; account: string; model: string; ceiling: string; reserve: string;
  campaign: CampaignScope; nominal_operations: number;
  max_sends: number; max_output_tokens_per_request: number; operations: Operation[];
  reused: (Pick<Operation, 'kind' | 'fixture' | 'case'> & { job_id: number })[]; estimated_cost?: string | null;
  send_blocker?: string | null; current_budget: { limit: string; used: string; reserved: string; unknown_attempts: number } };
type Result = { id: number; model: string; fixture: Operation['fixture']; capability: Operation['kind']; state: string;
  attempts_sent?: number | null;
  case?: CaseDetails | null; observations?: {criterion_id: string; points: string | null; quote: string | null; observation: string}[] | null;
  request_id?: string; response_id?: string; reported_model?: string; error?: string; verified: boolean;
  usage?: { input_tokens?: number; output_tokens?: number; total_tokens?: number }; estimated_consumption: string;
  calculated_cost_usd?: string | null; consumption_unknown?: boolean; drafts?: { annotations: { criterion_id: string; text: string }[];
    appreciation?: { text: string } | null; summary?: { text: string } | null } };
type Campaign = { jobs: Result[]; campaign: CampaignScope; current_project?: boolean };
const endpoint = '/providers/openai/qualification';
const stateLabels: Record<string, string> = { queued: 'En file', running: 'En cours', succeeded: 'Réponse enregistrée',
  failed: 'Échec', outcome_unknown: 'Réponse non confirmée', paused: 'En pause', cancelled: 'Annulé' };
const fixtureLabels = { math: 'Mathématiques', python: 'Python', 'python-partial': 'Copie fictive Python à points partiels',
  'math-verification': 'Copie fictive de mathématiques à points partiels',
  'math-structured-rubric': 'Copie fictive avec barème JSON et crédit partiel' };
const capabilityLabels = { read: 'Lecture d’image', grade: 'Correction structurée', feedback: 'Brouillons pédagogiques structurés',
  verify: 'Seconde analyse indépendante' };
const supportLabels = { image: 'Image fictive imprimée', transcription: 'Transcription fictive', decisions: 'Décisions fictives' };

function ReferenceCase({ detail, fixture }: { detail: CaseDetails; fixture: Operation['fixture'] }) {
  const image = detail.support.kind === 'image' ? `${apiRoot}${endpoint}/support/${fixture}/${detail.support.sha256}` : undefined;
  return <details className="details-block"><summary>Support, références et revues</summary>
    <p>{supportLabels[detail.support.kind]} · <code>{detail.support.id}</code></p>
    {image && <a href={image} target="_blank" rel="noreferrer" className="text-link">Ouvrir l’image de l’aperçu</a>}
    <pre>{detail.support.text}</pre>
    {detail.references.map(item => <div key={item.role + item.text}><strong>{item.role}</strong><pre>{item.text}</pre></div>)}
    <p>{detail.reference_version != null ? `Références fictives v${detail.reference_version} · ` : ''}
      Consignes API v{detail.prompt_version} · Contrat de réponse v{detail.schema_version}</p>
    <details><summary>Empreintes de version</summary><ul>
      <li>Support <code>{detail.support.sha256}</code></li>
      {detail.reference_sha256 && <li>Références <code>{detail.reference_sha256}</code></li>}
      <li>Résultat attendu <code>{detail.oracle_sha256}</code></li>
      <li>Consignes <code>{detail.prompt_sha256}</code></li>
      <li>Contrat de réponse <code>{detail.schema_sha256}</code></li>
    </ul></details>
    <p><strong>Avant lancement.</strong> {detail.review.before}</p>
    <p><strong>Après résultat.</strong> {detail.review.after}</p>
  </details>;
}

function ResultComparison({ detail, observations }: { detail: CaseDetails; observations: NonNullable<Result['observations']> }) {
  return <details className="details-block"><summary>Comparer à la référence fictive</summary>
    <ul>{detail.expected.map(expected => {
      const actual = observations.find(item => item.criterion_id === expected.criterion_id);
      const same = actual?.points != null && Number(actual.points) === Number(expected.points) && actual.quote?.includes(expected.quote);
      return <li key={expected.criterion_id}><strong>{expected.criterion_id}</strong> · {same ? 'Crédit et citation concordants' : 'À examiner'}
        <small>Attendu {expected.points} · « {expected.quote} »</small>
        <small>{actual ? `Proposé ${actual.points ?? 'indéterminé'}${actual.quote ? ` · « ${actual.quote} »` : ''}` : 'Proposition manquante'}</small>
        {actual?.observation && <small>{actual.observation}</small>}</li>;
    })}</ul>
    <p>La comparaison concerne le crédit et la citation du cas fictif. Relisez le raisonnement avant tout arbitrage pédagogique.</p>
  </details>;
}

export function ApiQualification({ info, refresh }: { info?: ProviderInfo; refresh: () => void }) {
  const action = useAction();
  const [models, setModels] = useState<string[]>([]);
  const [revision, setRevision] = useState<string>();
  const [model, setModel] = useState('');
  const [ceiling, setCeiling] = useState('5');
  const [allowance, setAllowance] = useState('1');
  const [preview, setPreview] = useState<Preview>();
  const [scope, setScope] = useState<CampaignScope>('core');
  const campaign = useResource<Campaign>(endpoint + (scope === 'core' ? '' : `?campaign=${scope}`), 2000);
  const current = campaign.data?.campaign === scope ? campaign.data : undefined;
  const jobs = current?.jobs ?? [];
  const active = jobs.some(job => ['queued', 'running', 'paused', 'pausing', 'cancelling'].includes(job.state));
  const selected = revision === info?.revision;
  const payload = { model, ceiling: ceiling.replace(',', '.'), allowance: allowance.replace(',', '.'), campaign: scope };
  const stillQuoted = selected ? preview : undefined;

  const qualifications = current?.current_project === true && jobs[0] ? info?.qualified?.[jobs[0].model] : undefined;

  return <Section title="Essais avec OpenAI Responses API" actions={<Tag>Supports fictifs</Tag>}>
    <div className="form-stack">
      <label>Fonctions à essayer<select value={scope} disabled={action.loading} onChange={event => {
        setScope(event.target.value as CampaignScope); setPreview(undefined); action.setError('');
      }}>
        <option value="core">Lecture, correction et retours de copie</option>
        <option value="verification">Seconde analyse indépendante</option>
        <option value="structured">Correction et seconde analyse avec barème JSON</option>
      </select></label>
      {scope === 'core' ? <p>L’essai comprend deux lectures d’image, deux corrections après vérification des transcriptions fictives et la rédaction
        d’annotations, d’une appréciation et d’un bilan pour une copie fictive Python à points partiels.</p>
        : scope === 'verification' ? <p>Un envoi de texte réexamine à l’aveugle deux critères d’une copie fictive de mathématiques à points partiels. L’essai de correction se fait séparément.</p>
        : <p>Deux envois textuels utilisent le cas fictif d’une équation à deux racines. Ils couvrent séparément la correction et la seconde analyse avec les statuts, les preuves et les crédits du contrat de barème JSON.</p>}
      <div className="row">
        <button type="button" disabled={!info?.configured || !info.revision || action.loading || active}
          onClick={() => void action.run(async () => {
            const catalog = await api<{ models: (string | { id: string })[] }>('/providers/openai/models');
            setModels(catalog.models.map(item => typeof item === 'string' ? item : item.id).sort());
            setModel(''); setRevision(info?.revision ?? undefined); setPreview(undefined);
          })}>Charger les modèles accessibles</button>
        {!info?.configured && <span>Enregistrez la clé du projet ci-dessus.</span>}
        {info?.configured && !selected && models.length > 0 && <span>Le projet a changé. Rechargez les modèles.</span>}
      </div>
      <form className="form-stack" onSubmit={event => {
        event.preventDefault();
        if (!selected || active || !model) return;
        void action.run(async () => {
          if (!stillQuoted) {
            setPreview(await api<Preview>(endpoint + '/preview', 'POST', payload));
            refresh();
          }
          else if (stillQuoted.max_sends && !stillQuoted.send_blocker) {
            try {
              await api(endpoint, 'POST', { ...payload, nonce: stillQuoted.nonce, token: stillQuoted.token });
              setPreview(undefined); campaign.refresh(); refresh();
            } catch (error) {
              if (error instanceof ApiError && error.status === 409) setPreview(undefined);
              throw error;
            }
          }
        });
      }}>
        <div className="fields">
          <label>Modèle à essayer<select required value={model} disabled={!selected || active} onChange={event => {
            setModel(event.target.value); setPreview(undefined);
          }}><option value="">Choisir un modèle accessible</option>{models.map(item => <option key={item}>{item}</option>)}</select></label>
          <label>Plafond local de l’essai (USD)<input inputMode="decimal" value={ceiling} maxLength={6} required
            disabled={active} onChange={event => { setCeiling(event.target.value); setPreview(undefined); }}/></label>
          <label>Montant à prévoir pour l’essai (USD)<input inputMode="decimal" value={allowance} maxLength={6} required
            disabled={active} onChange={event => { setAllowance(event.target.value); setPreview(undefined); }}/></label>
        </div>
        <p className="hint">Le montant prévu se répartit entre les opérations à envoyer. Les reçus indiquent l’usage déclaré par le service.
          Le coût facturé et le solde de l’organisation sont disponibles dans Facturation API.</p>
        {stillQuoted && <div className="notice caution" role="status"><div>
          <strong>{stillQuoted.operations.length} opération(s) prévue(s) · {stillQuoted.max_sends} tentative(s) maximum</strong>
          <p>Périmètre nominal de cet essai · {stillQuoted.nominal_operations} opération(s). Un lancement autorise les seuls départs affichés.</p>
          <p>OpenAI Responses API · {stillQuoted.account} · {stillQuoted.model} · plafond local {stillQuoted.ceiling} USD</p>
          <p>Montant prévu {stillQuoted.reserve} USD · coût estimé {stillQuoted.estimated_cost == null ? 'indisponible' : `${stillQuoted.estimated_cost} USD`}</p>
          <p>Avant lancement · plafond actif {stillQuoted.current_budget.limit} USD · déjà imputés {stillQuoted.current_budget.used} USD ·
            prévus pour les envois en attente {stillQuoted.current_budget.reserved} USD · réponses non confirmées {stillQuoted.current_budget.unknown_attempts}</p>
          <ul>{stillQuoted.operations.map(step => <li key={step.kind + step.fixture}>
            {capabilityLabels[step.kind]} · {fixtureLabels[step.fixture]} · {step.maximum_images ? 'une image fictive'
              : step.kind === 'feedback' ? 'décisions retenues et preuves écrites' : 'transcription vérifiée, sujet, corrigé et barème'}
            {' · '}{step.reserve} USD réservés · {step.pricing?.cost_usd == null ? 'estimation indisponible' : `estimation ${step.pricing.cost_usd} USD`}
            {step.dependency && <small>La correction attend la vérification de la lecture du même témoin.</small>}
            {step.pricing?.source && <small><a href={step.pricing.source} target="_blank" rel="noreferrer">Tarif officiel</a> · {step.pricing.mode} · {step.pricing.checked_at}
              {step.pricing.unavailable_reason && ` · ${step.pricing.unavailable_reason}`}
              {step.pricing.assumptions && ` · ${step.pricing.assumptions.input_text_tokens} jetons texte estimés`}
              {step.pricing.assumptions?.image_tokens.map((tokens, index) => <span key={index}>
                {' · '}{tokens === null ? 'jetons image inconnus' : `${tokens} jetons image estimés`}</span>)}</small>}
            <ReferenceCase detail={step.case} fixture={step.fixture}/></li>)}</ul>
          {!!stillQuoted.reused?.length && <ul aria-label="Preuves déjà obtenues">{stillQuoted.reused.map(step =>
            <li key={step.job_id}>{capabilityLabels[step.kind]} · {fixtureLabels[step.fixture]} · reçu conservé
              <details><summary>Détails techniques</summary><p>Identifiant local <code>{step.job_id}</code></p></details>
              <ReferenceCase detail={step.case} fixture={step.fixture}/></li>)}</ul>}
          <p>Sortie plafonnée à {stillQuoted.max_output_tokens_per_request} jetons par envoi.</p>
          {stillQuoted.send_blocker && <p>{stillQuoted.send_blocker}</p>}
        </div></div>}
        <div className="row">
          <button className="primary" disabled={!selected || !model || !info?.configured || action.loading || active || stillQuoted?.max_sends === 0 || Boolean(stillQuoted?.send_blocker)}>
            {stillQuoted ? (stillQuoted.max_sends === 1 ? 'Lancer l’opération fictive' : `Lancer les ${stillQuoted.max_sends} opérations fictives`) : 'Préparer l’aperçu de l’essai'}</button>
          {stillQuoted && <button type="button" onClick={() => setPreview(undefined)}>Fermer l’aperçu</button>}
        </div>
      </form>
      <Feedback error={action.error || campaign.error}/>
      {!!jobs.length && <>
        <h3>Dernier essai API</h3>
        {current?.current_project === false && <p>Ces reçus appartiennent à un projet précédent.</p>}
        <div className="table-wrap"><table>
          <thead><tr><th>Opération</th><th>État</th><th>Modèle et reçu</th><th>Consommation</th></tr></thead>
          <tbody>{jobs.map(job => <tr key={job.id}>
            <td>{fixtureLabels[job.fixture]} · {capabilityLabels[job.capability]}</td>
            <td>{stateLabels[job.state] ?? job.state}{job.verified && ' · Résultat conforme au cas de référence'}
              {job.attempts_sent != null && <small>{job.attempts_sent} tentative(s) envoyée(s)</small>}
              {job.error && <small>{job.error}</small>}
              {job.case && <ReferenceCase detail={job.case} fixture={job.fixture}/>}
              {job.case?.expected.length && job.observations ? <ResultComparison detail={job.case} observations={job.observations}/> : null}</td>
            <td>{job.reported_model ?? job.model}
              {(job.response_id || job.request_id) && <details><summary>Détails techniques</summary>
                <small>Réponse {job.response_id ?? '—'} · Envoi {job.request_id ?? '—'}</small>
              </details>}</td>
            <td>{job.usage ? `${job.usage.input_tokens ?? '—'} entrée / ${job.usage.output_tokens ?? '—'} sortie` : 'Jetons inconnus'}
              <small>{job.estimated_consumption} USD imputés au budget local · coût calculé {job.calculated_cost_usd == null ? 'indisponible' : `${job.calculated_cost_usd} USD`}</small>
              {job.consumption_unknown && <small>Montant engagé à confirmer</small>}</td>
          </tr>)}</tbody>
        </table></div>
        {scope === 'structured' ? <p>{qualifications?.grade_structured ? 'Correction avec barème JSON qualifiée' : 'Correction avec barème JSON en attente'} ·
          {' '}{qualifications?.verify_structured ? 'Seconde analyse avec barème JSON qualifiée' : 'Seconde analyse avec barème JSON en attente'}</p>
          : scope === 'verification' ? <p>{qualifications?.verify ? 'Seconde analyse qualifiée pour ce projet et ce modèle' : 'Seconde analyse en attente'}</p>
          : <p>Capacités disponibles pour ce projet et ce modèle · {qualifications?.read
          ? 'Lecture d’image qualifiée' : 'Lecture d’image en attente'} · {qualifications?.grade
          ? 'Correction structurée qualifiée' : 'Correction structurée en attente'} · {qualifications?.feedback
          ? 'Brouillons de copie qualifiés' : 'Brouillons de copie en attente'}</p>}
        {jobs.filter(job => job.verified && job.drafts).map(job => <details key={job.id}>
          <summary>Brouillons de la copie d’essai</summary>
          <ul>{job.drafts?.annotations.map((item, index) => <li key={index}>{item.criterion_id} · {item.text}</li>)}</ul>
          <p>{job.drafts?.appreciation?.text}</p><p>{job.drafts?.summary?.text}</p>
          <p>En usage quotidien, les annotations, l’appréciation et le bilan de copie passent par la revue et la validation avant export.</p>
        </details>)}
        <p className="hint">Si le service ne confirme pas la réponse, le reçu et le montant engagé restent consultables. Vous décidez de tout nouvel envoi.</p>
      </>}
    </div>
  </Section>;
}
