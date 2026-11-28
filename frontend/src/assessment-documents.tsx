import { Check, FileText, FileUp, Plus, Trash2 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { api, apiRoot, fileForm } from './api.ts';
import { Calibration } from './calibration.tsx';
import { formatPoints, formatScore, parseRubricCsv, textDate } from './logic.ts';
import { RemediationBank } from './remediation.tsx';
import { draftFromActive, referenceRoles, StructuredRubric } from './structured-rubric.tsx';
import type { Assessment, AssessmentData, Criterion, Curriculum, Document, DocumentFinding, Job, QuestionReference, ReferenceStatus, ReferenceWarning, StructuredRubricDraft, StructuredRubricPreview } from './types.ts';
import { ButtonLink, Empty, Feedback, Section, Tag, useAction, useCibleReparation, useResource } from './ui.tsx';

const newCriterion = (existing: Criterion[]): Criterion => {
  let index = existing.length + 1;
  while (existing.some(item => item.id === `C${index}`)) index++;
  return { id: `C${index}`, question: 'Q1', label: '', max: '1' };
};

function QuestionReferencesEditor({ rubric, references, documents, importedQuestions, questionExercises, onChange }: {
  rubric: Criterion[]; references: Record<string, QuestionReference>; documents: Document[];
  importedQuestions?: StructuredRubricPreview['questions']; questionExercises?: Record<string, string>;
  onChange: (value: Record<string, QuestionReference>) => void;
}) {
  const [selected, setSelected] = useState('');
  const questions = [...new Set(rubric.map(item => item.question).filter(Boolean))];
  const options = [...new Set([...questions, ...Object.keys(references)])];
  const value = Object.prototype.hasOwnProperty.call(references, selected) ? references[selected] : undefined;
  const imported = importedQuestions?.find(question => question.id === selected);
  const exercise = imported?.exercise ?? (Object.prototype.hasOwnProperty.call(questionExercises ?? {}, selected) ? questionExercises?.[selected] : undefined);
  const update = (changes: Partial<QuestionReference>) => onChange({ ...references, [selected]: { ...value!, ...changes } });
  return <details className="details-block">
    <summary>Références par question</summary>
    <div className="form-stack">
      <p className="hint">La correction structurée utilise les énoncés des questions demandées et de leurs dépendances. Les figures liées restent accessibles sur le poste.</p>
      <label>Question à documenter<select value={selected} onChange={event => setSelected(event.target.value)}>
        <option value="">Choisir une question du barème</option>
        {options.map(key => <option value={key} key={key}>{key}{questions.includes(key) ? '' : ' · retirée du barème'}</option>)}
      </select></label>
      {selected && exercise && <details>
        <summary>Attendus du JSON à rapprocher</summary>
        {imported?.statement && <p>Énoncé déclaré dans le fichier · {imported.statement}</p>}
        <ul className="plain-list">{rubric.filter(item => item.question === selected).map(item =>
          <li key={item.id}>{item.id} · {item.label}</li>)}</ul>
      </details>}
      {selected && (value ? <>
        <div className="fields">
          <label>Identifiant de l’exercice<input required value={value.exercise} onChange={event => update({ exercise: event.target.value })}/></label>
          <label>Questions prérequises<input value={value.dependencies?.join(',') ?? ''} onChange={event => update({ dependencies: event.target.value.split(',') })} placeholder="Q1,Q2"/></label>
          <label>Difficulté de la tâche<select value={value.difficulty ?? ''} onChange={event =>
            update({ difficulty: (event.target.value || undefined) as QuestionReference['difficulty'] })}>
            <option value="">Non renseignée</option><option value="repérage">Repérage</option>
            <option value="standard">Standard</option><option value="approfondissement">Approfondissement</option>
          </select></label>
          <label>Énoncé de la question<textarea required rows={3} value={value.statement} onChange={event => update({ statement: event.target.value })}/></label>
          <label>Consignes propres à la question<textarea rows={3} value={value.instructions ?? ''} onChange={event => update({ instructions: event.target.value })}/></label>
          <label>Corrigé de la question<textarea rows={3} value={value.reference ?? ''} onChange={event => update({ reference: event.target.value })}/></label>
          <label>Variantes admises<textarea rows={3} value={value.variants ?? ''} onChange={event => update({ variants: event.target.value })}/></label>
        </div>
        <fieldset>
          <legend>Pages à associer comme figures</legend>
          {documents.flatMap(doc => (doc.page_ids ?? []).map((id, index) => <label className="check" key={id}>
            <input type="checkbox" checked={value.figure_ids?.includes(id) ?? false} onChange={event =>
              update({ figure_ids: event.target.checked ? [...(value.figure_ids ?? []), id] : value.figure_ids?.filter(page => page !== id) })}/>
            {doc.name} · page {index + 1}
          </label>))}
          {!documents.some(doc => doc.page_ids?.length) && <p className="hint">Ajoutez un sujet ou un corrigé contenant une image.</p>}
        </fieldset>
        <button type="button" className="small danger-text" onClick={() => {
          const remaining = { ...references };
          delete remaining[selected];
          onChange(remaining);
        }}>Retirer la référence de {selected}</button>
      </> : <button type="button" className="small" onClick={() => onChange({ ...references, [selected]: {
        exercise: exercise ?? '', statement: '', instructions: imported?.instructions?.join('\n'),
      } })}><Plus size={16}/> Structurer {selected}</button>)}
    </div>
  </details>;
}

type RubricImpact = { criteria: string[]; copies: { id: number; final_id?: number }[];
  coherence: ReferenceWarning[]; document_findings?: DocumentFinding[]; activation_token?: string; blocked_questions?: string[];
  changes?: { criterion_id: string; fields: { field: string; before: unknown; after: unknown }[] }[];
  copy_impacts?: { id: number; version: number; snapshot_id: number | null; proposals: string[];
    decisions: string[]; annotations: string[]; feedback: boolean }[];
  jobs?: { id: number; kind: string; state: string }[] };

const criterionFieldLabels: Record<string, string> = { question: 'Question', label: 'Intitulé', max: 'Maximum', step: 'Pas',
  values: 'Crédits autorisés', rules: 'Règle', dependencies: 'Dépendances', incompatible: 'Incompatibilités',
  skill: 'Compétence', bonus: 'Bonus', presence: 'Présence', pap_spelling: 'Mesure d’orthographe', evidence_mode: 'Preuve' };
function RubricChanges({ changes }: { changes: NonNullable<RubricImpact['changes']> }) {
  const value = (input: unknown) => input == null || input === '' ? '—' : typeof input === 'boolean' ? input ? 'Oui' : 'Non'
    : Array.isArray(input) ? input.join(' · ') || '—' : typeof input === 'object' ? JSON.stringify(input) : String(input);
  return <details open={changes.length < 5}><summary>Modifications du brouillon ({changes.length} critères)</summary>
    <div className="table-wrap"><table><thead><tr><th>Critère</th><th>Champ</th><th>Version enregistrée</th><th>Brouillon</th></tr></thead>
      <tbody>{changes.flatMap(change => change.fields.map(item => <tr key={`${change.criterion_id}-${item.field}`}>
        <th scope="row">{change.criterion_id}</th><td>{criterionFieldLabels[item.field] ?? item.field}</td>
        <td>{value(item.before)}</td><td>{value(item.after)}</td>
      </tr>))}</tbody></table></div>
  </details>;
}

const affectedJobKinds: Record<string, string> = { grade: 'Correction', verify: 'Seconde analyse', feedback: 'Brouillons pédagogiques',
  copy_pdf: 'PDF de copie', assessment_zip: 'ZIP d’évaluation' };
const affectedJobStates: Record<string, string> = { queued: 'En file', running: 'En cours', paused: 'En pause',
  pausing: 'Mise en pause', cancelling: 'Annulation', unknown: 'Issue inconnue' };
function RubricImpacts({ result }: { result: RubricImpact }) {
  return <>
    {!!result.copy_impacts?.length && <details><summary>Copies et instantanés concernés</summary>
      <div className="table-wrap"><table><thead><tr><th>Copie</th><th>Propositions</th><th>Décisions</th><th>Annotations</th>
        <th>Retours</th><th>Instantané et exports</th></tr></thead><tbody>{result.copy_impacts.map(copy => <tr key={copy.id}>
          <th scope="row">Copie locale {copy.id} · v{copy.version}</th><td>{copy.proposals.join(', ') || '—'}</td>
          <td>{copy.decisions.join(', ') || '—'}</td><td>{copy.annotations.join(', ') || '—'}</td>
          <td>{copy.feedback ? 'À revoir' : '—'}</td><td>{copy.snapshot_id ? `Instantané ${copy.snapshot_id} · historique` : '—'}</td>
        </tr>)}</tbody></table></div>
    </details>}
    {!!result.jobs?.length && <details><summary>Tâches à réexaminer</summary><ul className="plain-list">{result.jobs.map(job =>
      <li key={job.id}>{job.id} · {affectedJobKinds[job.kind] ?? job.kind} · {affectedJobStates[job.state] ?? job.state}</li>)}</ul>
    </details>}
  </>;
}

export function ReferenceReadiness({ status, assessmentId, link }: { status: ReferenceStatus; assessmentId: number; link?: boolean }) {
  const missing = status.questions.filter(item => item.missing.length);
  return <Section title="Références enregistrées" actions={link && <ButtonLink to={`/evaluations/${assessmentId}/documents`}>Ouvrir les documents</ButtonLink>}>
    <div className="form-stack tight">
      <p>Version {status.version} · Variante {status.variant} · {status.mode === 'questions' ? 'Références par question' : 'Références communes'}</p>
      {status.rubric ? <p>Barème de {formatPoints(status.maximum)} hors bonus
        {Number(status.bonus) > 0 && ` · bonus au plus ${formatPoints(status.bonus)}`}
        {' · '}arrondi sur 20 au pas de {formatScore(status.rounding)}</p> : <p>Ajoutez et enregistrez les critères du barème.</p>}
      {status.declared_maximum !== null && <p>Total annoncé contrôlé · {formatPoints(status.declared_maximum)} hors bonus</p>}
      {missing.length > 0 && <p>Références à compléter pour {missing.map(item => item.question).join(', ')}.
        Les questions indépendantes documentées peuvent être choisies séparément en correction.</p>}
      {status.questions.length > 0 && <div className="table-wrap"><table>
        <thead><tr><th>Question et critères</th><th>Barème</th><th>Références de correction</th></tr></thead>
        <tbody>{status.questions.map(item => <tr key={item.question}>
          <td>{item.question} · {item.criteria.join(', ')}</td>
          <td>{formatPoints(item.maximum)}{Number(item.bonus) > 0 && ` + ${formatScore(item.bonus)} bonus`}</td>
          <td>{item.missing.length ? item.missing.map(entry => `${entry.fields.join(' et ')} · ${entry.question}`).join(', ') : 'Sujet et corrigé renseignés'}
            {!!item.dependencies.length && <small>Prérequis · {item.dependencies.join(', ')}</small>}</td>
        </tr>)}</tbody>
      </table></div>}
      {status.warnings.length > 0 && <details className="details-block"><summary>{status.warnings.length} contrôle(s) de cohérence à relire</summary>
        <ul className="plain-list">{status.warnings.map((warning, index) => <li key={index}>
          {warning.question || 'Évaluation entière'} · {warning.source} · {warning.message}
        </li>)}</ul></details>}
    </div>
  </Section>;
}

export function Documents({ data, refresh }: { data: AssessmentData; refresh: () => void }) {
  useCibleReparation();
  const { assessment } = data;
  const curricula = useResource<Curriculum[]>('/curriculum');
  const curriculum = curricula.data?.find(item => item.id === assessment.curriculum?.id);
  const objectives = curriculum?.objectives ?? [];
  const action = useAction();
  const upload = useAction();
  const { setError: afficherErreurImport } = upload;
  const [documentJob, setDocumentJob] = useState<number | string>();
  const [documentAjoute, setDocumentAjoute] = useState(false);
  const importDocument = useResource<Job>(documentJob === undefined ? undefined : `/jobs/${documentJob}`, 900);
  const importEtat = importDocument.data?.id === documentJob ? importDocument.data?.state : undefined;
  const erreurImport = importDocument.error || importDocument.data?.error || '';
  useEffect(() => {
    if (documentJob === undefined || !importEtat) return;
    if (importEtat === 'succeeded') {
      setDocumentAjoute(true);
      setDocumentJob(undefined);
      refresh();
    } else if (['failed', 'cancelled', 'awaiting_review'].includes(importEtat)) {
      afficherErreurImport(erreurImport || 'Le fichier n’a pas été ajouté. Consultez la file des documents.');
      setDocumentJob(undefined);
    }
  }, [documentJob, erreurImport, importEtat, refresh, afficherErreurImport]);
  const [subject, setSubject] = useState(assessment.subject ?? '');
  const [reference, setReference] = useState(assessment.reference ?? '');
  const [questionReferences, setQuestionReferences] = useState(assessment.question_references ?? {});
  const [rubric, setRubric] = useState<Criterion[]>(assessment.rubric ?? []);
  const [kind, setKind] = useState('subject');
  const [review, setReview] = useState<{ stamp: string; result: RubricImpact }>();
  const [structuredDraft, setStructuredDraft] = useState<StructuredRubricDraft | undefined>(() => draftFromActive(assessment.structured_rubric));
  const [importedQuestions, setImportedQuestions] = useState<StructuredRubricPreview['questions']>();
  const [rounding, setRounding] = useState(assessment.rounding ?? '0.25');
  const [maximum, setMaximum] = useState(assessment.expected_maximum ?? '');
  const [baseVersion, setBaseVersion] = useState(assessment.version);
  const referenceDocuments = data.documents.filter(doc => doc.kind !== 'rubric_json');
  const structuredQuestions = importedQuestions?.map(question => question.id) ?? Object.keys(assessment.structured_rubric?.question_exercises ?? {});
  const draftStamp = JSON.stringify([subject, reference, questionReferences, rubric, rounding, maximum, structuredDraft]);
  const reviewStamp = JSON.stringify([baseVersion, draftStamp, referenceDocuments.map(doc => [doc.id, doc.digest])]);
  const latestStamp = useRef(reviewStamp);
  useEffect(() => { latestStamp.current = reviewStamp; }, [reviewStamp]);
  const impact = review?.stamp === reviewStamp ? review.result : undefined;
  const [savedStamp, setSavedStamp] = useState(draftStamp);
  function applySavedAssessment(updated: Assessment) {
    const savedSubject = updated.subject ?? '';
    const savedReference = updated.reference ?? '';
    const savedQuestionReferences = updated.question_references ?? {};
    const savedRounding = updated.rounding ?? '0.25';
    const savedMaximum = updated.expected_maximum ?? '';
    const savedStructured = draftFromActive(updated.structured_rubric);
    setSubject(savedSubject); setReference(savedReference); setQuestionReferences(savedQuestionReferences); setRubric(updated.rubric);
    setRounding(savedRounding); setMaximum(savedMaximum); setStructuredDraft(savedStructured);
    setSavedStamp(JSON.stringify([savedSubject, savedReference, savedQuestionReferences, updated.rubric, savedRounding, savedMaximum, savedStructured]));
    setBaseVersion(updated.version); setReview(undefined); refresh();
  }
  const requireStructuredReview = () => setStructuredDraft(draft => draft?.confirmed ? { ...draft, confirmed: false } : draft);
  const update = (index: number, fields: Partial<Criterion>) => {
    requireStructuredReview();
    setRubric(items => items.map((item, offset) => offset === index ? { ...item, ...fields } : item));
  };
  function prepareStructured(preview: StructuredRubricPreview) {
    setRubric(preview.criteria);
    setMaximum(preview.total_points);
    setImportedQuestions(preview.questions);
    setQuestionReferences(items => Object.fromEntries(Object.entries(items).filter(([id]) => preview.questions.some(question => question.id === id))));
    setStructuredDraft(previous => ({ source_id: preview.source_id, confirmed: false, document_roles: (previous?.document_roles ?? []).map(link =>
      ({ ...link, questions: link.questions?.filter(question => preview.questions.some(item => item.id === question)) || undefined })),
      arbitrations: {}, allow_cross_question_evidence: previous?.allow_cross_question_evidence ?? false }));
    setReview(undefined);
  }
  const payload = (activationToken?: string) => ({ version: baseVersion, subject, reference, rounding: rounding.replace(',', '.'), expected_maximum: maximum.replace(',', '.') || null,
    structured_rubric: structuredDraft ? { ...structuredDraft, ...(activationToken ? { activation_token: activationToken } : {}) } : undefined,
    question_references: Object.fromEntries(Object.entries(questionReferences).map(([key, item]) => [key, {
      ...item, dependencies: item.dependencies?.map(value => value.trim()).filter(Boolean),
    }])),
    rubric: rubric.map(c => ({ ...c, values: c.values?.map(v => v.trim().replace(',', '.')).filter(Boolean),
      dependencies: c.dependencies?.map(v => v.trim()).filter(Boolean), incompatible: c.incompatible?.map(v => v.trim()).filter(Boolean) })) });
  const save = (draft = payload()) => void action.run(async () => {
    const updated = await api<Assessment>(`/assessments/${assessment.id}/rubric`, 'PUT', draft);
    applySavedAssessment(updated);
  }, 'Références et barème enregistrés.');
  function checkImpact(saveWhenClear = false) {
    const draft = payload();
    const stamp = reviewStamp;
    let directSave = false;
    void action.run(async () => {
      const result = await api<RubricImpact>(`/assessments/${assessment.id}/rubric/impact`, 'POST', draft);
      directSave = saveWhenClear && !draft.structured_rubric && !data.copies.length && result.copies.length === 0 && result.coherence.length === 0;
      if (!directSave) setReview({ stamp, result });
    }).then(() => { if (directSave && latestStamp.current === stamp) save(draft); });
  }
  function etatTexte(kind: string, brouillon: string, enregistre: string) {
    if (!referenceDocuments.some(doc => doc.kind === kind)) return 'Pièce à déposer';
    if (!brouillon.trim() || brouillon !== enregistre) return 'Texte à relire et à enregistrer';
    return 'Texte relu et enregistré';
  }
  return <>
    <ReferenceReadiness status={data.reference_status} assessmentId={assessment.id}/>
    <Section title="Sujet, corrigé et pièces de référence">
      <div className="form-stack">
        {assessment.curriculum && <p className="hint">
          {[curriculum?.discipline, curriculum?.level, `Référentiel applicable depuis ${assessment.curriculum.effective_year}`].filter(Boolean).join(' · ')}
          {' · '}<a className="text-link" href={curriculum?.official_source ?? assessment.curriculum.official_source} target="_blank" rel="noreferrer">Source officielle ↗</a>
          {curriculum?.retrieved && ` · Consultée le ${textDate(curriculum.retrieved)}`}
        </p>}
        <div className="fields">
          <div><label>Sujet à utiliser en correction<textarea id="regler-sujet" aria-describedby="etat-texte-sujet" value={subject}
            onChange={e => { setSubject(e.target.value); requireStructuredReview(); }} rows={5} placeholder="Collez ou saisissez l’énoncé et les consignes."/></label>
            <p className="hint" id="etat-texte-sujet">{etatTexte('subject', subject, assessment.subject ?? '')}</p></div>
          <div><label>Corrigé de référence<textarea id="regler-corrige" aria-describedby="etat-texte-corrige" value={reference}
            onChange={e => { setReference(e.target.value); requireStructuredReview(); }} rows={5} placeholder="Collez ou saisissez le corrigé et ses variantes admises."/></label>
            <p className="hint" id="etat-texte-corrige">{etatTexte('reference', reference, assessment.reference ?? '')}</p></div>
        </div>
        <div className="row">
          <select id="regler-pieces" aria-label="Type de document" value={kind} onChange={e => setKind(e.target.value)}>{referenceRoles.map(role =>
            <option key={role.id} value={role.id}>{role.label}</option>)}</select>
          <label className="file-picker compact"><FileUp size={17}/> Ajouter un fichier<input type="file" aria-label="Fichier de référence" accept="application/pdf,image/png,image/jpeg,.txt" disabled={upload.loading || documentJob !== undefined} onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = '';
            if (file) void upload.run(async () => {
              setDocumentAjoute(false);
              const travail = await api<Job>(`/assessments/${assessment.id}/documents`, 'POST', fileForm(file, { kind }));
              setDocumentJob(travail.id);
            });
          }}/></label>
          <button type="button" disabled={action.loading || !rubric.length || assessment.version > baseVersion
              || !!(impact && structuredDraft && !structuredDraft.confirmed) || (!subject.trim() && !reference.trim())}
            onClick={() => (impact ? save(payload(impact.activation_token)) : checkImpact(true))}>Enregistrer les textes relus</button>
        </div>
        {documentJob !== undefined && <p className="hint" role="status">Préparation du document…</p>}
        <Feedback error={upload.error || (documentJob !== undefined ? importDocument.error : '')}
          message={documentAjoute ? 'Document ajouté.' : undefined}/>
      </div>
      {!!referenceDocuments.length && <ul className="attachment-list">
        {referenceDocuments.map(doc => <li key={doc.id}><FileText size={17}/><div>
          <a className="text-link" href={`${apiRoot}/documents/${doc.id}/original`} download>{doc.name ?? doc.filename}</a>
          {doc.text_draft && <details><summary>Brouillon de texte</summary><pre>{doc.text_draft}</pre>
            {doc.kind !== 'rubric' && <button type="button" className="small" onClick={() => {
              const previous = doc.kind === 'subject' ? subject : reference;
              if (previous.trim() && !window.confirm('Remplacer le texte de travail par le brouillon extrait ?')) return;
              if (doc.kind === 'subject') setSubject(doc.text_draft!); else setReference(doc.text_draft!);
              requireStructuredReview();
            }}>Copier le brouillon dans {doc.kind === 'subject' ? 'le sujet' : 'le corrigé'}</button>}
          </details>}
          {!!doc.page_ids?.length && <details><summary>{doc.page_ids.length} page(s) · Aperçus</summary>
            <div className="row"><>{doc.page_ids.map((pageId, index) => <a key={pageId} href={`${apiRoot}/pages/${pageId}/image`} target="_blank" rel="noreferrer" className="reference-thumb"><img src={`${apiRoot}/pages/${pageId}/image?thumbnail=true`} loading="lazy" alt={`Voir la page ${index + 1}`}/></a>)}</></div>
          </details>}
        </div><Tag>{referenceRoles.find(role => role.id === doc.kind)?.label ?? 'Document'}</Tag></li>)}
      </ul>}
    </Section>
    <StructuredRubric assessment={assessment} documents={data.documents} draft={structuredDraft} rubric={rubric}
      findings={review?.result.document_findings ?? (structuredDraft?.source_id === assessment.structured_rubric?.source_id
        ? assessment.structured_rubric?.document_findings : undefined) ?? []} findingsStale={!!review && !impact}
      onChange={setStructuredDraft} onPrepare={prepareStructured} refresh={refresh}/>
    <div id="regler-bareme" tabIndex={-1}><Section title="Barème" actions={<Tag>{rubric.length} critère{rubric.length !== 1 ? 's' : ''}</Tag>}>
      <form className="form-stack" onSubmit={event => {
        event.preventDefault();
        if (impact) save(payload(impact.activation_token));
        else checkImpact(true);
      }}>
        <div className="row">{!structuredDraft && <button type="button" onClick={() => setRubric(items => [...items, newCriterion(items)])}><Plus size={16}/> Ajouter un critère</button>}
          {!structuredDraft && <label className="file-picker compact"><FileUp size={17}/> Charger CSV ou une liste JSON de critères<input type="file" aria-label="Barème CSV ou JSON" accept=".json,.csv,.tsv" onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = '';
            if (file) void action.run(async () => {
              const text = await file.text();
              const parsed = file.name.toLowerCase().endsWith('.json') ? JSON.parse(text) : parseRubricCsv(text);
              const rows: unknown = Array.isArray(parsed) ? parsed : parsed.rubric;
              if (!Array.isArray(rows) || rows.some(row => !row || typeof row !== 'object' || !row.id || !row.label || !row.question || row.max === undefined)) {
                throw new Error('Chaque critère doit contenir id, question, label et max. Pour un format avec exercices et questions, utilisez « Déposer un barème JSON ».');
              }
              setRubric(rows.map(row => ({ ...row, max: String(row.max), ...(row.step === undefined ? {} : { step: String(row.step) }) })));
            }, 'Barème chargé dans l’éditeur. Enregistrez-le après vérification.');
          }}/></label>}
        </div>
        {!rubric.length && <Empty title="Aucun critère de notation" description="Ajoutez un critère ou chargez la grille de l’évaluation."/>}
        {rubric.map((criterion, index) => <fieldset className="criterion-edit" key={index}>
          <legend>Critère {index + 1}</legend>
          <div className="criterion-fields">
            <label>Identifiant<input readOnly={!!structuredDraft} required value={criterion.id} onChange={e => update(index, { id: e.target.value })}/></label>
            <label>Question{structuredDraft && structuredQuestions.length ? <select required value={criterion.question}
              onChange={e => update(index, { question: e.target.value })}>{structuredQuestions.map(question =>
                <option key={question}>{question}</option>)}</select> : <input required value={criterion.question} onChange={e => update(index, { question: e.target.value })}/>}</label>
            <label>Intitulé<input required value={criterion.label} onChange={e => update(index, { label: e.target.value })}/></label>
            <label>Maximum<input required inputMode="decimal" value={criterion.max} onChange={e => update(index, { max: e.target.value.replace(',', '.') })}/></label>
            {!structuredDraft && <button type="button" className="icon-button danger-text" aria-label={`Supprimer le critère ${criterion.id}`}
              onClick={() => setRubric(items => items.filter((_, offset) => offset !== index))}><Trash2 size={17}/></button>}
          </div>
          <details><summary>Règles pédagogiques et dépendances</summary><div className="fields">
            <label>Pas de points<input inputMode="decimal" value={criterion.step ?? ''} onChange={e => update(index, { step: e.target.value.replace(',', '.') || undefined })} placeholder="0,25"/></label>
            <label>Crédits autorisés (séparés par ;)<input value={criterion.values?.join(';') ?? ''} placeholder="0 ; 0,25 ; 0,75"
              required={!!structuredDraft} onChange={e => update(index, { values: e.target.value.split(';') })}/></label>
            {(objectives.length > 0 || criterion.objective_id) && <label>Compétence du référentiel<select value={criterion.objective_id ?? ''} onChange={event => {
              const selected = objectives.find(item => item.id === event.target.value);
              update(index, { objective_id: selected?.id, skill: selected?.label ?? '' });
            }}>
              <option value="">Objectif local ou aucun</option>
              {criterion.objective_id && !objectives.some(item => item.id === criterion.objective_id) &&
                <option value={criterion.objective_id}>{criterion.skill || criterion.objective_id}</option>}
              {objectives.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
            </select></label>}
            {!criterion.objective_id && <label>Objectif local<input value={criterion.skill ?? ''} maxLength={300}
              onChange={e => update(index, { skill: e.target.value || undefined })}/></label>}
            <label>Critères prérequis<input value={criterion.dependencies?.join(',') ?? ''} onChange={e => update(index, { dependencies: e.target.value.split(',') })} placeholder="C1,C2"/></label>
            <label>Critères incompatibles<input value={criterion.incompatible?.join(',') ?? ''} onChange={e => update(index, { incompatible: e.target.value.split(',') })} placeholder="C3"/></label>
            <label className="check wide"><input type="checkbox" checked={criterion.pap_spelling ?? false}
              onChange={event => update(index, { pap_spelling: event.target.checked })}/>
              Autoriser l’aménagement d’orthographe de la langue naturelle sur ce critère</label>
            <label className="check wide"><input type="checkbox" checked={criterion.evidence_mode === 'oral'}
              onChange={event => update(index, { evidence_mode: event.target.checked ? 'oral' : undefined })}/>
              Évaluer une réponse orale sur ce critère</label>
            <label className="wide">Crédit partiel, méthodes alternatives et propagation<textarea rows={3} value={criterion.rules ?? ''} onChange={e => update(index, { rules: e.target.value || undefined })}/></label>
          </div></details>
        </fieldset>)}
        <div id="regler-references-questions" tabIndex={-1}><QuestionReferencesEditor rubric={rubric} references={questionReferences} documents={referenceDocuments.filter(doc =>
          ['subject', 'reference'].includes(doc.kind) || structuredDraft?.document_roles.some(link => link.file_id === doc.id && link.role !== 'rubric'))}
          importedQuestions={importedQuestions} questionExercises={assessment.structured_rubric?.question_exercises}
          onChange={value => { requireStructuredReview(); setQuestionReferences(value); }}/></div>
        <div className="fields"><label>Arrondi de la note sur 20<input required inputMode="decimal" value={rounding} onChange={e => { setRounding(e.target.value); requireStructuredReview(); }}/></label>
          <label>Total annoncé (facultatif)<input inputMode="decimal" value={maximum} onChange={e => { setMaximum(e.target.value); requireStructuredReview(); }}/></label></div>
        {impact && <div className={'notice ' + (impact.coherence.length || impact.copies.length ? 'caution' : 'success')} role="status">
          <div className="form-stack tight">
            <span><strong>{impact.copies.length} copie(s) à réexaminer.</strong> Critères touchés · {impact.criteria.join(', ') || 'aucun'}. {impact.copies.filter(copy => copy.final_id).length} validation(s) passeront dans l’historique.</span>
            {!!impact.changes?.length && <RubricChanges changes={impact.changes}/>}
            <RubricImpacts result={impact}/>
            {impact.coherence.length ? <>
              <strong>Écarts de cohérence à relire</strong>
              <ul className="plain-list">{impact.coherence.map((item, index) => <li key={index}>
                <strong>{item.question || 'Évaluation entière'} · {item.source}</strong>
                <div>{item.message} {item.criteria.length > 0 && <small>Critères · {item.criteria.join(', ')}</small>}</div>
              </li>)}</ul>
            </> : <span>Aucun écart relevé dans les annonces de total des textes retenus, les références par question et les libellés.</span>}
            {!!impact.blocked_questions?.length && <span>Correction suspendue pour {impact.blocked_questions.join(', ')} en attendant leurs références ou arbitrages.</span>}
            {structuredDraft && !structuredDraft.confirmed && <span>Confirmez la revue du barème JSON et actualisez le contrôle avant l’activation.</span>}
          </div>
        </div>}
        {assessment.version > baseVersion && <div className="notice caution"><span><strong>Une version plus récente a été enregistrée.</strong> Votre brouillon est conservé. Consultez à nouveau les références avant de le réappliquer.</span>
          <button type="button" className="small" onClick={() => { setBaseVersion(assessment.version); setReview(undefined); }}>Réexaminer avec la version actuelle</button></div>}
        <div className="row"><button className="primary" disabled={action.loading || !rubric.length || assessment.version > baseVersion || !!(impact && structuredDraft && !structuredDraft.confirmed)}><Check size={17}/>{impact ? 'Confirmer la nouvelle version' : 'Enregistrer les références et le barème'}</button>
          <button type="button" disabled={action.loading || !rubric.length || assessment.version > baseVersion}
            onClick={() => checkImpact()}>Contrôler la cohérence</button>
          {impact && <button type="button" onClick={() => setReview(undefined)}>Annuler la confirmation</button>}</div>
        <Feedback {...action}/>
      </form>
    </Section></div>
    <RemediationBank assessment={assessment} refresh={refresh}/>
    <Calibration data={data} onSaved={applySavedAssessment} canApply={savedStamp === draftStamp && baseVersion === assessment.version}/>
  </>;
}

