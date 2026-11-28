import { useEffect, useState } from 'react';
import { FlaskConical, Sparkles } from 'lucide-react';
import { api, errorText } from './api.ts';
import { ButtonLink, Feedback, Section, Tag, useAction, useResource } from './ui.tsx';
import type { ChatGptAccount, ChatGptInfo, Copy, Job, PlanTrial, TrialCandidate } from './types.ts';

const usageSettings = 'https://chatgpt.com/settings/usage';
const usageHelp = 'https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites';

export function ChatGptStatus({ chat, account }: { chat?: ChatGptInfo; account?: ChatGptAccount }) {
  const trial = chat?.plan_trial;
  const allowed = account?.plan_allowed === true;
  const passed = Boolean(account && (trial?.account_id === account.id
    ? trial.first_inference_succeeded
    : chat?.active_account === account.id && Object.keys(chat.qualified ?? {}).length > 0));
  return <dl className="row connection-status">
    {[
      ['Compte enregistré', Boolean(account)],
      ['Utilisation du forfait autorisée', allowed],
      ['Première inférence réussie', passed],
    ].map(([label, yes]) => <div key={String(label)}>
      <dt>{label}</dt><dd><Tag tone={yes ? 'ready' : ''}>{yes ? 'Oui' : 'En attente'}</Tag></dd>
    </div>)}
  </dl>;
}
export function ChatGptUsageLink() {
  return <a className="text-link" href={usageSettings} target="_blank" rel="noreferrer">Ouvrir les réglages d’utilisation de ChatGPT ↗</a>;
}
function availableAttempts(plan: PlanTrial) {
  return Math.max(0, plan.remaining - plan.reserved);
}
function TrialCounts({ plan }: { plan: PlanTrial }) {
  const available = availableAttempts(plan);
  return <div className="row">
    <Tag tone={available > 0 ? 'ready' : 'warn'}>{available} tentative{available > 1 ? 's' : ''} disponible{available > 1 ? 's' : ''} sur {plan.limit}</Tag>
    <Tag>{plan.used} engagée{plan.used > 1 ? 's' : ''}</Tag>
    {plan.reserved > 0 && <Tag>{plan.reserved} réservée{plan.reserved > 1 ? 's' : ''}</Tag>}
  </div>;
}
function TrialSelect({ label, choices, value, set }: { label: string; choices: TrialCandidate[]; value: string; set: (input: string) => void }) {
  return <label>{label}<select aria-label={label} value={value} onChange={event => set(event.target.value)} required>
    <option value="">Sélectionner</option>
    {choices.map(candidate => <option value={candidate.copy_id} key={candidate.copy_id}>Copie {candidate.copy_id} · évaluation {candidate.assessment_id}</option>)}
  </select></label>;
}
export function PlanTrialSetup({ chat, budgetLimit, refresh }: { chat?: ChatGptInfo; budgetLimit?: string; refresh: () => void }) {
  const action = useAction();
  const [catalogue, setCatalogue] = useState<{ account: string; models: string[] }>();
  const [model, setModel] = useState('');
  const [math, setMath] = useState('');
  const [python, setPython] = useState('');
  const [consent, setConsent] = useState('');
  const active = chat?.accounts?.find(account => account.id === chat.active_account);
  const canUsePlan = active?.plan_allowed === true && active.session === 'ready' && chat?.configured === true;
  const plan = chat?.plan_trial;
  const models = active?.id === catalogue?.account ? catalogue?.models ?? [] : [];
  const maths = chat?.plan_trial_candidates?.math ?? [];
  const pythons = chat?.plan_trial_candidates?.python ?? [];
  const selection = JSON.stringify([active?.id, model, math, python]);
  const budgetZero = budgetLimit !== undefined && Number(budgetLimit) === 0;
  const ready = canUsePlan && models.includes(model) && maths.some(item => String(item.copy_id) === math)
    && pythons.some(item => String(item.copy_id) === python) && math !== python && budgetZero;
  return <Section title="Essai borné sur le forfait ChatGPT" actions={<Tag>Copies fictives</Tag>}>
    <div className="form-stack">
      {plan ? <>
        <p>Lot enregistré avec <strong>{plan.model}</strong>. Le budget réservé localement est de <strong>0 USD</strong>.</p>
        <p className="hint">La sonde sur vignette est désactivée pendant ce lot.</p>
        <TrialCounts plan={plan}/>
        {!plan.current_account && <div className="notice caution">Sélectionnez le compte ChatGPT associé à cet essai pour continuer.</div>}
        {plan.current_account && <div className="row">
          <ButtonLink to={`/copies/${plan.copies.math}/lecture`}>Ouvrir la copie de mathématiques</ButtonLink>
          <ButtonLink to={`/copies/${plan.copies.python}/lecture`}>Ouvrir la copie de Python</ButtonLink>
          <ButtonLink to="/parametres/taches">Suivre les traitements</ButtonLink>
        </div>}
      </> : <>
        <p>Préparez un essai de six tentatives au maximum, avec un seul compte, un modèle et les deux copies fictives. Cette préparation enregistre le périmètre. Les envois se lancent ensuite depuis chaque copie.</p>
        <p className="hint">Dans ChatGPT, ouvrez Utilisation → Limites des applications → Gérer les limites. Fixez le plafond de l’application à moins de 100 %. Laissez l’usage des crédits supplémentaires désactivé si le réglage apparaît. L’Atelier s’appuie sur votre vérification dans ChatGPT.</p>
        <div className="row"><ChatGptUsageLink/><a className="text-link" href={usageHelp} target="_blank" rel="noreferrer">Aide OpenAI sur les limites ↗</a></div>
        {!canUsePlan ? <p className="hint">Enregistrez le compte voulu et autorisez l’utilisation du forfait pour ouvrir l’essai.</p> : !maths.length || !pythons.length ?
          <p className="hint">Importez les copies fictives de mathématiques et de Python préparées pour la qualification.</p> : <form className="form-stack tight" onSubmit={event => {
            event.preventDefault();
            if (!ready || consent !== selection || !active) return;
            void action.run(async () => {
              await api('/providers/chatgpt/plan-trial', 'POST', {
                model, account_id: active.id, copies: { math: Number(math), python: Number(python) }, plan_only_confirmed: true,
              });
              setConsent(''); refresh();
            }, 'Périmètre de l’essai enregistré.');
          }}>
            <button type="button" disabled={action.loading} onClick={() => void action.run(async () => {
              const data = await api<{ models: Array<string | { id: string }> }>('/providers/chatgpt/models');
              setCatalogue({ account: active!.id, models: data.models.map(item => typeof item === 'string' ? item : item.id) });
              setModel(''); setConsent('');
            })}>Charger le catalogue ChatGPT</button>
            <div className="fields">
              <label>Modèle ChatGPT du lot<select aria-label="Modèle ChatGPT du lot" value={models.includes(model) ? model : ''} onChange={event => setModel(event.target.value)} required>
                <option value="">Sélectionner</option>{models.map(name => <option key={name}>{name}</option>)}
              </select></label>
              <TrialSelect label="Copie fictive de mathématiques" choices={maths} value={math} set={setMath}/>
              <TrialSelect label="Copie fictive de Python" choices={pythons} value={python} set={setPython}/>
            </div>
            {!budgetZero && <p className="hint">Réglez le plafond à 0 USD dans Budget local pour démarrer cet essai sur le forfait.</p>}
            <label className="check"><input type="checkbox" checked={consent === selection} onChange={event => setConsent(event.target.checked ? selection : '')}/>
              J’ai vérifié dans ChatGPT que l’application ne peut pas utiliser de crédits supplémentaires.</label>
            <button className="primary" type="submit" disabled={!ready || consent !== selection || action.loading}><FlaskConical size={17}/> Préparer l’essai sur le forfait</button>
          </form>}
      </>}
      <Feedback {...action}/>
    </div>
  </Section>;
}

type TrialPreview = { tasks: number; pages: number; criteria: string[]; payload: unknown };
const trialJobStatus: Record<string, string> = {
  queued: 'En file', running: 'En cours', awaiting_review: 'À vérifier', succeeded: 'Terminé',
  failed: 'Échec', paused: 'En pause', cancelled: 'Annulé', outcome_unknown: 'Réponse non confirmée',
};
export function PlanTrialCopy({ plan, copy, kind, sessionReady, persist, version, refresh, refreshProviders }: {
  plan: PlanTrial; copy: Copy; kind: 'read' | 'grade'; sessionReady: boolean; persist: () => Promise<boolean>; version: () => number;
  refresh: () => Promise<void>; refreshProviders: () => void;
}) {
  const action = useAction();
  const [review, setReview] = useState<{ version: number; preview: TrialPreview }>();
  const [jobId, setJobId] = useState<Job['id']>();
  const job = useResource<Job>(jobId === undefined ? undefined : `/jobs/${jobId}`, 1400);
  const preview = review?.version === copy.version ? review.preview : undefined;
  const isTrialCopy = copy.id === plan.copies.math || copy.id === plan.copies.python;
  const ongoing = jobId !== undefined && (!job.data || ['queued', 'running', 'pausing', 'cancelling'].includes(job.data.state));
  useEffect(() => {
    if (job.data && ['succeeded', 'awaiting_review', 'failed', 'cancelled', 'outcome_unknown', 'paused'].includes(job.data.state)) {
      void refresh().catch(problem => action.setError(errorText(problem)));
      refreshProviders();
    }
  // Refresh the announced copy and plan after a job stops running.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.data?.state]);

  return <div className="studio-pane">
    <div className="pane-title"><h2>Essai sur le forfait ChatGPT</h2><Tag>Budget réservé localement · 0 USD</Tag></div>
    <div className="form-stack">
      <TrialCounts plan={plan}/>
      {!isTrialCopy ? <p className="hint">L’essai est ouvert sur les deux copies fictives sélectionnées dans les paramètres.</p> :
        !plan.current_account ? <p className="hint">Sélectionnez le compte associé à cet essai dans les paramètres.</p> :
        !sessionReady ? <p className="hint">Réautorisez la session du compte associé à l’essai pour continuer.</p> :
        availableAttempts(plan) <= 0 ? <p className="hint">Les six tentatives sont engagées ou réservées.</p> : <>
          <p>Modèle fixé pour cet essai <strong>{plan.model}</strong>. Les tentatives engagées restent comptées en cas d’échec ou de réponse non confirmée.</p>
          {kind === 'grade' && <p className="hint">Lancez d’abord la lecture sur le forfait et validez la transcription à partir de la copie fictive.</p>}
          <button className="primary" type="button" disabled={action.loading || ongoing} onClick={() => void action.run(async () => {
            if (!await persist()) throw new Error('Enregistrez les retouches avant de préparer l’essai.');
            const currentVersion = version();
            const data = { version: currentVersion, kind, provider: 'chatgpt', model: plan.model, estimate: '0', plan_trial: true };
            if (!preview || review?.version !== currentVersion) {
              const staged = await api<TrialPreview>(`/copies/${copy.id}/jobs/preview`, 'POST', data);
              setReview({ version: currentVersion, preview: staged });
              return;
            }
            const result = await api<Job>(`/copies/${copy.id}/jobs`, 'POST', data);
            setJobId(result.id); setReview(undefined); refreshProviders();
          })}><Sparkles size={16}/>{preview ? kind === 'read' ? 'Lancer la lecture sur le forfait' : 'Lancer la correction sur le forfait' : 'Vérifier la requête de l’essai'}</button>
          {preview && <details className="proposal" open>
            <summary>{preview.tasks} requête · {preview.pages} image(s) · {preview.criteria.length} critère(s)</summary>
            <pre>{JSON.stringify(preview.payload, null, 2)}</pre>
          </details>}
        </>}
      {job.data && <>
        <p className="hint" role="status">{trialJobStatus[job.data.state] ?? job.data.state}{job.data.error ? ' · ' + job.data.error : ''}
          {job.data.state === 'outcome_unknown' && ' · Vérifiez le compteur avant un nouvel envoi.'}</p>
        <details><summary>Détails techniques</summary><p>Envoi n° <code>{job.data.id}</code></p></details>
      </>}
      <div className="row"><ButtonLink to="/parametres">Consulter le périmètre de l’essai</ButtonLink>{jobId !== undefined && <ButtonLink to="/parametres/taches">Suivre le traitement</ButtonLink>}</div>
      <Feedback error={action.error || (jobId !== undefined ? job.error : '')}/>
    </div>
  </div>;
}
