import { useState } from 'react';
import { CirclePlay, Database, FlaskConical, Pause, Plus, RotateCcw, ShieldCheck, Square } from 'lucide-react';
import { api, apiRoot, ApiError, goto, ouvrirExemplePoste } from './api.ts';
import { Backups } from './backups.tsx';
import { PrivacySettings } from './privacy-settings.tsx';
import { ApiQualification } from './api-qualification.tsx';
import { StudentSummaryQualification } from './student-summary.tsx';
import { ChatGptStatus, ChatGptUsageLink, PlanTrialSetup } from './plan-trial.tsx';
import { formatScore, textDate } from './logic.ts';
import { ResidualSources } from './residual-sources.tsx';
import { ButtonLink, Download, Empty, Feedback, Heading, Loading, Section, Tag, useAction, useResource } from './ui.tsx';
import type { ChatGptInfo, Job, ProviderInfo, Workspace } from './types.ts';
import type { WorkspaceProps } from './students.tsx';

export type Providers = {
  openai?: ProviderInfo;
  chatgpt?: ChatGptInfo;
  budget?: { version: number; limit?: string; used?: string; reserved?: string; remaining?: string;
    uncertain?: string; unknown?: string; unknown_attempts?: number };
};
const stages: Record<string, string> = {
  queued: 'En file', running: 'En cours', paused: 'En pause', awaiting_review: 'À vérifier', succeeded: 'Terminé',
  failed: 'Échec', cancelled: 'Annulé', outcome_unknown: 'Réponse non confirmée', awaiting_network: 'En attente du réseau',
  pausing: 'Mise en pause', cancelling: 'Annulation en cours', budget: 'Budget insuffisant',
};
export function jobLabel(job: Job) {
  const name = job.kind ?? job.type ?? '';
  if (name === 'circuit_verify_blind') return 'Vérification à l’aveugle · poste enseignant';
  if (name === 'circuit_verify_qualification') return 'Qualification · poste enseignant';
  if (name === 'student_summary' || name === 'qualify_student_summary') {
    return name === 'student_summary' ? 'Brouillon de synthèse d’élève' : 'Qualification · synthèse d’élève';
  }
  return ({ backup_create: 'Sauvegarde chiffrée', backup_restore: 'Restauration isolée', import: 'Préparation des fichiers', prepared_import: 'Import du lot préparé', upload: 'Préparation des fichiers', read: 'Lecture assistée', grade: 'Correction assistée', verify: 'Seconde analyse', feedback: 'Propositions pédagogiques', read_local: 'Lecture hors ligne', identity_detect: 'Détection locale d’identité', assessment_zip: 'Préparation du ZIP d’évaluation', copy_pdf: 'Préparation d’un PDF de copie', image_variant: 'Aperçu d’image ajusté', math_check: 'Vérification mathématique', python_check: 'Vérification Python', qualify_read: 'Qualification · lecture', qualify_grade: 'Qualification · correction', qualify_verify: 'Qualification · vérification', qualify_feedback: 'Qualification · propositions pédagogiques' } as Record<string, string>)[name] ?? name;
}
function preparation(job: Job) {
  if (job.kind !== 'import' || !job.result || typeof job.result !== 'object' || !('preparation' in job.result)) return null;
  const progress = job.result.preparation as { pages: number; total: number | null };
  const count = progress.total === null ? String(progress.pages) : `${progress.pages} / ${progress.total}`;
  return <div>
    <span>{count} page(s) préparée(s)</span>
    {job.state === 'paused' && <small>La reprise repart du fichier source.</small>}
  </div>;
}
function TaskPriority({ priority, disabled, save }: { priority: number; disabled: boolean; save: (value: number) => void }) {
  const [draft, setDraft] = useState<string>();
  const value = draft ?? String(priority);
  return <form className="row" onSubmit={event => { event.preventDefault(); save(Number(value)); }}>
    <label className="inline-field">Priorité<input type="number" min={-100} max={100} step={1} required value={value}
      disabled={disabled} onChange={event => setDraft(event.target.value)}/></label>
    <button type="submit" className="small" disabled={disabled || !value || Number(value) === priority}>Enregistrer la priorité</button>
  </form>;
}
type ProviderReceipt = {
  date: string; attempt: number; model: string; provider: string; status: string;
  request_id?: string | null; response_id?: string | null; http_status?: number | null;
  schema_validation?: string; business_validation?: string; late?: boolean; plan_trial_attempt?: number | null;
  billing_basis?: string; local_reserved_estimate?: string; calculated_cost_usd?: string | null; billed_cost?: string | null;
  consumption?: { input_tokens?: number; output_tokens?: number; total_tokens?: number } | null;
};

function ReceiptList({ job }: { job: Job }) {
  const receipts = useResource<{ receipts: ProviderReceipt[] }>(`/jobs/${job.id}/receipts`);
  const pricing = job.pricing;
  return <div className="form-stack tight">
    {job.provider === 'openai' && <>
      {job.estimated_consumption !== undefined && <div>Imputé au budget local · <strong>{formatScore(job.estimated_consumption)} USD</strong></div>}
      {pricing && <div>
        {pricing.cost_usd === null ? pricing.unavailable_reason ?? 'Estimation tarifaire indisponible' :
          <>Estimation avant envoi · <strong>{formatScore(pricing.cost_usd)} USD</strong></>}
        {pricing.source && <> · <a className="text-link" href={pricing.source} target="_blank" rel="noreferrer">
          Tarifs relevés{pricing.checked_at ? ` le ${textDate(pricing.checked_at)}` : ''} ↗</a></>}
      </div>}
    </>}
    <Feedback error={receipts.error}/>
    {!receipts.data && !receipts.error && <Loading/>}
    {receipts.data && (receipts.data.receipts.length ? <ul className="plain-list">{receipts.data.receipts.map((receipt, index) =>
      <li key={`${receipt.attempt}:${receipt.date}:${index}`} className="form-stack tight">
        <strong>Tentative {receipt.attempt} · {receipt.model} · {textDate(receipt.date)}</strong>
        <div>{stages[receipt.status] ?? receipt.status}
          {receipt.http_status && <> · HTTP {receipt.http_status}</>}
          {receipt.late && <> · Réponse tardive</>}</div>
        {receipt.plan_trial_attempt != null && <div>Tentative {receipt.plan_trial_attempt} du lot · {receipt.billing_basis}</div>}
        {receipt.request_id && <div>Requête · <code>{receipt.request_id}</code></div>}
        {receipt.response_id && <div>Réponse · <code>{receipt.response_id}</code></div>}
        {receipt.schema_validation && <div>Schéma · {receipt.schema_validation}</div>}
        {receipt.business_validation && <div>Application · {receipt.business_validation}</div>}
        <div>{receipt.consumption ?
          <>{receipt.consumption.input_tokens ?? '—'} jetons d’entrée · {receipt.consumption.output_tokens ?? '—'} de sortie
            {receipt.consumption.total_tokens != null && <> · {receipt.consumption.total_tokens} au total</>}</> : 'Jetons inconnus'}</div>
        {receipt.provider === 'openai' && <>
          {receipt.local_reserved_estimate !== undefined && <div>Budget réservé pour cet envoi · {formatScore(receipt.local_reserved_estimate)} USD</div>}
          {receipt.calculated_cost_usd != null && <div>Coût calculé d’après les jetons · <strong>{formatScore(receipt.calculated_cost_usd)} USD</strong></div>}
          {receipt.billed_cost != null && <div>Coût facturé · {formatScore(receipt.billed_cost)} USD</div>}
        </>}
      </li>)}</ul> : <p>{job.state === 'outcome_unknown' ? 'Le fournisseur a pu recevoir la demande. Aucun reçu n’est disponible.' : 'Aucun reçu enregistré pour ce traitement.'}</p>)}
  </div>;
}

function TaskReceipts({ job }: { job: Job }) {
  const [open, setOpen] = useState(false);
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Reçus du fournisseur</summary>
    {open && <ReceiptList key={`${job.updated_at}:${job.attempt}:${job.state}`} job={job}/>}
  </details>;
}

function Tasks() {
  const jobs = useResource<Job[] | { jobs: Job[] }>('/jobs', 1600);
  const action = useAction();
  const items = Array.isArray(jobs.data) ? jobs.data : jobs.data?.jobs ?? [];
  async function control(job: Job, value: string, priority?: number) {
    await api(`/jobs/${job.id}/control`, 'POST', { action: value, priority });
    jobs.refresh();
  }
  return <Section title="Traitements et reprises">
    <Feedback error={jobs.error || action.error} message={action.message}/>
    <div className="form-stack"><p className="hint">Un envoi dont la réponse n’est pas confirmée peut avoir été facturé. Consultez les reçus et vérifiez le budget avant de renvoyer.</p></div>
    {!jobs.data && !jobs.error && <Loading/>}
    {jobs.data && (items.length ? <div className="table-wrap"><table><thead><tr><th>Traitement</th><th>État</th><th>Détail</th><th>Calculs</th></tr></thead>
      <tbody>{items.map(job => {
        const prepared = preparation(job);
        const needsPreflight = job.restored_provider_hold || job.single_send || (job.provider === 'openai' && job.state === 'outcome_unknown');
        return <tr key={job.id}><td><strong>{jobLabel(job)}</strong><small>{textDate(job.created_at)}</small>
          <details><summary>Détails techniques</summary>
            <p>{job.provider === 'openai' || job.provider === 'chatgpt' ? 'Envoi' : 'Traitement'} n° <code>{job.id}</code></p>
          </details></td>
        <td><Tag tone={job.state === 'succeeded' ? 'ready' : ['outcome_unknown', 'failed'].includes(job.state) ? 'warn' : ''}>{stages[job.state] ?? job.state}</Tag></td>
        <td>{job.error ? (typeof job.error === 'string' ? job.error : JSON.stringify(job.error)) : prepared ?? (job.progress ? `${job.progress}%` : '—')}{!prepared && job.result !== undefined && job.result !== null &&
          <details><summary>Résultat du traitement</summary><pre>{JSON.stringify(job.result, null, 2)}</pre></details>}
          {(job.provider === 'openai' || job.provider === 'chatgpt') && <TaskReceipts job={job}/>}</td>
        <td><div className="row">
          {['queued', 'running'].includes(job.state) && <button type="button" className="small" disabled={action.loading} onClick={() => void action.run(() => control(job, 'pause'))}><Pause size={14}/> Pause</button>}
          {job.state === 'paused' && !job.restored_provider_hold && <button type="button" className="small" disabled={action.loading} onClick={() => void action.run(() => control(job, 'resume'))}><CirclePlay size={14}/> Reprendre</button>}
          {['queued', 'running', 'paused', 'pausing', 'awaiting_network'].includes(job.state) && <button type="button" className="small" disabled={action.loading} onClick={() => void action.run(() => control(job, 'cancel'))}><Square size={14}/> Annuler</button>}
          {['failed', 'outcome_unknown'].includes(job.state) && (needsPreflight ? <small>Préparez un nouvel aperçu avant tout autre envoi.</small> : <button type="button" className="small" disabled={action.loading} onClick={() => {
            if (job.state !== 'outcome_unknown' || window.confirm('Ce traitement a peut-être déjà été facturé. Confirmer une nouvelle tentative ?')) void action.run(() => control(job, 'retry'));
          }}><RotateCcw size={14}/> Réessayer</button>)}
        </div>{job.restored_provider_hold && ['queued', 'paused'].includes(job.state) && <small>Archive restaurée. Annulez l’envoi en attente avant de préparer un nouvel aperçu.</small>}
        {['queued', 'paused'].includes(job.state) && !job.restored_provider_hold && <TaskPriority key={job.priority ?? 0} priority={job.priority ?? 0}
          disabled={action.loading} save={priority => void action.run(() => control(job, 'priority', priority))}/>}</td></tr>;
      })}</tbody></table></div> : <Empty title="Aucun traitement enregistré"/>)}
  </Section>;
}
function Budget({ providers, refresh }: { providers?: Providers; refresh: () => void }) {
  const action = useAction();
  const budget = providers?.budget;
  const trialActive = Boolean(providers?.chatgpt?.plan_trial);
  const [draft, setDraft] = useState<{ limit: string; version: number }>();
  const stale = draft !== undefined && budget !== undefined && draft.version !== budget.version;
  return <Section title="Budget local de l’API">
    <div className="form-stack">
      <p className="hint">Montants propres à cet atelier, en USD. Le montant imputé comprend les envois sans coût calculable. Le nombre de réponses non confirmées couvre les deux connexions.</p>
      <div className="report-metrics compact">
        <div><span>Plafond</span><strong>{formatScore(budget?.limit)}</strong></div>
        <div><span>Imputé localement</span><strong>{formatScore(budget?.used)}</strong></div>
        <div><span>Réservé</span><strong>{formatScore(budget?.reserved)}</strong></div>
        <div><span>Disponible</span><strong>{formatScore(budget?.remaining)}</strong></div>
        <div><span>Sans coût calculable</span><strong>{formatScore(budget?.uncertain ?? budget?.unknown)}</strong></div>
        <div><span>Réponses non confirmées</span><strong>{formatScore(budget?.unknown_attempts)}</strong></div>
      </div>
      {trialActive && <p className="hint">Le lot sur forfait ChatGPT a son propre compteur. Son budget réservé est de 0 USD.</p>}
      <form className="row" onSubmit={event => {
        event.preventDefault();
        if (!draft || stale) return;
        void action.run(async () => {
          try {
            await api('/budget', 'PUT', { provider: 'openai', limit: draft.limit.replace(',', '.'), version: draft.version });
          } catch (error) {
            if (error instanceof ApiError && error.status === 409) refresh();
            throw error;
          }
          setDraft(undefined); refresh();
        }, 'Plafond local enregistré.');
      }}><label>Nouveau plafond (USD)<input inputMode="decimal" disabled={!budget || action.loading} required
        value={draft?.limit ?? ''} onChange={event => {
          if (budget) setDraft({limit: event.target.value, version: draft?.version ?? budget.version});
        }} placeholder="2,00"/></label><button className="align-end" disabled={action.loading || stale || !draft}>Enregistrer</button></form>
      <Feedback error={action.error || (stale ? 'Le plafond local a changé. Relisez le montant actuel avant d’enregistrer.' : '')}
        message={action.message}/>
      {stale && <div><button type="button" disabled={action.loading} onClick={() => {
        setDraft({limit: draft.limit, version: budget.version}); action.setError('');
      }}>Reprendre avec la version actuelle</button></div>}
    </div>
  </Section>;
}
function DefaultModels({ providers, refresh }: { providers: Providers; refresh: () => void }) {
  const action = useAction();
  const profiles = [['read', 'lecture'], ['grade', 'correction approfondie'], ['verify', 'vérification']] as const;
  return <Section title="Modèles des prochaines analyses">
    <div className="form-stack">
      <p className="hint">Le modèle enregistré préremplit les nouvelles demandes de ce profil. Chaque capacité garde sa qualification propre et l’essai borné conserve son modèle fixé.</p>
      {(['openai', 'chatgpt'] as const).flatMap(provider => profiles.map(([capability, profile]) => {
        const saved = providers[provider]?.default_models?.[capability];
        if (!saved) return null;
        const name = provider === 'openai' ? 'OpenAI API' : 'ChatGPT';
        return <form className="row" key={`${provider}:${capability}:${saved.version}`} onSubmit={event => {
          event.preventDefault();
          const model = String(new FormData(event.currentTarget).get('model') ?? '').trim();
          void action.run(async () => {
            try {
              await api(`/providers/${provider}/default-model`, 'PUT', { capability, model: model || null, version: saved.version });
            } catch (error) {
              if (error instanceof ApiError && error.status === 409) refresh();
              throw error;
            }
            refresh();
          }, 'Modèle par défaut enregistré.');
        }}>
          <label>Modèle de {profile} · {name}<input name="model" maxLength={160} defaultValue={saved.model ?? ''}/></label>
          <button className="align-end" disabled={action.loading}>Enregistrer</button>
        </form>;
      }))}
      <Feedback {...action}/>
    </div>
  </Section>;
}
function Connections({ providers, refresh }: { providers?: Providers; refresh: () => void }) {
  const action = useAction();
  const check = useAction();
  const provider = 'chatgpt';
  const [model, setModel] = useState('');
  const [models, setModels] = useState<string[]>([]);
  const [estimate, setEstimate] = useState('');
  const [authorization, setAuthorization] = useState<{ authorization_url?: string; url?: string; verification_uri?: string; user_code?: string }>();
  const info = providers?.openai;
  const chat = providers?.chatgpt;
  const status = chat?.signin;
  const [apiRevision, setApiRevision] = useState<string>();
  const apiConflict = apiRevision !== undefined && apiRevision !== info?.revision;
  const chatAvailable = status?.state !== 'pending';
  const qualified = Boolean(Object.keys(info?.qualified ?? {}).length || Object.keys(chat?.qualified ?? {}).length);
  const accounts = chat?.accounts ?? [];
  const [capability, setCapability] = useState('');
  function chatSignIn(account_id?: string) {
    void action.run(async () => {
      setAuthorization(await api('/providers/chatgpt/signin', 'POST', account_id ? { account_id } : {})); refresh();
    });
  }
  async function changeConnection(values: object, revision: string | null | undefined) {
    if (!revision) throw new Error('Actualisez la configuration de la connexion.');
    try {
      await api('/providers', 'PUT', { ...values, revision });
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) refresh();
      throw error;
    }
    refresh();
  }
  return <>
    <Section title="Connexions à l’IA" actions={<Tag tone={qualified ? 'ready' : ''}>{qualified ? 'Qualification enregistrée' : 'Qualification en attente'}</Tag>}>
      <div className="form-stack">
        <h3>OpenAI Responses API</h3>
        <p className="hint">{info?.configured ? `Clé enregistrée côté serveur. Projet : ${info.project || 'inconnu'}.` : 'Ajoutez la clé d’un projet API pour utiliser ce connecteur.'} Solde : {formatScore(info?.balance ?? 'inconnu')}.</p>
        <form className="form-stack" onChange={() => {
          if (apiRevision === undefined && info?.revision) setApiRevision(info.revision);
        }} onSubmit={event => {
          event.preventDefault();
          if (!apiRevision || apiConflict) return;
          const form = event.currentTarget;
          const values = new FormData(form);
          void action.run(async () => {
            await changeConnection({ api_key: values.get('api_key'), project: values.get('project'), organization: values.get('organization') }, apiRevision);
            form.reset(); setApiRevision(undefined);
          }, 'Configuration API enregistrée.');
        }}>
          <label>Clé API de projet<input required name="api_key" type="password" autoComplete="off" spellCheck={false}/></label>
          <div className="fields"><label>Projet API<input name="project" placeholder="Facultatif" autoComplete="off"/></label><label>Organisation API<input name="organization" placeholder="Facultatif" autoComplete="off"/></label></div>
          {apiConflict && <div className="row">
            <p className="hint">Configuration modifiée depuis cette saisie. Vérifiez les paramètres actuels.</p>
            <button type="button" onClick={() => { setApiRevision(info?.revision ?? undefined); action.setError(''); }}>Reprendre avec la version actuelle</button>
          </div>}
          <div className="row"><button className="primary" disabled={action.loading || !apiRevision || apiConflict}>Protéger et enregistrer la clé</button>
            <a className="text-link" href={typeof info?.billing_url === 'string' ? info.billing_url : 'https://platform.openai.com/settings/organization/billing/overview'} target="_blank" rel="noreferrer">Facturation API ↗</a>
            {info?.configured && <button type="button" disabled={action.loading} onClick={() => void action.run(async () => {
              await changeConnection({ provider: 'openai', action: 'disconnect' }, info.revision);
            }, 'Clé API déconnectée.')}>Déconnecter</button>}
          </div>
        </form>
        <hr/>
        <h3>Sign in with ChatGPT</h3>
        <p className="hint">{status?.message || chat?.message || (chat?.configured ? 'Connexion enregistrée. Vérifiez le modèle et les capacités avant usage.' : chatAvailable ? 'Ouvrez la connexion officielle. Les copies restent sur ce poste.' : 'Connexion en cours dans le navigateur système.')}</p>
        {chatAvailable && <button type="button" disabled={action.loading} onClick={() => chatSignIn()}>
          {accounts.length ? 'Ajouter un compte ChatGPT' : 'Ouvrir la connexion ChatGPT'}
        </button>}
        {!accounts.length && <ChatGptStatus chat={chat}/>}
        {accounts.map(account => <div className="form-stack tight" key={account.id}>
          <div className="row">
            <strong>{account.email ?? 'Compte ChatGPT'}</strong>
            {account.registration && <code>{account.registration.slice(-10)}</code>}
            {account.session !== 'ready' ? <Tag tone="warn">À réautoriser</Tag> :
              chat?.active_account === account.id ? <Tag tone="ready">Actif</Tag> : <button type="button" className="small" disabled={action.loading} onClick={() => void action.run(async () => {
                await changeConnection({ provider: 'chatgpt', action: 'select', account_id: account.id }, chat?.revision);
              })}>Sélectionner</button>}
            {chatAvailable && <button type="button" className="small" disabled={action.loading} onClick={() => chatSignIn(account.id)}>Réautoriser</button>}
            {account.connected && <button type="button" className="small" disabled={action.loading} onClick={() => void action.run(async () => {
              await changeConnection({ provider: 'chatgpt', action: 'disconnect', account_id: account.id }, chat?.revision);
            })}>Déconnecter</button>}
          </div>
          <ChatGptStatus account={account} chat={chat}/>
        </div>)}
        {status?.state === 'pending' && authorization?.authorization_url && <a className="text-link" href={authorization.authorization_url} target="_blank" rel="noreferrer">Ouvrir la connexion officielle ↗</a>}
        {status?.state === 'pending' && !authorization?.authorization_url && <div>
          <button type="button" disabled={action.loading} onClick={() => void action.run(async () => {
            const attempt = await api<{ authorization_url: string | null }>('/providers/chatgpt/signin/reprise');
            if (!attempt.authorization_url) {
              refresh();
              throw new Error('Ce lien a expiré ou le navigateur a déjà transmis sa réponse.');
            }
            setAuthorization({ authorization_url: attempt.authorization_url });
          })}>Retrouver le lien de connexion</button>
        </div>}
        {chat?.revocation_confirmed === false && <p className="hint">La session locale a été fermée. La révocation chez ChatGPT reste à confirmer.</p>}
        {chat?.plan_trial && <ChatGptUsageLink/>}
        <Feedback {...action}/>
      </div>
    </Section>
    {providers && !chat?.plan_trial && <details className="card optional-panel">
      <summary>Essai sur une vignette fictive avec budget local en USD</summary>
      <p className="hint">Pour les deux copies du lot, utilisez « Essai borné sur le forfait ChatGPT ».</p>
      <form className="form-stack" onSubmit={event => {
        event.preventDefault();
        void check.run(async () => {
          await api('/providers/qualify', 'POST', { provider, model: model.trim(), estimate: estimate.replace(',', '.'), ...(capability ? { capability } : {}) }); refresh();
        }, 'Essai ajouté à la file. Consultez les traitements pour connaître son résultat.');
      }}>
        <div className="fields">
          <p>Sign in with ChatGPT</p>
          <label>Modèle<input list="provider-models" value={model} required onChange={e => setModel(e.target.value)} disabled={!providers?.[provider as 'openai' | 'chatgpt']?.configured}/></label>
          <datalist id="provider-models">{models.map(item => <option value={item} key={item}/>)}</datalist>
          <label>Capacité à tester<select value={capability} onChange={e => setCapability(e.target.value)}><option value="">Lecture et correction</option><option value="read">Lecture</option><option value="grade">Correction</option><option value="verify">Seconde analyse</option></select></label>
          <label>Montant à prévoir pour l’essai (USD)<input inputMode="decimal" required value={estimate} onChange={e => setEstimate(e.target.value)} /></label>
        </div>
        <div className="row">
          <button type="button" disabled={!providers?.[provider as 'openai' | 'chatgpt']?.configured || check.loading} onClick={() => void check.run(async () => {
            const result = await api<{ models: Array<string | { id: string }> }>(`/providers/${provider}/models`);
            setModels(result.models.map(item => typeof item === 'string' ? item : item.id));
          }, 'Catalogue chargé.')}>Charger les modèles accessibles</button>
          <button className="primary" disabled={!model.trim() || !providers?.[provider as 'openai' | 'chatgpt']?.configured || check.loading}><FlaskConical size={16}/> Lancer la sonde sur vignette</button>
        </div>
        <p className="hint">L’essai envoie une vignette fictive. Le budget réservé en USD est local. Le coût dépend du fournisseur sélectionné.</p>
        <Feedback {...check}/>
      </form>
    </details>}
  </>;
}
export function Settings({ workspace, refresh, showJobs, selectWorkspace }: WorkspaceProps & { showJobs: boolean; selectWorkspace: (id: number) => void }) {
  const providers = useResource<Providers>('/providers', 4000);
  const diagnostics = useResource<Record<string, unknown>>('/health');
  const demo = useAction();
  const [name, setName] = useState('');
  return <>
    <Heading title={showJobs ? 'File de traitements' : 'Paramètres'} subtitle={showJobs ? 'Suivez et reprenez les traitements enregistrés.' : 'Connexions, budget, espace local et diagnostic de l’installation.'}
      actions={<ButtonLink to={showJobs ? '/parametres' : '/parametres/taches'}>{showJobs ? 'Paramètres' : 'File de traitements'}</ButtonLink>}/>
    {showJobs ? <Tasks/> : <>
      <Feedback error={providers.error}/>
      <div className="two-columns start">
        <Connections providers={providers.data} refresh={providers.refresh}/>
        <ApiQualification info={providers.data?.openai} refresh={providers.refresh}/>
        <StudentSummaryQualification info={providers.data?.openai} refresh={providers.refresh}/>
        {providers.data && <DefaultModels providers={providers.data} refresh={providers.refresh}/>}
        <Budget providers={providers.data} refresh={providers.refresh}/>
      </div>
      <PlanTrialSetup chat={providers.data?.chatgpt} budgetLimit={providers.data?.budget?.limit} refresh={providers.refresh}/>
      <Section title="Espaces de travail et démonstration">
        <div className="form-stack">
          <form className="row" onSubmit={event => {
            event.preventDefault();
            void demo.run(async () => {
              await api<Workspace>('/workspaces', 'POST', { name }); setName(''); refresh();
            }, 'Espace créé. Sélectionnez-le dans la barre latérale.');
          }}><label>Nouvel espace<input required value={name} onChange={e => setName(e.target.value)}/></label><button className="align-end" disabled={demo.loading}><Plus size={16}/> Créer</button></form>
          <div className="row">
            <button type="button" disabled={demo.loading} onClick={() => void demo.run(() => ouvrirExemplePoste(selectWorkspace))}>
              <FlaskConical size={16}/> Essayer le poste sur une évaluation fictive</button>
            <button type="button" disabled={demo.loading} onClick={() => void demo.run(async () => {
            const demo = await api<{ workspace_id: number }>('/demo', 'POST', { workspace }); selectWorkspace(demo.workspace_id); refresh(); goto('/evaluations');
          })}>Charger les exercices de démonstration</button>
            <span className="hint">Scans, identités et résultats de démonstration fictifs.</span></div>
          <Feedback {...demo}/>
        </div>
      </Section>
      <PrivacySettings/>
      <ResidualSources/>
      <Backups/>
      <Section title="État de l’installation" actions={diagnostics.data && <Download url={`${apiRoot}/health`}>Diagnostic JSON</Download>}>
        {diagnostics.data && <details className="details-block"><summary><ShieldCheck size={16}/> Disponibilité des services</summary><pre>{JSON.stringify(diagnostics.data, null, 2)}</pre></details>}
        {diagnostics.error && <div className="form-stack"><p className="hint"><Database size={16}/> Le diagnostic est également disponible depuis le lanceur local.</p></div>}
      </Section>
    </>}
  </>;
}
