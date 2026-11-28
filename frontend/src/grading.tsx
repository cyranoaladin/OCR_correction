import { useState } from 'react';
import { Check, CircleCheck, MessageSquarePlus, Trash2 } from 'lucide-react';
import { ApiFeedback, originLabel } from './api-feedback.tsx';
import { RemediationSuggestions } from './remediation.tsx';
import { CopyPdfExports } from './pdf-exports.tsx';
import { api, apiRoot } from './api.ts';
import { errorKinds, formatScore, grade, pointsInput } from './logic.ts';
import { Empty, Feedback, Tag, useAction } from './ui.tsx';
import type { Annotation, Copy, CopyData, Criterion, CriterionState, ErrorKind, ProposalStatus, Region } from './types.ts';

type DecisionInput = { criterion_id: string; points: string | null; region_id: string | null; motive: string; neutralized: boolean; error_kind: ErrorKind | null;
  oral_evidence_version?: number };
type SaveOral = (criterionId: string, data: { observed_on: string; response: string; confirmed: true }) => Promise<void>;
const criterionStateLabels: Record<CriterionState, string> = {
  non_evalue: 'Non évalué',
  en_attente_lecture: 'Lecture en attente',
  en_attente_references: 'Références en attente',
  en_attente_arbitrage: 'Arbitrage en attente',
  evalue: 'Évalué',
  neutralise: 'Neutralisé',
};
const proposalStatusLabels: Record<ProposalStatus, string> = {
  valide: 'Maximum proposé', partiel: 'Crédit partiel proposé', incorrect: 'Tentative à zéro proposée',
  non_traite: 'Absence de réponse proposée', a_verifier: 'Points en attente',
};
const decisionReasons = [
  'La preuve satisfait le critère du barème.',
  'Crédit partiel selon la règle du barème. Préciser la partie validée.',
  'La conclusion est présente. La justification reste à préciser.',
];
function OralEditor({ copy, item, save }: { copy: Copy; item: Criterion; save: SaveOral }) {
  const evidence = copy.oral_evidence?.[item.id];
  const action = useAction();
  return <form className="form-stack tight" onSubmit={event => {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    void action.run(() => save(item.id, { observed_on: String(fields.get('observed_on')),
      response: String(fields.get('response')), confirmed: true }), 'Constat oral enregistré.');
  }}>
    <h4>Constat de réponse orale</h4>
    {evidence && <small>Version {evidence.version} · {evidence.author} · Barème v{evidence.rubric_version}</small>}
    <label>Date de la réponse orale<input type="date" name="observed_on" required defaultValue={evidence?.observed_on}/></label>
    <label>Réponse constatée<textarea name="response" required maxLength={4000} defaultValue={evidence?.response}/></label>
    <label className="check"><input type="checkbox" required/> Réponse observée et rattachée à ce critère</label>
    <button type="submit" className="small" disabled={action.loading || !copy.student_id || copy.attendance !== 'present'}>
      Enregistrer le constat oral</button>
    <Feedback {...action}/>
  </form>;
}

function DecisionEditor({ copy, item, selected, onChoose, decide, saveOral }: {
  copy: Copy; item: Criterion; selected?: Region; onChoose: (region: Region) => void; decide: (data: DecisionInput) => Promise<void>;
  saveOral: SaveOral;
}) {
  const action = useAction();
  const decision = copy.decisions?.[item.id];
  const proposal = Array.isArray(copy.proposals) ? copy.proposals.find(proposal => proposal.criterion_id === item.id) : copy.proposals?.[item.id];
  const [points, setPoints] = useState(decision?.points ?? '');
  const [motive, setMotive] = useState(decision?.motive ?? '');
  const [regionId, setRegionId] = useState(decision?.region_id ?? (selected?.validated && ['', item.question].includes(selected.question) ? selected.id : ''));
  const [neutralized, setNeutralized] = useState(decision?.status === 'neutralise');
  const [errorKind, setErrorKind] = useState<ErrorKind | ''>(decision?.error_kind ?? '');
  const oral = item.evidence_mode === 'oral';
  const evidence = copy.oral_evidence?.[item.id];
  const allowsCategory = !neutralized && !!(oral ? evidence : regionId) && !!pointsInput(points)
    && Number(pointsInput(points)) < Number(pointsInput(item.max));
  const allowed = copy.regions.filter(r => r.validated && (copy.additional_evidence?.[item.id]?.includes(r.id)
    || [item.question, ''].includes(r.question) && (!r.criterion_ids?.length || r.criterion_ids.includes(item.id)))
    && (!copy.score?.proposal_score || !(r.crossed_out || r.contradiction || r.unreadable)));
  const blocked = copy.score?.blocked?.includes(item.id);
  const referencesBlocked = copy.score?.reference_blocked?.includes(item.id);
  const status = copy.score?.criterion_states?.[item.id];
  return <details className="decision-card">
    <summary><span><small>{item.id}</small><strong>{item.label}</strong>{status && <small>{criterionStateLabels[status]}</small>}</span>
      <b>{formatScore(!status || status === 'evalue' ? decision?.points : null)} / {formatScore(item.max)}</b></summary>
    {oral && <OralEditor key={evidence?.version ?? 'new'} copy={copy} item={item} save={saveOral}/>}
    <form className="form-stack tight" onSubmit={event => {
      event.preventDefault();
      void action.run(() => decide({ criterion_id: item.id, points: neutralized ? null : pointsInput(points), motive,
        region_id: neutralized || oral ? null : regionId || null, neutralized, error_kind: allowsCategory && errorKind || null,
        ...(oral && evidence && !neutralized ? { oral_evidence_version: evidence.version } : {}) }), 'Décision enregistrée.');
    }}>
      {item.rules && <div className="reference-text">{item.rules}</div>}
      {blocked && <div className="notice caution">Arbitrez la lecture avant d’attribuer des points. Si le barème autorise la neutralisation, motivez la décision.</div>}
      {referencesBlocked && <div className="notice caution">Confirmez les références de cette question dans les Documents de l’évaluation.</div>}
      {!!item.values?.length && <div className="hint">Points autorisés · {item.values.map(formatScore).join(' · ')}</div>}
      {decision?.status === 'a_revoir' && <Tag tone="warn">Décision précédente à revoir</Tag>}
      {proposal && !oral && <div className="proposal"><div className="row"><Tag tone={proposal.stale ? 'warn' : ''}>{proposal.stale ? 'Proposition ancienne' : 'Proposition IA'} · {formatScore(proposal.points)} pt</Tag>
        {!proposal.stale && !blocked && !referencesBlocked && proposal.points !== null && <button type="button" className="small" onClick={() => {
          setPoints(proposal.points ?? ''); setRegionId(proposal.region_id ?? ''); setMotive(proposal.observation); setNeutralized(false);
        }}>Reporter pour examen</button>}</div><p>{proposal.observation}</p>{proposal.quote && <blockquote>{proposal.quote}</blockquote>}
        {proposal.status && <p className="hint">{proposalStatusLabels[proposal.status]}</p>}
        {proposal.proof_page && <><p className="hint">Page {proposal.proof_page.page_pdf} de la copie</p>
          <details><summary>Détails techniques</summary><p>Document source <code>{proposal.proof_page.source_file_id}</code> · page {proposal.proof_page.source_page} · version de lecture {proposal.reading_revision}</p></details></>}
        {proposal.erreur_source && <p className="hint">Origine de l’erreur reportée à vérifier · {proposal.erreur_source}</p>}
        {proposal.previous_analysis && <details>
          <summary>Comparer à l’analyse précédente</summary>
          <p>Points proposés auparavant · {formatScore(proposal.previous_analysis.points)}</p>
          <p>{proposal.previous_analysis.observation}</p>
          {proposal.previous_analysis.quote && <blockquote>{proposal.previous_analysis.quote}</blockquote>}
        </details>}
      </div>}
      <div className="fields"><label>Points retenus<input inputMode="decimal" value={points} onChange={e => setPoints(e.target.value)}
        disabled={neutralized || blocked || referencesBlocked || oral && !evidence}/></label>
        {oral ? evidence && <p className="hint">Preuve utilisée · constat oral v{evidence.version}</p> : <label>Preuve<select aria-label="Preuve" value={regionId} onChange={e => {
          setRegionId(e.target.value); const region = allowed.find(r => r.id === e.target.value); if (region) onChoose(region);
        }}><option value="">Sélectionner une région validée</option>{allowed.map((r, index) => <option value={r.id} key={r.id}>{`${r.question || 'Région'} · ${r.text.slice(0, 60) || 'preuve visuelle'} (${index + 1})`}</option>)}</select></label>}</div>
      <label>Motif de la décision<textarea rows={2} value={motive} onChange={e => setMotive(e.target.value)} placeholder="Appliquez la règle du barème ou précisez l’absence constatée."/></label>
      {allowsCategory && <label>Catégorie de l’erreur observée<select value={errorKind} onChange={e => setErrorKind(e.target.value as ErrorKind | '')}>
        <option value="">Non classée</option>
        {Object.entries(errorKinds).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>}
      <label>Motif réutilisable<select value="" onChange={e => { if (e.target.value) setMotive(e.target.value); }}>
        <option value="">Choisir une formulation à adapter</option>
        {decisionReasons.map(reason => <option key={reason}>{reason}</option>)}
      </select></label>
      <div className="row"><label className="check"><input type="checkbox" checked={neutralized} disabled={referencesBlocked || !copy.complete || copy.attendance !== 'present'} onChange={e => setNeutralized(e.target.checked)}/> Neutraliser ce critère</label>
        <button className="primary small" disabled={action.loading || referencesBlocked}><Check size={16}/> Enregistrer les points</button></div>
      <Feedback {...action}/>
    </form>
  </details>;
}
export function GradePanel({ data, copy, selected, onChoose, decide, saveOral, question, setQuestion }: {
  data: CopyData; copy: Copy; selected?: Region; onChoose: (region: Region) => void; decide: (payload: DecisionInput) => Promise<void>;
  question: string; setQuestion: (value: string) => void; saveOral: SaveOral;
}) {
  const all = data.assessment.rubric ?? [];
  const questions = [...new Set(all.map(c => c.question))];
  const bounds = copy.score?.bounds_on_20;
  const proposed = copy.score?.proposal_score;
  const hasProposals = Array.isArray(copy.proposals) ? copy.proposals.some(item => !!item.status && !item.stale)
    : Object.values(copy.proposals ?? {}).some(item => !!item.status && !item.stale);
  return <div className="studio-pane grading-pane">
    <div className="pane-title"><h2>Critères et points</h2><Tag>{formatScore(copy.score?.total)} / {formatScore(copy.score?.maximum)} pts</Tag></div>
    <div className="form-stack">
      {!!questions.length && <label>Afficher par question<select value={question} onChange={e => setQuestion(e.target.value)}><option value="">Copie entière</option>{questions.map(q => <option key={q}>{q}</option>)}</select></label>}
      {(copy.score?.missing?.length ?? 0) > 0 && <Tag tone="warn">{copy.score?.missing?.length} critère(s) à examiner · {formatScore(copy.score?.pending)} pt(s) en attente</Tag>}
      {bounds?.[0] != null && !copy.score?.grade && <p className="hint">Note finale en attente. Plage selon les décisions retenues · {formatScore(bounds[0])} à {formatScore(bounds[1])} sur 20.</p>}
      {hasProposals && proposed?.bounds_on_20[0] != null && <p className="hint">Plage selon les propositions · {formatScore(proposed.bounds_on_20[0])} à {formatScore(proposed.bounds_on_20[1])} sur 20.</p>}
      {all.length ? all.filter(item => !question || item.question === question).map(item =>
        <DecisionEditor key={item.id} copy={copy} item={item} selected={selected} onChoose={onChoose} decide={decide} saveOral={saveOral}/>)
      : <Empty title="Aucun barème enregistré"><a className="text-link" href={`#/evaluations/${data.assessment.id}/documents`}>Ouvrir les documents</a></Empty>}
    </div>
  </div>;
}
export function ReferencePanel({ data, question }: { data: CopyData; question: string }) {
  const structured = Object.entries(data.assessment.question_references ?? {});
  const visible = structured.filter(([id]) => !question || id === question);
  return <div className="studio-pane reference-pane">
    <div className="pane-title"><h2>Références</h2>{question && <Tag>{question}</Tag>}</div>
    <div className="form-stack">
      {visible.map(([id, item]) => <details key={id} open={Boolean(question)}>
        <summary>{item.exercise} · {id}</summary>
        <div className="form-stack tight">
          <div className="reference-text">{item.statement}</div>
          {item.instructions && <div className="reference-text">{item.instructions}</div>}
          {item.dependencies?.length ? <p className="hint">Questions prérequises · {item.dependencies.join(', ')}</p> : null}
          {!!item.figure_ids?.length && <div className="row">{item.figure_ids.map((page, index) =>
            <a key={page} className="reference-thumb" href={`${apiRoot}/pages/${page}/image`} target="_blank" rel="noreferrer">
              <img src={`${apiRoot}/pages/${page}/image?thumbnail=true`} loading="lazy" alt={`Figure ${index + 1} de ${id}`}/>
            </a>)}</div>}
          {item.reference && <details><summary>Corrigé de la question</summary><div className="reference-text">{item.reference}</div></details>}
          {item.variants && <details><summary>Variantes admises</summary><div className="reference-text">{item.variants}</div></details>}
        </div>
      </details>)}
      {structured.length > 0 && visible.length === 0 && <Empty title="Références de cette question à compléter">
        <a className="text-link" href={`#/evaluations/${data.assessment.id}/documents`}>Ouvrir les documents</a>
      </Empty>}
      {structured.length === 0 && <>
        <details open><summary>Sujet</summary><div className="reference-text">{data.assessment.subject || 'Aucun énoncé textuel enregistré.'}</div></details>
        <details><summary>Corrigé de référence</summary><div className="reference-text">{data.assessment.reference || 'Aucun corrigé textuel enregistré.'}</div></details>
      </>}
    </div>
  </div>;
}
export function AnnotationPanel({ items, regions, criteria, selected, choose, onChange, confirm, origins }: {
  items: Annotation[]; regions: Region[]; selected?: Region; choose: (region: Region) => void; onChange: (items: Annotation[]) => void;
  criteria: Criterion[]; confirm: (id: string) => void; origins?: Copy['annotation_origins'];
}) {
  const [draft, setDraft] = useState('');
  const [newKind, setNewKind] = useState('méthode');
  const [newCriterion, setNewCriterion] = useState<{ regionId: string; id: string }>();
  const [visible, setVisible] = useState(true);
  const [editing, setEditing] = useState<string>();
  function update(item: Annotation, fields: Partial<Annotation>) {
    onChange(items.map(value => value.id === item.id ? { ...value, ...fields } : value));
  }
  function choices(region?: Region) {
    return region ? criteria.filter(item => (!region.question || item.question === region.question)
      && (!region.criterion_ids?.length || region.criterion_ids.includes(item.id))) : [];
  }
  function criterionOptions(options: Criterion[]) {
    return <><option value="">Sans rattachement</option>{options.map(item =>
      <option key={item.id} value={item.id}>{item.question} · {item.label} ({item.id})</option>)}</>;
  }
  const newChoices = choices(selected);
  const criterionId = newCriterion && newCriterion.regionId === selected?.id &&
    newChoices.some(item => item.id === newCriterion.id) ? newCriterion.id : '';
  return <div className="studio-pane annotation-pane">
    <div className="pane-title"><h2>Annotations</h2><Tag>{items.length}</Tag></div>
    {items.length > 0 && <div className="annotation-list">
      {items.map((item, index) => <details key={item.id} open={editing === item.id}
        onToggle={event => { if (event.currentTarget.open) setEditing(item.id); else if (editing === item.id) setEditing(undefined); }}>
        <summary><span>{index + 1}. {item.text.slice(0, 55) || 'Annotation'}</span>{item.needs_review && <Tag tone="warn">À relire</Tag>}</summary>
        <div className="form-stack tight">
          {item.author && <p className="hint">Éditée par {item.author.replaceAll('_', ' ')} en version {item.revision}</p>}
          {origins?.[item.id] && <p className="hint">{originLabel(origins[item.id])}</p>}
          {item.needs_review && <button className="small" type="button" onClick={() => confirm(item.id)}>Confirmer cette annotation</button>}
          <label>Texte<textarea rows={3} value={item.text} onChange={e => update(item, { text: e.target.value })}/></label>
          <label>Région d’ancrage<select value={item.region_id} onChange={e => {
            const next = regions.find(r => r.id === e.target.value);
            if (next) {
              update(item, { region_id: next.id, margin_position: null,
                criterion_id: choices(next).some(value => value.id === item.criterion_id) ? item.criterion_id : null });
              choose(next);
            }
          }}>
            {regions.map((r, i) => <option value={r.id} key={r.id}>{r.question || `Région ${i + 1}`} · {r.text.slice(0, 32)}</option>)}</select></label>
          <label>Critère de cette annotation<select value={item.criterion_id ?? ''} onChange={e => update(item, { criterion_id: e.target.value || null })}>
            {criterionOptions(choices(regions.find(region => region.id === item.region_id)))}
          </select></label>
          <label className="check"><input type="checkbox" checked={item.highlight ?? false}
            onChange={e => update(item, { highlight: e.target.checked })}/> Surligner la région sur le PDF annoté</label>
          <label className="check"><input type="checkbox" checked={item.margin_position != null}
            onChange={e => update(item, { margin_position: e.target.checked ? .5 : null })}/> Déplacer le repère dans la marge</label>
          {item.margin_position != null && <label>Position verticale du repère
            <input type="range" min={0} max={100} value={Math.round(item.margin_position * 100)}
              onChange={e => update(item, { margin_position: Number(e.target.value) / 100 })}/>
          </label>}
          <div className="row"><label className="check"><input type="checkbox" checked={item.visible} onChange={e => update(item, { visible: e.target.checked })}/> Visible sur le PDF</label>
            <button type="button" className="icon-button danger-text" aria-label={`Supprimer l’annotation ${index + 1}`} onClick={() => onChange(items.filter(value => value.id !== item.id))}><Trash2 size={17}/></button></div>
        </div>
      </details>)}
    </div>}
    <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      if (!selected || !draft.trim()) return;
      const id = crypto.randomUUID();
      onChange([...items, { id, region_id: selected.id, text: draft.trim(), visible, kind: newKind, criterion_id: criterionId || null }]);
      setDraft(''); setNewCriterion(undefined); setEditing(id);
    }}>
      <label>Nouvelle annotation<textarea rows={3} value={draft} onChange={e => setDraft(e.target.value)} placeholder="Décrivez l’observation et proposez une action."/></label>
      <div className="fields"><label>Catégorie<select value={newKind} onChange={e => setNewKind(e.target.value)}>
        {['réussite', 'erreur', 'justification insuffisante', 'méthode', 'précision', 'lecture à vérifier'].map(item => <option key={item}>{item}</option>)}
      </select></label><label>Critère de la nouvelle annotation<select value={criterionId} disabled={!selected} onChange={e => {
        if (selected) setNewCriterion({ regionId: selected.id, id: e.target.value });
      }}>{criterionOptions(newChoices)}</select></label>
      <label className="check align-end"><input type="checkbox" checked={visible} onChange={e => setVisible(e.target.checked)}/> Visible sur le PDF</label></div>
      <button type="submit" disabled={!selected || !draft.trim()}><MessageSquarePlus size={17}/> Ajouter à la région sélectionnée</button>
    </form>
  </div>;
}

type DraftResult = { id: string; question: string; label: string; points: string | null; max: string;
  state: CriterionState; page_id: number | null; region_id: string | null };
type DraftFeedback = { draft: string; positive: DraftResult[]; priorities: DraftResult[];
  results: DraftResult[]; annotation_suggestions: Array<DraftResult & { text: string }> };

export function ValidatePanel({ copy, feedback, finalize, isDirty, snapshots, saveCurrent, refreshCopy, editSummary }: {
  copy: Copy; saveCurrent: () => Promise<boolean>; feedback: (value: string, source?: 'local' | 'human') => void;
  finalize: () => Promise<void>; isDirty: boolean; snapshots?: CopyData['snapshots']; refreshCopy: () => Promise<void>;
  editSummary: (value: string) => void;
}) {
  const action = useAction();
  const draftAction = useAction();
  const [draft, setDraft] = useState<DraftFeedback>();
  const [options, setOptions] = useState({ length: 'standard', tone: 'tu', detail: 'preuves', density: 'priorites' });
  const value = grade(copy.score);
  return <div className="studio-pane">
    <div className="pane-title"><h2>Résultat et validation</h2><Tag tone={copy.finalized ? 'ready' : 'warn'}>{copy.finalized ? 'Validée' : 'À valider'}</Tag></div>
    <div className="form-stack">
      <div className="report-metrics compact">
        <div><span>Points retenus</span><strong>{formatScore(copy.score?.total)} / {formatScore(copy.score?.maximum)}</strong></div>
        <div><span>Note sur 20</span><strong>{value ?? '—'}</strong></div>
      </div>
      {value === null && <p className="hint">Confirmez l’attribution, vérifiez les pages et tranchez les critères en attente avant de valider.</p>}
      {!!copy.feedback_warnings?.length && <div className="notice caution" role="status"><div>
        <strong>Formulations à relire</strong><ul>{copy.feedback_warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>
      </div></div>}
      <label>Appréciation<textarea value={copy.feedback ?? ''} onChange={e => feedback(e.target.value)} rows={8} placeholder="Précisez les réussites observées, la priorité de travail et une action réalisable."/></label>
      {copy.feedback_needs_review && <div className="notice caution" role="status">
        <span>Relisez l’appréciation après la modification de la copie ou de sa correction.</span>
        <button type="button" onClick={() => feedback(copy.feedback ?? '')}>Confirmer l’appréciation</button>
      </div>}
      <details className="details-block">
        <summary>Réglages du brouillon d’appréciation</summary>
        <div className="fields" onChange={() => setDraft(undefined)}>
          <label>Longueur<select value={options.length} onChange={event => setOptions({ ...options, length: event.target.value })}>
            <option value="standard">Standard</option><option value="court">Courte</option></select></label>
          <label>Adresse à l’élève<select value={options.tone} onChange={event => setOptions({ ...options, tone: event.target.value })}>
            <option value="tu">Tutoiement</option><option value="vous">Vouvoiement</option></select></label>
          <label>Niveau de détail<select value={options.detail} onChange={event => setOptions({ ...options, detail: event.target.value })}>
            <option value="preuves">Points et observations</option><option value="synthese">Synthèse</option></select></label>
          <label>Densité des annotations proposées<select value={options.density} onChange={event => setOptions({ ...options, density: event.target.value })}>
            <option value="aucune">Aucune</option><option value="priorites">Priorités</option><option value="detaillee">Priorités et réussites</option></select></label>
        </div>
      </details>
      <div className="row">
        <button type="button" disabled={draftAction.loading} onClick={() => void draftAction.run(async () => {
          if (!await saveCurrent()) throw new Error('Enregistrez les retouches avant de préparer le brouillon.');
          setDraft(await api<DraftFeedback>(`/copies/${copy.id}/feedback/draft?${new URLSearchParams(options)}`));
        })}>Préparer un brouillon d’appréciation</button>
      </div>
      {draft && <div className="proposal">
        <div className="row"><Tag>Brouillon local</Tag><Tag>{draft.positive.length} réussite(s)</Tag><Tag>{draft.priorities.length} priorité(s)</Tag></div>
        {draft.draft ? <div className="reference-text">{draft.draft}</div>
          : <p className="hint">Une décision avec preuve localisée permet de préparer un brouillon.</p>}
        <details><summary>Détail des résultats</summary><ul className="plain-list">{draft.results.map(item =>
          <li key={item.id}>{item.question} · {item.label} · {formatScore(item.points)} / {formatScore(item.max)} · {criterionStateLabels[item.state]}</li>
        )}</ul></details>
        {draft.annotation_suggestions.length > 0 && <details><summary>Annotations proposées · {draft.annotation_suggestions.length}</summary>
          <ul className="plain-list">{draft.annotation_suggestions.map(item => <li key={item.id}>
            {item.text} {item.page_id && <a className="text-link" href={`${apiRoot}/pages/${item.page_id}/image`} target="_blank" rel="noreferrer">Page de preuve</a>}
          </li>)}</ul>
        </details>}
        <div className="row">{draft.draft && <button type="button" onClick={() => {
          if (copy.feedback?.trim() && !window.confirm('Remplacer le texte de l’appréciation par ce brouillon ?')) return;
          feedback(draft.draft, 'local');
          setDraft(undefined);
        }}>Charger dans l’appréciation</button>}<button type="button" onClick={() => setDraft(undefined)}>Fermer le brouillon</button></div>
      </div>}
      <Feedback {...draftAction}/>
      <ApiFeedback copy={copy} dirty={isDirty} refreshCopy={refreshCopy} editSummary={editSummary}/>
      <RemediationSuggestions copy={copy} feedback={feedback}/>
      {!copy.finalized && <button className="primary" type="button" disabled={action.loading || value === null || isDirty || copy.feedback_needs_review || copy.summary_needs_review} onClick={() => void action.run(finalize, 'Copie validée.')}>
        <CircleCheck size={17}/> Valider la copie</button>}
      <Feedback {...action}/>
      <CopyPdfExports copy={copy} snapshots={snapshots} dirty={isDirty}/>
    </div>
  </div>;
}
