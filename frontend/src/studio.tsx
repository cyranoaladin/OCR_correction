import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { ArrowLeft, ArrowRight, BookOpen, Check, ClipboardCheck, Eye, FileStack, LoaderCircle, ScanLine, Save, Shield, Sparkles, Trash2 } from 'lucide-react';
import { Checks, LocalRead, type Health } from './checks.tsx';
import { api, ApiError, errorText } from './api.ts';
import { PreflightDetails, PreflightTariff, type PreflightCopy, type PreflightScope } from './batches.tsx';
import { GradePanel, ReferencePanel, AnnotationPanel, ValidatePanel } from './grading.tsx';
import { IdentityPanel } from './identity.tsx';
import { attendance, copyStatus, formatScore, sortedIssues } from './logic.ts';
import { PreparedProvenance } from './reception.tsx';
import { Reading } from './reading.tsx';
import { ReadingPolicies } from './reading-policies.tsx';
import { Scan } from './scan.tsx';
import { useCopyRegions } from './studio-regions.ts';
import { useStudioLayout } from './studio-layout.ts';
import { StudioRescan } from './studio-rescan.tsx';
import { PageVariants } from './variants.tsx';
import { PlanTrialCopy } from './plan-trial.tsx';
import { jobLabel, type Providers } from './settings.tsx';
import { ButtonLink, Empty, Feedback, Heading, Loading, Tag, useAction, useCibleReparation, useResource } from './ui.tsx';
import type { WorkspaceProps } from './students.tsx';
import type { AssessmentData, Copy, CopyData, Decision, Job, Mask, Region } from './types.ts';

type Edits = Partial<Pick<Copy, 'student_id' | 'page_ids' | 'complete' | 'attendance' | 'regions' | 'annotations' | 'masks' | 'feedback' | 'copy_summary'>> & {
  feedback_source?: 'human' | 'local';
};
type Impact = {
  token: string; criteria: string[]; decisions_to_review: string[]; decisions_retained: string[]; proposals_to_review: string[];
  annotations_to_review: string[]; annotations_removed: string[]; annotations_unlinked: string[];
  feedback_to_review: boolean; report_changed: boolean; obsolete_snapshot: number | null;
  jobs: { id: number; kind: string; state: string; sent: number }[];
};
type SaveState = 'saved' | 'queued' | 'saving' | 'review' | 'failed' | 'conflict';
function useStudioDraft(initial: CopyData) {
  const [server, setServer] = useState(initial);
  const [edits, setEdits] = useState<Edits>({});
  const [status, setStatus] = useState<SaveState>('saved');
  const [message, setMessage] = useState('');
  const [impact, setImpact] = useState<Impact>();
  const current = useRef(initial);
  const pending = useRef<Edits>({});
  const inFlight = useRef(false);
  const conflict = useRef(false);
  const approval = useRef<{ edits: Edits; impact: Impact } | undefined>(undefined);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const endpoint = `/copies/${initial.copy.id}`;

  const apply = useCallback((data: CopyData) => { current.current = data; setServer(data); }, []);
  const persist = useCallback(async (reason?: string): Promise<boolean> => {
    if (timer.current) clearTimeout(timer.current);
    if (inFlight.current || conflict.current) return false;
    if (!Object.keys(pending.current).length) return true;
    const sent = pending.current;
    if (approval.current?.edits === sent && !reason) return false;
    inFlight.current = true;
    setStatus('saving');
    try {
      const values = { version: current.current.copy.version, ...sent };
      let preview = approval.current?.edits === sent ? approval.current.impact : undefined;
      if (sent.regions && !preview) {
        preview = await api<Impact>(endpoint + '/retouches/impact', 'POST', values);
        if (pending.current !== sent) {
          setStatus('queued');
          timer.current = setTimeout(() => void persist(), 500);
          return false;
        }
        const validReading = current.current.copy.regions.some(region => region.validated);
        if (validReading || preview.decisions_to_review.length || preview.proposals_to_review.length
            || preview.annotations_to_review.length || preview.annotations_removed.length || preview.annotations_unlinked.length
            || preview.feedback_to_review || preview.obsolete_snapshot || preview.jobs.length) {
          approval.current = { edits: sent, impact: preview };
          setImpact(preview); setStatus('review');
          return false;
        }
      }
      const saved = preview
        ? await api<CopyData>(endpoint + '/retouches/confirmer', 'POST', {
            ...values, impact_token: preview.token, reason: reason ?? 'Première révision de la lecture',
          })
        : await api<CopyData>(endpoint, 'PATCH', values);
      apply(saved);
      const draft = pending.current;
      const remainder = Object.fromEntries(Object.entries(draft).filter(([key, value]) => sent[key as keyof Edits] !== value)) as Edits;
      pending.current = remainder;
      approval.current = undefined;
      setImpact(undefined); setEdits(remainder); setMessage('');
      const waiting = Object.keys(remainder).length > 0;
      setStatus(waiting ? 'queued' : 'saved');
      if (waiting) timer.current = setTimeout(() => void persist(), 500);
      return !waiting;
    } catch (problem) {
      conflict.current = problem instanceof ApiError && problem.status === 409;
      setStatus(conflict.current ? 'conflict' : 'failed');
      setMessage(errorText(problem));
      return false;
    } finally { inFlight.current = false; }
  }, [apply, endpoint]);

  function edit(changes: Edits) {
    approval.current = undefined;
    setImpact(undefined);
    pending.current = { ...pending.current, ...changes };
    setEdits(pending.current);
    if (timer.current) clearTimeout(timer.current);
    if (!conflict.current) {
      setStatus('queued'); setMessage('');
      timer.current = setTimeout(() => void persist(), 650);
    }
  }
  function cancel() {
    if (inFlight.current) return;
    if (timer.current) clearTimeout(timer.current);
    pending.current = {};
    approval.current = undefined;
    conflict.current = false;
    setEdits({}); setImpact(undefined); setStatus('saved'); setMessage('');
  }
  async function refreshImpact() {
    if (inFlight.current) return;
    const candidate = pending.current;
    const old = current.current.copy;
    const latest = await api<CopyData>(endpoint);
    if (pending.current !== candidate) return;
    if (Object.keys(candidate).some(key => JSON.stringify(old[key as keyof Copy]) !== JSON.stringify(latest.copy[key as keyof Copy]))) {
      setMessage('Un autre onglet a modifié un champ de votre retouche. Vérifiez les deux versions avant de poursuivre.');
      return;
    }
    apply(latest);
    approval.current = undefined; conflict.current = false;
    setImpact(undefined); setMessage('');
    await persist();
  }
  async function refresh(discard = false) {
    if (inFlight.current || !discard && Object.keys(pending.current).length) return;
    const record = await api<CopyData>(endpoint);
    if (discard) cancel();
    apply(record);
  }
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (Object.keys(pending.current).length) { event.preventDefault(); event.returnValue = ''; }
    };
    window.addEventListener('beforeunload', warn);
    return () => {
      window.removeEventListener('beforeunload', warn);
      if (timer.current) clearTimeout(timer.current);
      void persist();
    };
  }, [persist]);
  return { server, copy: { ...server.copy, ...edits }, status, message, impact, hasReadingEdit: !!edits.regions,
    edit, persist, refresh, cancel, refreshImpact, apply, version: () => current.current.copy.version };
}

function ReadingImpact({ impact, confirm, cancel, reason, setReason }: {
  impact: Impact; confirm: () => void; cancel: () => void; reason: string; setReason: (value: string) => void;
}) {
  const labels = [
    ['Critères à revoir', impact.criteria],
    ['Décisions conservées', impact.decisions_retained],
    ['Annotations à relire', impact.annotations_to_review],
    ['Annotations sans ancrage après retouche', impact.annotations_removed],
    ['Annotations dont le critère sera dissocié', impact.annotations_unlinked],
  ] as const;
  return <section className="form-stack proposal" aria-label="Aperçu des impacts">
    <h2>Aperçu des impacts</h2>
    <ul>{labels.map(([label, entries]) => <li key={label}>{label} · {entries.length ? entries.join(', ') : 'Aucun'}</li>)}
      <li>Appréciation · {impact.feedback_to_review ? 'À relire' : 'Conservée'}</li>
      <li>Bilans · {impact.report_changed ? 'À recalculer' : 'Conservés'}</li>
      <li>Exports · {impact.obsolete_snapshot ? `Instantané ${impact.obsolete_snapshot} conservé dans l’historique, nouveaux exports après revalidation` : 'Conservés'}</li>
      <li>Traitements · {impact.jobs.length ? impact.jobs.map(job => `${jobLabel(job)} nº ${job.id} (${job.state})`).join(', ') + ' — résultats liés à l’ancienne entrée' : 'Aucun traitement affecté'}</li>
    </ul>
    <form className="form-stack" onSubmit={event => { event.preventDefault(); if (reason.trim()) confirm(); }}>
      <label>Motif de la retouche<textarea value={reason} onChange={event => setReason(event.target.value)} required maxLength={1500} rows={2}/></label>
      <div className="row"><button className="primary" type="submit" disabled={!reason.trim()}>Confirmer la retouche</button>
        <button type="button" onClick={cancel}>Annuler la retouche</button></div>
    </form>
  </section>;
}

function Privacy({ pageId, masks, change, start, drawing, children }: { pageId?: number; masks: Mask[]; change: (value: Mask[]) => void; start: () => void; drawing: boolean; children: ReactNode }) {
  if (!pageId) return <Empty title="Aucune page à vérifier"/>;
  const mask = masks.find(item => item.page_id === pageId) ?? { page_id: pageId, approved: false, boxes: [] };
  const setMask = (item: Mask) => change([...masks.filter(value => value.page_id !== pageId), item]);
  return <div className="studio-pane">
    <div className="pane-title"><h2>Masquage de l’identité</h2><Tag tone={mask.approved ? 'ready' : 'warn'}>{mask.approved ? 'Vérifié' : 'À vérifier'}</Tag></div>
    <div className="form-stack">
      <p>Masquez les données d’identité visibles et contrôlez l’aperçu avant d’approuver.</p>
      {children}
      <button type="button" onClick={start}><ScanLine size={16}/>{drawing ? 'Annuler le tracé' : 'Délimiter un masque'}</button>
      {mask.boxes.map((_, index) => <div className="row between" key={index}><span>Masque {index + 1}</span><button className="icon-button danger-text" type="button" aria-label={`Supprimer le masque ${index + 1}`}
        onClick={() => setMask({ ...mask, approved: false, boxes: mask.boxes.filter((_, offset) => offset !== index) })}><Trash2 size={16}/></button></div>)}
      <label className="check"><input type="checkbox" checked={mask.approved} onChange={e => setMask({ ...mask, approved: e.target.checked })}/> J’ai vérifié cette page et son masquage.</label>
    </div>
  </div>;
}

const verificationReasons = {
  unknown_method: 'Méthode inconnue',
  reference_conflict: 'Contradiction entre le corrigé et la copie',
  insufficient_evidence: 'Preuve insuffisante',
  scoring_disagreement: 'Désaccord de notation',
  high_impact_doubt: 'Fort impact d’un doute',
};
type VerificationReason = keyof typeof verificationReasons;
type VerificationScope = { reason: VerificationReason; question: string; criterion_id: string | null;
  copy_version: number; reference_version: number };
type LocalVerification = { verification: VerificationScope; criteria: string[]; blocker: string | null };
type VerificationOptions = { copy_version: number; reference_version: number; criteria: Array<{
  id: string; question: string; label: string; suggestions: Array<{ reason: VerificationReason; region_ids?: string[] }>;
}> };
const verificationObservations: Partial<Record<VerificationReason, string>> = {
  insufficient_evidence: 'la première proposition laisse les points en attente sans repère de preuve',
  scoring_disagreement: 'les points proposés diffèrent des points retenus',
  high_impact_doubt: 'une région reste à arbitrer avec un impact d’au moins 3 sur 5',
};

function AiPanel({ copy, kind, question, version, persist, refresh, structured = false }: {
  copy: Copy; kind: 'read' | 'grade'; question: string; version: () => number; persist: () => Promise<boolean>; refresh: () => Promise<void>;
  structured?: boolean;
}) {
  const providers = useResource<Providers>('/providers');
  const action = useAction();
  const [provider, setProvider] = useState('openai');
  const [chosenModel, setModel] = useState<string>();
  const [estimate, setEstimate] = useState('');
  const [verify, setVerify] = useState(false);
  const [verifyQuestion, setVerifyQuestion] = useState(question);
  const [verifyCriterion, setVerifyCriterion] = useState('');
  const [verifyReason, setVerifyReason] = useState<VerificationReason | ''>('');
  const [draft, setDraft] = useState<LocalVerification>();
  const [jobId, setJobId] = useState<string | number>();
  const info = providers.data?.[provider as 'openai' | 'chatgpt'];
  const preferredModel = info?.default_models?.[verify ? 'verify' : kind] ?? info?.default_model;
  const model = chosenModel ?? preferredModel?.model ?? '';
  const capability = structured ? (verify ? 'verify_structured' : 'grade_structured') : (verify ? 'verify' : kind);
  const certified = Boolean(info?.qualified?.[model.trim()]?.[capability]);
  const [models, setModels] = useState<string[]>([]);
  const [preview, setPreview] = useState<{ provider: string; model: string; pages: number; tasks: number; estimate: string;
    payload: unknown; account: { label: string; stamp: string | null }; data_categories: string[];
    budget: { limit: string; remaining: string }; scope?: PreflightScope; planned?: PreflightCopy[];
    maximum_sends?: number; cost_estimate?: string | null; send_blocker?: string | null;
    preview_token?: string; verification?: VerificationScope }>();
  const trial = providers.data?.chatgpt?.plan_trial;
  const options = useResource<VerificationOptions>(verify ? `/copies/${copy.id}/verification/options?version=${copy.version}` : undefined);
  const availableCriteria = options.data?.copy_version === copy.version ? options.data.criteria : [];
  const scopedCriteria = availableCriteria.filter(item => item.question === verifyQuestion);
  const draftScope = draft?.verification;
  const currentDraft = draftScope?.copy_version === copy.version && draftScope.question === verifyQuestion
    && draftScope.criterion_id === (verifyCriterion || null) && draftScope.reason === verifyReason
    && draftScope.reference_version === options.data?.reference_version ? draft : undefined;
  const localPayload = () => ({ version: version(), question: verifyQuestion, criterion_id: verifyCriterion || null,
    verification_reason: verifyReason });
  const usable = Object.keys(providers.data?.openai?.qualified ?? {}).length > 0 || Object.keys(providers.data?.chatgpt?.qualified ?? {}).length > 0;
  const payload = () => ({ kind: verify ? 'verify' : kind, provider,
    model: model.trim(), estimate: estimate.replace(',', '.'),
    ...(verify ? localPayload() : { version: version(), ...(question && kind === 'grade' ? { question } : {}) }) });
  useEffect(() => setPreview(undefined),
    [provider, model, estimate, verify, question, copy.version, verifyQuestion, verifyCriterion, verifyReason]);
  const job = useResource<(Job & { verification?: VerificationScope }) | null>(
    jobId === undefined ? undefined : `/jobs/${jobId}`, jobId === undefined ? undefined : 1400);
  useEffect(() => {
    if (job.data && ['succeeded', 'awaiting_review', 'cancelled', 'failed', 'outcome_unknown'].includes(job.data.state)) {
      void refresh().catch(problem => action.setError(errorText(problem)));
    }
  // Changes to the recorded job state trigger a single reread of the copy.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.data?.state]);
  const verificationForm = kind === 'grade' && <div className="form-stack">
      <label className="check"><input type="checkbox" checked={verify} onChange={e => {
        setVerify(e.target.checked); setModel(undefined); setVerifyQuestion(question); setVerifyCriterion(''); setVerifyReason(''); setDraft(undefined);
      }}/> Demander une seconde analyse</label>
      {verify && <>
        <div className="fields">
          <label>Question à réexaminer<select value={verifyQuestion} onChange={e => {
            setVerifyQuestion(e.target.value); setVerifyCriterion('');
          }}><option value="">Choisir une question</option>{[...new Set(availableCriteria.map(item => item.question))]
            .map(key => <option key={key}>{key}</option>)}</select></label>
          <label>Critère à réexaminer<select value={verifyCriterion} disabled={!verifyQuestion}
            onChange={e => setVerifyCriterion(e.target.value)}><option value="">Tous les critères de la question</option>
            {scopedCriteria.map(item => <option key={item.id} value={item.id}>{item.id} · {item.label}</option>)}</select></label>
          <label>Motif de la seconde analyse<select value={verifyReason}
            onChange={e => setVerifyReason(e.target.value as VerificationReason | '')}>
            <option value="">Choisir le motif</option>{Object.entries(verificationReasons)
              .map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select></label>
        </div>
        {scopedCriteria.some(item => item.suggestions.length && (!verifyCriterion || item.id === verifyCriterion)) &&
          <ul>{scopedCriteria.filter(item => !verifyCriterion || item.id === verifyCriterion)
            .flatMap(item => item.suggestions.map(suggestion => <li key={item.id + suggestion.reason}>
              {item.id} · {verificationObservations[suggestion.reason]}{suggestion.region_ids?.length
                ? ` (${suggestion.region_ids.join(', ')})` : ''}
            </li>))}</ul>}
        <button type="button" disabled={action.loading || !scopedCriteria.length || !verifyReason}
          onClick={() => void action.run(async () => {
            if (!await persist()) throw new Error('Enregistrez d’abord les retouches en cours.');
            setDraft(await api(`/copies/${copy.id}/verification/preview`, 'POST', localPayload()));
            setPreview(undefined);
          })}>Préparer le périmètre local</button>
        {currentDraft && <div className="proposal">
          <p>Périmètre préparé · {currentDraft.verification.question} · {currentDraft.criteria.join(', ')}</p>
          <p>{verificationReasons[currentDraft.verification.reason]} · Copie v{currentDraft.verification.copy_version}
            {' · Références v'}{currentDraft.verification.reference_version}</p>
          {currentDraft.blocker && <p className="notice caution" role="status">{currentDraft.blocker}</p>}
          {trial && <p className="hint">Le lot sur forfait conserve ses deux copies imprimées. Le projet API suit sa qualification propre.</p>}
        </div>}
        <Feedback error={options.error || (!usable || trial ? action.error : '')}/>
      </>}
    </div>;
  return <>
    {trial && <PlanTrialCopy key={trial.account_id + trial.started_at + kind} plan={trial} copy={copy} kind={kind} sessionReady={providers.data?.chatgpt?.configured === true} persist={persist} version={version} refresh={refresh} refreshProviders={providers.refresh}/>}
    <div className="studio-pane ai-pane">
    <div className="pane-title"><h2>Assistance IA</h2><Sparkles size={18}/></div>
    {verificationForm}
    {!providers.data && !providers.error ? <Loading/> : !usable ? <div className="form-stack">
      <Feedback error={providers.error}/>
      <p className="hint">Paramétrez et qualifiez une connexion pour lancer des traitements sur cette copie.</p>
      <ButtonLink to="/parametres">Ouvrir les connexions</ButtonLink>
    </div> : <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      void action.run(async () => {
        if (verify && (!currentDraft || currentDraft.blocker)) throw new Error('Préparez d’abord le périmètre de la seconde analyse.');
        if (!await persist()) throw new Error('Enregistrez d’abord les retouches en cours.');
        if (verify && currentDraft?.verification.copy_version !== version()) throw new Error('La copie a changé. Préparez un nouveau périmètre.');
        if (!preview) {
          setPreview(await api(`/copies/${copy.id}/jobs/preview`, 'POST', payload()));
          return;
        }
        if (verify && preview.verification?.copy_version !== version()) throw new Error('La copie a changé. Préparez un nouvel aperçu.');
        try {
          const result = await api<Job | { job: Job }>(`/copies/${copy.id}/jobs`, 'POST',
            { ...payload(), account_stamp: preview.account.stamp, ...(preview.preview_token ? { preview_token: preview.preview_token } : {}) });
          setJobId('job' in result ? result.job.id : result.id);
          setPreview(undefined);
        } catch (error) {
          if (error instanceof ApiError && error.status === 409) setPreview(undefined);
          throw error;
        }
      }, preview ? 'Suivi du traitement disponible.' : 'Aperçu préparé. Vérifiez les données avant l’envoi.');
    }}>
      <p className="hint">{kind === 'read' ? 'Les pages JPEG masquées sont envoyées pour transcription.' : 'Les lectures validées et les références du barème sont transmises pour cette analyse.'} Le choix de connexion reste explicite.</p>
      <div className="fields">
        <label>Connexion<select value={provider} onChange={e => { setProvider(e.target.value); setModel(undefined); setModels([]); }}><option value="openai">OpenAI Responses API</option><option value="chatgpt" disabled={structured || Boolean(trial)}>Sign in with ChatGPT</option></select></label>
        <label>Modèle<input list="models-copy" required value={model} onChange={e => setModel(e.target.value)}/><datalist id="models-copy">{models.map(item => <option key={item} value={item}/>)}</datalist></label>
        <label>Montant à prévoir pour cet envoi (USD)<input inputMode="decimal" required value={estimate} onChange={e => setEstimate(e.target.value)}/></label>
      </div>
      <div className="row"><button type="button" disabled={!info?.configured} onClick={() => void action.run(async () => {
        const result = await api<{ models: Array<string | { id: string }> }>(`/providers/${provider}/models`);
        setModels(result.models.map(item => typeof item === 'string' ? item : item.id));
      })}>Catalogue</button><button className="primary" disabled={action.loading || !info?.configured ||
        Boolean(preview?.send_blocker) ||
        !certified || (verify && (!currentDraft || !!currentDraft.blocker))}>
        <Sparkles size={15}/> {preview ? preview.maximum_sends === 0 ? 'Reprendre le suivi' : verify ? 'Confirmer et envoyer la seconde analyse' : kind === 'read'
          ? 'Lancer la lecture' : 'Lancer la correction' : 'Prévisualiser l’envoi'}</button></div>
      {preview && <details className="proposal" open>
        <summary>{preview.tasks} {preview.tasks < 2 ? 'analyse' : 'analyses'} · {preview.pages} {preview.pages < 2 ? 'image' : 'images'} · montant prévu {formatScore(preview.estimate)} USD</summary>
        <p>Compte · {preview.account.label} · Modèle {preview.model}</p>
        {preview.maximum_sends !== undefined && <p>{preview.maximum_sends} envoi maximum · Plafond {formatScore(preview.budget.limit)} USD
          {' · Disponible '}{formatScore(preview.budget.remaining)} USD</p>}
        <PreflightTariff estimate={preview.cost_estimate} copies={preview.planned}/>
        <PreflightDetails scope={preview.scope} copies={preview.planned}/>
        {preview.send_blocker && <p className="notice caution" role="status">{preview.send_blocker}</p>}
        {preview.verification && <p>Le contexte de la seconde analyse contient les preuves retenues et les références du périmètre.
          Le premier verdict reste dans le dossier local.</p>}
        <ul>{preview.data_categories.map(category => <li key={category}>{category}</li>)}</ul>
        <pre>{JSON.stringify(preview.payload, null, 2)}</pre>
      </details>}
      <Feedback {...action}/>
      {job.data && <p className="hint">{jobLabel(job.data)} · {job.data.state} {job.data.error ?? ''} <a className="text-link" href="#/parametres/taches">Détail</a></p>}
      {job.data?.verification && <p className="hint">{verificationReasons[job.data.verification.reason]}
        {' · Copie v'}{job.data.verification.copy_version}{' · Références v'}{job.data.verification.reference_version}
        {job.data.state === 'awaiting_review' && ' · Ouvrez le critère pour comparer les analyses et arbitrer les points.'}</p>}
    </form>}
    </div>
  </>;
}

function CopyWorkspace({ initial, mode, anonymous, workspace, refresh: refreshState }: { initial: CopyData; mode?: string; anonymous: boolean; workspace: number; refresh: () => void }) {
  const draft = useStudioDraft(initial);
  const { server, copy, edit, status, persist, refresh, version } = draft;
  const health = useResource<Health>('/health');
  const assessment = useResource<AssessmentData>(`/assessments/${server.assessment.id}`);
  const posteActif = assessment.data?.circuit_active === true;
  const action = useAction();
  const cible = useCibleReparation();
  const currentMode = mode === 'correction' || mode === 'validation' ? mode : 'lecture';
  const {
    page, selected, question, setQuestion, drawing, privacy, setPrivacy, masks,
    openPage, choose, regions, mergeRegions, changeRegion, cancelDrawing, startDrawing, draw,
    basculerMasquage, annulerRegions, canUndo, remplacerPage, viderHistorique,
  } = useCopyRegions({ initial, server, copy, edit, cible, currentMode, persist });
  const disposition = useStudioLayout();
  const [pastDecisions, setPastDecisions] = useState<{ version: number; decisions: Record<string, Decision> }>();
  const [hideIdentity, setHideIdentity] = useState(anonymous);
  const [readingReason, setReadingReason] = useState('');
  const base = `/copies/${copy.id}`;
  const questions = [...new Set((server.assessment.rubric ?? []).map(item => item.question))];
  const currentCopyIndex = assessment.data?.copies.findIndex(item => item.id === copy.id) ?? -1;
  const next = assessment.data?.copies[currentCopyIndex + 1];
  const roster = server.roster ?? assessment.data?.roster ?? [];
  const savedMask = server.copy.masks?.find(mask => mask.page_id === page?.id);
  const displayName = hideIdentity ? `Copie ${copy.id}` : server.student ? `${server.student.prenom} ${server.student.nom}` : `Copie ${copy.id}`;
  async function mutate(path: string, body: object, expectedVersion?: number) {
    if (!await persist()) throw new Error('Enregistrez les retouches avant de poursuivre.');
    if (expectedVersion !== undefined && version() !== expectedVersion) {
      throw new Error('La copie a changé. Actualisez les scans candidats avant de confirmer.');
    }
    await api(base + path, 'POST', { ...body, version: version() });
    await refresh();
    refreshState();
  }
  function confirmNote(id: string) {
    void action.run(async () => {
      await mutate(`/annotations/${encodeURIComponent(id)}/confirm`, {});
    }, 'Annotation confirmée.');
  }
  async function submitJob(path: string, body: object) {
    if (!await persist()) throw new Error('Enregistrez les retouches avant de poursuivre.');
    return api<Job>(base + path, 'POST', { ...body, version: version() });
  }
  async function detectIdentity(pageId: number) {
    if (!await persist()) throw new Error('Enregistrez les retouches avant de lancer la lecture locale.');
    const endpoint = base + `/pages/${pageId}/identity-proposals/jobs`;
    return api<Job>(endpoint, 'POST', { version: version(), workspace });
  }
  const labels: Record<SaveState, string> = { saved: 'Enregistré', queued: 'Sauvegarde prévue', saving: 'Enregistrement…', review: 'Retouche à confirmer', failed: 'Sauvegarde à relancer', conflict: 'Conflit de version' };
  return <>
    <Heading title={displayName} subtitle={server.assessment.title}
      eyebrow={<a href={`#/evaluations/${server.assessment.id}/${posteActif ? 'circuit' : currentMode}`}><ArrowLeft size={14}/> Retour à l’évaluation</a>}
      actions={<><Tag tone={copy.finalized ? 'ready' : ''}>{copyStatus(copy)}</Tag><Tag tone={status === 'saved' ? 'ready' : 'warn'}>{status === 'saving' ? <LoaderCircle size={14} className="spin"/> : status === 'saved' ? <Check size={14}/> : <Save size={14}/>}<span role="status">{labels[status]}</span></Tag></>}/>
    <nav className="steps studio-nav" aria-label="Étapes de la copie">
      {posteActif ? <ButtonLink to={`/evaluations/${server.assessment.id}/circuit`}>Poste enseignant</ButtonLink> :
        [{ id: 'lecture', label: 'Lecture', icon: BookOpen }, { id: 'correction', label: 'Correction', icon: FileStack }, { id: 'validation', label: 'Validation', icon: ClipboardCheck }].map(({ id, label, icon: Icon }) =>
        <a key={id} href={'#' + base + '/' + id} aria-current={currentMode === id ? 'step' : undefined}><Icon size={17}/>{label}</a>)}
      {next && <ButtonLink to={`/copies/${next.id}/${currentMode}?${new URLSearchParams({ question, ...(hideIdentity ? { pseudonyme: '1' } : {}) })}`}>Copie suivante <ArrowRight size={15}/></ButtonLink>}
    </nav>
    {!hideIdentity && server.student && <div className="row">
      <a className="text-link" href={`#/evaluations/${server.assessment.id}/conditions?eleve=${server.student.id}`}>Conditions de correction</a>
    </div>}
    {copy.variant_needs_review && <p className="notice caution">Les conditions de cette variante doivent être confirmées avant de valider la copie.</p>}
    {status === 'review' && draft.impact && <ReadingImpact impact={draft.impact} reason={readingReason} setReason={setReadingReason}
      confirm={() => { void persist(readingReason).then(saved => { if (saved) setReadingReason(''); }); }}
      cancel={() => { draft.cancel(); viderHistorique(); setReadingReason(''); }}/>}
    {(status === 'failed' || status === 'conflict') && <div className="form-stack error-box">
      <Feedback error={draft.message}/>
      {status === 'conflict' ? <div className="row"><p>Vos retouches sont encore affichées. Copiez-les avant de charger la version enregistrée.</p>
        {draft.hasReadingEdit && <button type="button" onClick={() => void action.run(draft.refreshImpact)}>Actualiser l’aperçu</button>}
        <button type="button" onClick={() => {
          if (window.confirm('Abandonner la retouche locale pour charger la version enregistrée ?')) void action.run(() => refresh(true));
        }}>Charger la version enregistrée</button></div> : <button type="button" onClick={() => void persist()}>Relancer l’enregistrement</button>}
    </div>}
    <Feedback {...action}/>
    {!hideIdentity && <PreparedProvenance copy={copy.id} workspace={workspace}/>}
    <details className="copy-controls" open={cible === 'assemblage' || undefined}>
      <summary>Attribution, complétude et affichage <span className="hint">Raccourcis : ← → pages · Ctrl+S enregistrer · Alt+↑/↓ doutes</span></summary>
      <div className="form-stack"><div className="fields">
        <label>Élève<select id="regler-assemblage" value={copy.student_id ?? ''} onChange={e => edit({ student_id: e.target.value ? Number(e.target.value) : null })}><option value="">Attribution à vérifier</option>{roster.map(student =>
          <option key={student.id} value={student.id}>{hideIdentity ? student.student_id : `${student.nom} ${student.prenom} · ${student.student_id}`}</option>)}</select></label>
        <label>Présence<select value={copy.attendance} onChange={e => edit({ attendance: e.target.value })}>{attendance.map(item => <option value={item.value} key={item.value}>{item.label}</option>)}</select></label>
        <label className="check"><input type="checkbox" checked={copy.complete} disabled={!page} onChange={e => edit({ complete: e.target.checked })}/> Toutes les pages attendues sont présentes</label>
        <label className="check"><input type="checkbox" checked={hideIdentity} onChange={e => setHideIdentity(e.target.checked)}/> Afficher un pseudonyme</label>
      </div><div className="row">
        <label className="range">Largeur de la copie<input type="range" min={32} max={68} value={disposition.largeurs.scan} onChange={e => disposition.redimensionner('scan', Number(e.target.value))}/></label>
        {currentMode === 'correction' && <label className="range">Largeur des critères<input type="range" min={40} max={80} value={disposition.largeurs.rubric} onChange={e => disposition.redimensionner('rubric', Number(e.target.value))}/></label>}
      </div></div>
    </details>
    <div className="studio-layout" style={disposition.colonnesLecture}>
      <div className="studio-sticky">
        <Scan pages={server.pages} page={page} regions={copy.regions} region={selected} onPage={openPage} onRegion={choose}
          drawing={drawing && drawing.page === page?.id && drawing.rotation === (page.rotation ?? 0) ? {
            key: drawing.key, mode: drawing.kind === 'mask' ? 'mask' : 'region', initial: drawing.kind === 'move' ? selected?.box : undefined,
            complete: draw, cancel: cancelDrawing,
          } : undefined}
          masks={masks.find(mask => mask.page_id === page?.id)?.boxes}
          previewCopy={privacy && savedMask && status === 'saved' ? copy.id : undefined}
          previewDraft={Boolean(savedMask && !savedMask.approved)}
          rotating={action.loading} onRotate={page ? () => void action.run(async () => {
            if (!await persist()) throw new Error('Enregistrez d’abord les retouches.');
            await api(`/pages/${page.id}`, 'PATCH', { rotation: ((page.rotation ?? 0) + 90) % 360, expected_rotation: page.rotation ?? 0 });
            await refresh();
          }) : undefined}/>
      </div>
      <div className="studio-review" id="regler-masquage" tabIndex={-1}>
        {currentMode === 'lecture' && <>
          <div className="row studio-options"><button type="button" onClick={basculerMasquage} aria-pressed={privacy}><Shield size={17}/>{privacy ? 'Revenir à la transcription' : 'Vérifier le masquage'}</button>
            {sortedIssues(copy.regions).length > 0 && <button type="button" onClick={() => { setPrivacy(false); choose(sortedIssues(copy.regions)[0]); }}><Eye size={17}/> Incertitude prioritaire</button>}</div>
          {privacy ? <Privacy pageId={page?.id} masks={masks} change={value => edit({ masks: value })} start={() => startDrawing('mask')} drawing={drawing?.kind === 'mask'}>
            {page && <IdentityPanel key={`${page.id}-${page.digest}-${page.rotation}`} detect={() => detectIdentity(page.id)}
              latestPath={`${base}/pages/${page.id}/identity-proposals/jobs/latest?workspace=${workspace}`} onResult={refresh}
              roster={roster} anonymous={hideIdentity} localOcr={health.data?.local_ocr}/>}
          </Privacy> :
            <Reading regions={copy.regions} selected={selected} choose={choose} update={changeRegion} add={() => startDrawing('add')} undo={annulerRegions} canUndo={canUndo} change={regions} questions={questions} criteria={server.assessment.rubric} draw={drawing?.kind === 'add'}
            merge={mergeRegions} acceptedBySample={copy.reading_acceptances}
            confirmIndividually={region => void action.run(async () => {
              if (!await persist()) throw new Error('Enregistrez les retouches avant de poursuivre.');
              await api(`/reading-qualifications/copies/${copy.id}/regions/${encodeURIComponent(region.id)}/confirm-individually?workspace=${workspace}`,
                'POST', { confirmed: true, version: version() });
              await refresh();
            }, 'Vérification individuelle enregistrée.')}
            onReposition={() => startDrawing('move')}/>}
          {!privacy && <ReadingPolicies key={copy.id} workspace={workspace} copy={copy} assessmentId={server.assessment.id}
            version={version} persist={persist} refresh={refresh} choose={choose}/>}
          <LocalRead pageId={page?.id} health={health.data} submit={submitJob} refresh={refresh}/>
          <StudioRescan page={page} pages={server.pages} requests={copy.rescan_requests ?? []}
            base={base} version={server.copy.version} anonymous={hideIdentity} busy={action.loading} run={action.run} mutate={mutate}
            replaced={remplacerPage}/>
          {page && (health.data?.migration ?? 0) >= 4 && <PageVariants key={page.id} page={page} region={selected}
            applySelection={async (variantId, box) => {
              if (!selected) return;
              if (!await persist()) throw new Error('Confirmez ou annulez d’abord la retouche en cours.');
              const projected = await api<Region>(base + `/regions/${selected.id}/variant-selection/projection`, 'POST',
                { version: version(), variant_id: variantId, box });
              changeRegion(projected);
            }}/>}
          <AiPanel copy={copy} kind="read" question={question} version={version} persist={persist} refresh={refresh}/>
        </>}
        {currentMode === 'correction' && <>
          <div className="grading-layout" style={disposition.colonnesCorrection}>
            <ReferencePanel data={server} question={question}/>
            <GradePanel data={server} copy={copy} selected={selected} onChoose={choose} decide={body => mutate('/decisions', body)}
              saveOral={async (criterionId, body) => {
                if (!await persist()) throw new Error('Enregistrez les retouches avant de poursuivre.');
                await api(base + '/oral-evidence/' + encodeURIComponent(criterionId), 'PUT', { ...body, version: version() });
                await refresh();
              }} question={question} setQuestion={setQuestion}/>
          </div>
          <AnnotationPanel items={copy.annotations} origins={copy.annotation_origins} regions={copy.regions} criteria={server.assessment.rubric} selected={selected} choose={choose} onChange={items => edit({ annotations: items })} confirm={confirmNote}/>
          <Checks copyId={copy.id} region={selected} health={health.data} submit={submitJob}/>
          <AiPanel copy={copy} kind="grade" question={question} version={version} persist={persist} refresh={refresh}
            structured={!!server.assessment.structured_rubric}/>
        </>}
        {currentMode === 'validation' && <>
          <ValidatePanel copy={copy} feedback={(value, source = 'human') => edit({ feedback: value, feedback_source: source })}
            editSummary={value => edit({ copy_summary: value })} finalize={() => mutate('/finalize', {})} isDirty={status !== 'saved'}
            snapshots={server.snapshots} saveCurrent={persist} refreshCopy={refresh}/>
          <AnnotationPanel items={copy.annotations} origins={copy.annotation_origins} regions={copy.regions} criteria={server.assessment.rubric} selected={selected} choose={choose} onChange={items => edit({ annotations: items })} confirm={confirmNote}/>
        </>}
        {!!server.history?.length && <details className="copy-controls"><summary>Historique des retouches</summary><ul className="history-list">{server.history.map(item =>
          <li key={item.version}><span>Version {item.version}</span><strong>{item.kind}{item.reason && ` · ${item.reason}`}</strong><time dateTime={item.date}>{new Date(item.date).toLocaleString('fr-FR', { timeZone: 'Africa/Tunis' })}</time>
            {item.version < copy.version && <button type="button" className="small" disabled={action.loading || status !== 'saved'}
              aria-label={`Restaurer la lecture de la version ${item.version}`} onClick={() => {
                if (window.confirm(`Restaurer les lectures, annotations et l’appréciation de la version ${item.version} ? Les décisions concernées seront à réexaminer.`)) {
                  void action.run(async () => {
                    await mutate(`/history/${item.version}/restore`, {});
                    viderHistorique();
                  }, `Lecture de la version ${item.version} restaurée.`);
                }
              }}>Restaurer la lecture</button>}
            {item.version < copy.version && <button type="button" className="small" disabled={action.loading}
              onClick={() => void action.run(async () => {
                const history = await api<{ data: { decisions: Record<string, Decision> } }>(`${base}/history/${item.version}`);
                setPastDecisions({ version: item.version, decisions: history.data.decisions });
              })}>Voir les décisions</button>}
          </li>)}</ul>
          {pastDecisions && <div className="form-stack">
            <h3>Décisions de la version {pastDecisions.version}</h3>
            {Object.values(pastDecisions.decisions).length === 0 && <p>Aucune décision enregistrée dans cette version.</p>}
            {Object.entries(pastDecisions.decisions).map(([key, decision]) => <div key={key} className="proposal">
              <strong>{key} · {formatScore(decision.points)}</strong>
              <p>{decision.motive}</p>
              {decision.status !== 'a_revoir' && <button type="button" className="small" disabled={action.loading || status !== 'saved'}
                onClick={() => { if (window.confirm(`Rétablir la décision ${key} de la version ${pastDecisions.version} ?`)) {
                  void action.run(async () => {
                    await mutate(`/history/${pastDecisions.version}/decisions/${encodeURIComponent(key)}`, {});
                    setPastDecisions(undefined);
                  }, 'Décision rétablie dans une nouvelle version.');
                } }}>Rétablir cette décision</button>}
            </div>)}
          </div>}
        </details>}
      </div>
    </div>
  </>;
}

export function CopyStudio({ id, mode, anonymous, workspace, refresh }: WorkspaceProps & { id: number; mode?: string; anonymous: boolean }) {
  const resource = useResource<CopyData>(`/copies/${id}`);
  if (!resource.data) return resource.error ? <Feedback error={resource.error}/> : <Loading/>;
  return <CopyWorkspace initial={resource.data} mode={mode} anonymous={anonymous} workspace={workspace} refresh={refresh}/>;
}
