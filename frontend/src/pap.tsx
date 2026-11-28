import { useEffect, useRef, useState, type PointerEvent } from 'react';
import { api, apiRoot, ApiError, goto } from './api.ts';
import { Empty, Feedback, Loading, Section, Tag, useAction, useResource } from './ui.tsx';
import type { Assessment, AssessmentData, Box, Student } from './types.ts';

const statuses: Record<string, string> = {
  document_not_provided: 'Document non fourni à l’Atelier',
  association_uncertain: 'Association incertaine',
  document_to_read: 'Document à lire',
  measure_to_confirm: 'Mesures de cette situation à vérifier',
  measure_confirmed: 'Mesures confirmées dans le dossier',
  no_applicable: 'Aucune mesure applicable à cette évaluation',
  confirmed: 'Mesures applicables confirmées',
  needs_reassessment: 'Conditions à réexaminer après dissociation',
};
const kinds = {
  pap: 'Plan d’accompagnement personnalisé', former_pap: 'Ancien plan',
  review_note: 'Bilan pédagogique', administrative: 'Pièce administrative', exam_decision: 'Notification d’aménagement d’examen',
};
const categories = {
  time_extension: 'Temps majoré', equipment: 'Matériel autorisé', support: 'Support adapté',
  spelling: 'Orthographe de la langue naturelle', withdrawn_question: 'Question retirée', oral: 'Modalité orale', other: 'Autre disposition',
};
const situations = { classroom: 'Évaluation en classe', official_exam: 'Examen officiel' };
const caseStatuses = { checked: 'Case cochée', unchecked: 'Case non cochée', crossed_out: 'Case ou mention rayée',
  ambiguous: 'Marquage ambigu', added: 'Mention ajoutée' };
const columns = { seconde: 'Seconde', premiere: 'Première', terminale: 'Terminale', outside_columns: 'Mention hors colonne' };
const disciplines = { all: 'Toutes les disciplines indiquées', mathematiques: 'Mathématiques', nsi: 'NSI', snt: 'SNT' };
const measureStates = { proposed: 'Proposée', confirmed: 'Confirmée', to_review: 'À revoir', replaced: 'Remplacée' };
const actuals = { applied: 'Réalisée', not_applied: 'Non réalisée', unknown: 'Réalisation inconnue' };

type Paper = { id: string; kind: keyof typeof kinds; name: string; provenance: string; student_id: number | null;
  candidate_id: number | null; reading_confirmed: boolean; version: number; document_date: string | null;
  review_date: string | null; previous_document?: string; author?: string; reviewed_at?: string; pages: { number: number }[] };
type Measure = { id: string; version: number; source?: string; state: keyof typeof measureStates; category: keyof typeof categories;
  wording: string; condition: string; page: number; box: Box; case: keyof typeof caseStatuses; column: keyof typeof columns;
  column_confirmed: boolean; discipline: keyof typeof disciplines; situation: keyof typeof situations; start_date: string | null;
  end_date: string | null; author: string; created_at: string };
type PaperDetails = { document: Paper; measures: Measure[]; text_draft: string; historical_uses: number };
type Item = { measure_id: string; measure_version: number; actual: keyof typeof actuals; criterion_id?: string | null;
  question?: string | null; arbitration?: string };
type Application = { version: number; status: 'confirmed' | 'no_applicable' | 'needs_reassessment'; reason: string; situation: keyof typeof situations;
  items: Item[]; variant: string; base?: { id: number; version: number; questions: string[] } | null; variant_review?: boolean };
type Conditions = { student_id: number; version: number; variant: string; status: string; measures: Measure[]; saved: Application | null;
  criteria: { id: string; label: string }[]; awaiting_actual: string[]; needs_review: string[] };
type Preview = { token: string; affected_criteria: string[]; copies: { id: number; decisions_to_review: string[];
  annotations_to_review: string[]; feedback_to_review: boolean; export_obsolete: boolean }[] };
type DissociationPreview = { token: string; historical_applications: number; measures_to_review: number; isolated_successors: number;
  applications: { assessment_id: number; application_version: number; affected_criteria: string[]; variant_review: boolean;
    copies: Array<{ id: number; snapshot_obsolete: boolean }> }[] };
type PapTask = { id: string; kind: 'pap_import' | 'pap_ocr'; state: string; updated_at: string; document_id?: string;
  regions?: { text: string }[] };
const taskLabels: Record<string, string> = { queued: 'En file', running: 'En cours', paused: 'En pause',
  pausing: 'Pause demandée', cancelling: 'Annulation demandée', cancelled: 'Annulé',
  failed: 'Échec de la préparation locale', succeeded: 'Terminé' };
const pending = new Set(['queued', 'running', 'pausing', 'paused', 'cancelling']);

function options(labels: Record<string, string>) {
  return Object.entries(labels).map(([id, label]) => <option key={id} value={id}>{label}</option>);
}

function PrivateTaskControls({ base, task, refresh }: { base: string; task: PapTask; refresh: () => void }) {
  const action = useAction();
  const commands: Record<string, [string, string][]> = {
    queued: [['pause', 'Mettre en pause'], ['cancel', 'Annuler']],
    running: [['pause', 'Mettre en pause'], ['cancel', 'Annuler']],
    paused: [['resume', 'Reprendre'], ['cancel', 'Annuler']],
    pausing: [['cancel', 'Annuler']],
  };
  return <>
    <div className="row"><Tag>{taskLabels[task.state] ?? task.state}</Tag>
      {commands[task.state]?.map(([id, label]) => <button type="button" key={id} className="small" disabled={action.loading}
        onClick={() => void action.run(async () => {
          await api(base + '/tasks/' + task.id + '/control', 'POST', { action: id }); refresh();
        })}>{label}</button>)}</div>
    <Feedback error={action.error}/>
  </>;
}

function PrivateOcr({ base, imageRoute, page, version }: { base: string; imageRoute: string; page: number; version: number }) {
  const path = imageRoute + '/ocr';
  const resource = useResource<{ page: number; version: number; task: PapTask | null }>(path + '/task', 1200);
  const action = useAction();
  const task = resource.data?.page === page && resource.data.version === version ? resource.data.task : null;
  const active = task && pending.has(task.state);
  return <div className="form-stack tight">
    <button type="button" disabled={action.loading || !!active} onClick={() => void action.run(async () => {
      await api(path + '/prepare', 'POST');
      resource.refresh();
    })}>Extraire le texte de cette page avec l’OCR local</button>
    {task && <PrivateTaskControls base={base} task={task} refresh={resource.refresh}/>}
    {task?.regions && <pre style={{ whiteSpace: 'pre-wrap' }}>
      {task.regions.map(region => region.text).join('\n') || 'Aucune ligne textuelle détectée.'}</pre>}
    <Feedback error={action.error || resource.error}/>
  </div>;
}

function PaperReview({ base, details, papers, students, refresh, transferred }: {
  base: string; details: PaperDetails; papers: Paper[]; students: Student[]; refresh: () => void;
  transferred: (student: number | null) => void;
}) {
  const source = details.document;
  const route = base + '/documents/' + source.id;
  const action = useAction();
  const [student, selectStudent] = useState(source.student_id ?? source.candidate_id ?? '');
  const [identity, setIdentity] = useState(source.student_id !== null);
  const [read, setRead] = useState(source.reading_confirmed);
  const [previous, setPrevious] = useState(source.previous_document ?? '');
  const [reason, setReason] = useState('');
  const [dissociation, setDissociation] = useState<{ basis: string; preview: DissociationPreview }>();
  const [page, setPage] = useState(1);
  const [selection, setSelection] = useState<Box>();
  const [editing, setEditing] = useState<Measure>();
  const pointer = useRef<[number, number]>(undefined);
  const revisions = details.measures.filter((item, index) => details.measures.findIndex(candidate => candidate.id === item.id) === index);
  const savedMeasure = revisions.find(item => item.id === editing?.id);
  const imageRoute = `${route}/pages/${page}`;
  const target = identity && student ? Number(student) : null;
  const historic = source.student_id !== null && target !== source.student_id && details.historical_uses > 0;
  const association = { version: source.version, target_student_id: target, identity_confirmed: target !== null, reason };
  const basis = JSON.stringify(association);
  const impact = dissociation?.basis === basis ? dissociation.preview : undefined;
  function point(event: PointerEvent<HTMLImageElement>): [number, number] {
    const bounds = event.currentTarget.getBoundingClientRect();
    return [Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width)),
            Math.max(0, Math.min(1, (event.clientY - bounds.top) / bounds.height))];
  }
  return <div className="form-stack">
    <div className="row"><strong>{source.name}</strong><Tag>{kinds[source.kind]}</Tag><span>Source v{source.version}</span>
      <a href={apiRoot + route + '/original'} className="text-link">Télécharger le PDF restreint</a></div>
    <small>{[source.provenance, source.document_date && `Date du document ${source.document_date}`,
      source.review_date && `Réexamen indiqué ${source.review_date}`, source.author && `Revue ${source.author}`].filter(Boolean).join(' · ')}</small>
    {source.review_date && source.review_date <= new Date().toISOString().slice(0, 10)
      && <p className="notice caution">Une révision était prévue. Vérifiez si un document plus récent est disponible.</p>}
    <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      void action.run(async () => {
        if (historic) {
          if (!impact) {
            const preview = await api<DissociationPreview>(route + '/reassignment/preview', 'POST', association);
            setDissociation({ basis, preview });
            return;
          }
          try {
            await api(route + '/reassignment/confirm', 'POST', { ...association, token: impact.token });
          } catch (error) {
            if (error instanceof ApiError && error.status === 409) { setDissociation(undefined); refresh(); }
            throw error;
          }
          transferred(target);
          return;
        }
        await api(route + '/review', 'PUT', { version: source.version, student_id: student || null,
          identity_confirmed: identity, reading_confirmed: read, previous_document: previous || null });
        refresh();
      }, historic ? '' : 'Revue de la source enregistrée.');
    }}>
      <div className="fields">
        <label>Élève proposé<select value={student} onChange={event => {
          selectStudent(Number(event.target.value) || ''); setIdentity(false); setRead(false); setPrevious('');
        }}><option value="">À identifier</option>{students.map(item =>
          <option key={item.id} value={item.id}>{item.prenom} {item.nom} · {item.student_id}</option>)}</select></label>
        <label>Source précédente établie<select value={previous} onChange={event => setPrevious(event.target.value)}>
          <option value="">Aucune version précédente confirmée</option>{papers.filter(item =>
            item.id !== source.id && item.kind === source.kind && item.student_id === student)
            .map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      </div>
      <label className="check"><input type="checkbox" checked={identity} disabled={!student} onChange={event => {
        setIdentity(event.target.checked); if (!event.target.checked) { setRead(false); setPrevious(''); }
      }}/> Identité contrôlée sur la pièce</label>
      <label className="check"><input type="checkbox" checked={read} disabled={!identity} onChange={event =>
        setRead(event.target.checked)}/> Lecture du document contrôlée</label>
      {historic && <>
        <label>Motif de la dissociation<textarea required maxLength={1000} value={reason} onChange={event => setReason(event.target.value)}/></label>
        {impact && <div className="notice caution"><div>
          <p>{impact.historical_applications} application(s) conservée(s) dans l’historique · {impact.measures_to_review} mesure(s) à revoir</p>
          {impact.applications.map(item => <p key={item.assessment_id}>Évaluation {item.assessment_id} · Version {item.application_version}
            {' · Critères à revoir '}{item.affected_criteria.join(', ') || 'aucun'}
            {item.variant_review && ' · Variante à arbitrer'}
            {item.copies.some(copy => copy.snapshot_obsolete) && ' · Export à actualiser'}</p>)}
          {impact.isolated_successors > 0 && <p>{impact.isolated_successors} lien(s) vers une version précédente à dissocier.</p>}
        </div></div>}
      </>}
      <button className="primary" disabled={action.loading || historic && !!student && !identity}>
        {historic ? impact ? 'Confirmer la dissociation historique' : 'Vérifier les effets de la dissociation' : 'Enregistrer la revue de la source'}
      </button>
    </form>
    <div className="two-columns start">
      <div className="form-stack">
        <label>Page source<select value={page} onChange={event => {
          setPage(Number(event.target.value)); setSelection(undefined);
        }}>{source.pages.map(item => <option key={item.number}>{item.number}</option>)}</select></label>
        <div style={{ position: 'relative', width: '100%', lineHeight: 0 }}>
          <img src={apiRoot + imageRoute} alt={`Page ${page} du document restreint`} draggable={false} style={{ width: '100%', touchAction: 'none' }}
            onPointerDown={event => {
              pointer.current = point(event); event.currentTarget.setPointerCapture(event.pointerId);
            }} onPointerUp={event => {
              const first = pointer.current;
              if (!first) return;
              pointer.current = undefined;
              const last = point(event);
              const box: Box = [Math.min(first[0], last[0]), Math.min(first[1], last[1]),
                Math.abs(first[0] - last[0]), Math.abs(first[1] - last[1])];
              if (box[2] > .001 && box[3] > .001) setSelection(box);
            }}/>
          {(selection || savedMeasure?.page === page && savedMeasure.box) && (() => {
            const box = selection ?? savedMeasure!.box;
            return <span aria-hidden="true" style={{ position: 'absolute', pointerEvents: 'none', border: '2px solid #b23729',
              left: box[0] * 100 + '%', top: box[1] * 100 + '%', width: box[2] * 100 + '%', height: box[3] * 100 + '%' }}/>;
          })()}
        </div>
        {details.text_draft && <details><summary>Brouillon de texte local</summary>
          <pre style={{ whiteSpace: 'pre-wrap', maxHeight: '18rem', overflow: 'auto' }}>{details.text_draft}</pre></details>}
        <PrivateOcr key={imageRoute} base={base} imageRoute={imageRoute} page={page} version={source.version}/>
      </div>
      <div className="form-stack">
        <h3>Mesures pédagogiques</h3>
        {revisions.map(item => <div className="proposal" key={item.id}>
          <div className="row"><strong>{categories[item.category]}</strong><Tag>{measureStates[item.state]}</Tag>
            <button type="button" className="small" onClick={() => { setEditing(item); setPage(item.page); setSelection(item.box); }}>Réviser</button></div>
          <p>{item.wording}</p><small>Page {item.page} · {columns[item.column]} · {caseStatuses[item.case]} · Version {item.version}</small>
          <details><summary>Versions et auteur</summary>{details.measures.filter(previous => previous.id === item.id).map(previous =>
            <p key={previous.version}>v{previous.version} · {measureStates[previous.state]} · {previous.author} · {previous.created_at.slice(0, 10)}</p>)}</details>
        </div>)}
        {source.student_id && source.reading_confirmed
          ? <MeasureEditor key={editing?.id + ':' + (savedMeasure?.version ?? 'new')} sourceVersion={source.version}
              route={route} page={page} editing={savedMeasure} selection={selection}
              finish={() => { setEditing(undefined); setSelection(undefined); refresh(); }}/>
          : <p className="hint">Confirmez l’identité et la lecture pour travailler sur les mesures.</p>}
      </div>
    </div>
    <Feedback {...action}/>
  </div>;
}

function MeasureEditor({ route, page, editing, selection, sourceVersion, finish }: {
  route: string; page: number; editing?: Measure; selection?: Box; sourceVersion: number; finish: () => void;
}) {
  const action = useAction();
  const axes = ['Gauche', 'Haut', 'Largeur', 'Hauteur'];
  return <form className="form-stack" onSubmit={event => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const data = Object.fromEntries(form);
    const box = axes.map(axis => Number(data[axis]));
    for (const axis of axes) delete data[axis];
    void action.run(async () => {
      await api(route + '/measures' + (editing ? '/' + editing.id : ''), editing ? 'PUT' : 'POST', {
        ...data, source_version: sourceVersion, page, box, column_confirmed: form.has('column_confirmed'),
        start_date: data.start_date || null, end_date: data.end_date || null,
        ...(editing ? { version: editing.version } : {}),
      });
      finish();
    });
  }}>
    <h4>{editing ? 'Réviser la mesure' : 'Saisir une mesure'}</h4>
    <div className="fields">
      <label>Disposition<select name="category" required defaultValue={editing?.category ?? ''}>
        <option value="">Choisir</option>{options(categories)}</select></label>
      <label>Case ou mention<select name="case" required defaultValue={editing?.case ?? ''}>
        <option value="">Choisir</option>{options(caseStatuses)}</select></label>
      <label>Colonne contrôlée<select name="column" required defaultValue={editing?.column ?? ''}>
        <option value="">Choisir</option>{options(columns)}</select></label>
      <label>Discipline<select name="discipline" required defaultValue={editing?.discipline ?? ''}>
        <option value="">Choisir</option>{options(disciplines)}</select></label>
      <label>Situation<select name="situation" defaultValue={editing?.situation}>{options(situations)}</select></label>
      <label>État de la mesure<select name="state" defaultValue={editing?.state ?? 'proposed'}>{options(measureStates)}</select></label>
    </div>
    <label className="check"><input type="checkbox" name="column_confirmed"
      defaultChecked={editing?.column_confirmed}/> Case ou mention et colonne relues sur la source</label>
    <label>Formulation utile fidèle à la source<textarea name="wording" required maxLength={1500} defaultValue={editing?.wording}/></label>
    <label>Condition de mise en œuvre<textarea name="condition" maxLength={1000} defaultValue={editing?.condition}/></label>
    <div className="fields">
      <label>Début mentionné<input type="date" name="start_date" defaultValue={editing?.start_date ?? ''}/></label>
      <label>Fin mentionnée<input type="date" name="end_date" defaultValue={editing?.end_date ?? ''}/></label>
    </div>
    <fieldset><legend>Repère sur la page {page}, en fractions de la page</legend><div className="fields" key={page + ':' + String(selection)}>
      {axes.map((axis, index) => <label key={axis}>{axis}<input required type="number" name={axis} min={0} max={1} step="any"
        defaultValue={selection?.[index] ?? (editing?.page === page ? editing.box[index] : undefined)}/></label>)}
    </div></fieldset>
    <button className="primary" disabled={action.loading}>Enregistrer la mesure</button>
    <Feedback {...action}/>
  </form>;
}

export function StudentAccommodations({ workspace, student, students }: { workspace: number; student: Student; students: Student[] }) {
  const base = '/pap/' + workspace;
  const resource = useResource<{ status: string; documents: Paper[] }>(base + '/students/' + student.id);
  const intake = useResource<Paper[]>(base + '/documents');
  const tasks = useResource<PapTask[]>(base + '/tasks?candidate=' + student.id, 1200);
  const [selected, select] = useState('');
  const [uploaded, setUploaded] = useState<string>();
  const detail = useResource<PaperDetails>(selected ? base + '/documents/' + selected : undefined);
  const action = useAction();
  const refresh = () => { resource.refresh(); intake.refresh(); detail.refresh(); };
  const activeUpload = tasks.data?.find(task => task.id === uploaded);
  useEffect(() => {
    if (activeUpload?.state === 'succeeded' && activeUpload.document_id) {
      select(activeUpload.document_id); setUploaded(undefined); resource.refresh(); intake.refresh();
    }
  // Allow a submitted piece to open when ready without reopening it on later changes.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeUpload?.state, activeUpload?.document_id]);
  if (!resource.data) return resource.error ? <Feedback error={resource.error}/> : <Loading/>;
  const papers = [...resource.data.documents, ...(intake.data ?? []).filter(paper => !resource.data!.documents.some(item => item.id === paper.id))];
  return <Section title="Aménagements">
    <div className="form-stack">
      <p><Tag>{resource.data.status === 'document_not_provided' && tasks.data?.some(task => pending.has(task.state))
        ? 'Document en préparation locale' : statuses[resource.data.status]}</Tag></p>
      <p className="hint">Recevez la seule pièce nécessaire au dossier pédagogique.</p>
      <form className="form-stack" onSubmit={event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        form.set('candidate', String(student.id));
        for (const field of ['document_date', 'review_date']) if (!form.get(field)) form.delete(field);
        void action.run(async () => {
          const received = await api<PapTask>(base + '/documents/prepare', 'POST', form);
          setUploaded(received.id); tasks.refresh();
        }, 'Pièce mise en file de préparation locale.');
      }}>
        <details><summary>Recevoir un document restreint</summary><div className="fields">
          <label>Document source PDF<input type="file" name="source" accept="application/pdf,.pdf" required/></label>
          <label>Type de pièce<select name="kind">{options(kinds)}</select></label>
          <label>Provenance privée<input name="provenance" required maxLength={240}/></label>
          <label>Date du document<input type="date" name="document_date"/></label>
          <label>Date de réexamen indiquée<input type="date" name="review_date"/></label>
        </div><button className="primary" disabled={action.loading}>Recevoir le PDF restreint</button></details>
      </form>
      {!!tasks.data?.length && <details open={!!uploaded}><summary>Préparations de pièces</summary><div className="form-stack">
        {tasks.data.map(task => <div className="row" key={task.id}>
          <time dateTime={task.updated_at}>{new Date(task.updated_at).toLocaleString('fr-FR')}</time>
          <PrivateTaskControls base={base} task={task} refresh={tasks.refresh}/>
          {task.document_id && <button type="button" className="small" onClick={() => { select(task.document_id!); refresh(); }}>
            Ouvrir la pièce préparée</button>}
        </div>)}
      </div></details>}
      <Feedback error={action.error || intake.error || detail.error || tasks.error} message={action.message}/>
      {!!papers.length && <label>Document à revoir<select value={selected} onChange={event => select(event.target.value)}>
        <option value="">Choisir un document</option>
        {papers.map(paper => <option key={paper.id} value={paper.id}>{paper.name}{paper.student_id ? '' : ' · À identifier'}</option>)}
      </select></label>}
      {detail.data?.document.id === selected && <PaperReview key={selected + ':' + detail.data.document.version} base={base}
        details={detail.data} papers={papers} students={students} refresh={refresh} transferred={target => {
          select(''); refresh(); if (target) goto(`/eleves/${target}?onglet=amenagements`);
        }}/>}
    </div>
  </Section>;
}

function IndividualApplication({ route, data, assessment, variants, refresh }: {
  route: string; data: Conditions; assessment: Assessment; variants: Assessment[]; refresh: () => void;
}) {
  const action = useAction();
  const [status, setStatus] = useState<'confirmed' | 'no_applicable'>(data.saved?.status === 'no_applicable' ? 'no_applicable' : 'confirmed');
  const [situation, setSituation] = useState<keyof typeof situations>(data.saved?.situation ?? 'classroom');
  const [reason, setReason] = useState(data.saved?.reason ?? '');
  const [items, setItems] = useState<Item[]>(data.saved?.items.map(({ measure_id, measure_version, actual,
    criterion_id, question, arbitration }) => ({ measure_id, measure_version, actual, criterion_id, question, arbitration })) ?? []);
  const [base, setBase] = useState(data.saved?.base?.id ?? 0);
  const reference = useResource<AssessmentData>(base ? '/assessments/' + base : undefined);
  const [preview, setPreview] = useState<{ basis: string; result: Preview }>();
  const measures = data.measures.filter(item => item.situation === situation);
  const selected = status === 'confirmed' ? items : [];
  const includesWithdrawal = selected.some(item => item.actual === 'applied' &&
    measures.find(measure => measure.id === item.measure_id)?.category === 'withdrawn_question');
  const payload = { version: data.version, status, variant: data.variant, situation, reason, items: selected,
    base_assessment_id: includesWithdrawal && base ? base : null };
  const basis = JSON.stringify(payload);
  const activePreview = preview?.basis === basis ? preview.result : undefined;
  function patch(id: string, fields: Partial<Item>) {
    setItems(previous => previous.map(item => item.measure_id === id ? { ...item, ...fields } : item));
  }
  return <div className="form-stack">
    <p><Tag>{statuses[data.status]}</Tag> · Variante {data.variant}{data.version > 0 && ` · Application v${data.version}`}</p>
    {!!data.awaiting_actual.length && <p className="notice caution">La réalisation de certaines mesures reste à vérifier.</p>}
    {!!data.needs_review.length && <p className="notice caution">Une mesure a changé depuis l’application enregistrée.
      Vérifiez la nouvelle version avant de modifier cette évaluation.</p>}
    {data.saved?.variant_review && <p className="notice caution">Confirmez les conditions de la variante avant de valider la copie.</p>}
    <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      void action.run(async () => {
        if (!activePreview) { setPreview({ basis, result: await api(route + '/preview', 'POST', payload) }); return; }
        try {
          await api(route + '/confirm', 'POST', { ...payload, token: activePreview.token });
        } catch (error) {
          if (error instanceof ApiError && error.status === 409) { setPreview(undefined); refresh(); }
          throw error;
        }
        setPreview(undefined); refresh();
      }, activePreview ? 'Conditions confirmées.' : '');
    }}>
      <div className="fields">
        <label>Situation d’évaluation<select value={situation} onChange={event => {
          setSituation(event.target.value as keyof typeof situations); setItems([]);
        }}>{options(situations)}</select></label>
        <label>État de l’application<select value={status} onChange={event => setStatus(event.target.value as typeof status)}>
          <option value="confirmed">Choisir les mesures prévues</option><option value="no_applicable">Confirmer qu’aucune mesure ne s’applique</option>
        </select></label>
      </div>
      {status === 'confirmed' && !measures.length && <p className="hint">Aucune mesure confirmée pour ce niveau, cette discipline et cette situation.</p>}
      {status === 'confirmed' && measures.map(measure => {
        const item = items.find(item => item.measure_id === measure.id);
        return <fieldset key={measure.id}><legend>{categories[measure.category]}</legend>
          <label className="check"><input type="checkbox" checked={!!item} onChange={event => {
            setItems(previous => event.target.checked ? [...previous, {
              measure_id: measure.id, measure_version: measure.version, actual: 'unknown',
            }] : previous.filter(value => value.measure_id !== measure.id));
          }}/> Prévue · v{measure.version} · {measure.wording}</label>
          {item && <>
            {item.measure_version !== measure.version &&
              <button type="button" onClick={() => patch(measure.id, { measure_version: measure.version })}>Examiner cette version de la mesure</button>}
            <label>Disposition effectivement appliquée<select value={item.actual} onChange={event =>
              patch(measure.id, { actual: event.target.value as Item['actual'] })}>{options(actuals)}</select></label>
            {item.actual === 'applied' && measure.category === 'spelling' && <label>Critère concerné<select required value={item.criterion_id ?? ''}
              onChange={event => patch(measure.id, { criterion_id: event.target.value || null })}><option value="">Choisir</option>
              {data.criteria.map(criterion => <option key={criterion.id} value={criterion.id}>{criterion.label}</option>)}</select></label>}
            {measure.category === 'withdrawn_question' && item.actual === 'applied' && <>
              <label>Évaluation de référence<select required value={base || ''} onChange={event => {
                setBase(Number(event.target.value)); patch(measure.id, { question: null });
              }}><option value="">Choisir le barème de référence</option>{variants.map(variant => <option key={variant.id} value={variant.id}>
                {variant.title} · Variante {variant.variant}</option>)}</select></label>
              <label>Question non demandée dans la version adaptée<select required value={item.question ?? ''}
                onChange={event => patch(measure.id, { question: event.target.value || null })}>
                <option value="">Choisir la question retirée</option>{[...new Set(reference.data?.assessment.id === base
                  ? reference.data.assessment.rubric.map(criterion => criterion.question)
                    .filter(question => !assessment.rubric.some(criterion => criterion.question === question)) : [])]
                  .map(question => <option key={question}>{question}</option>)}</select></label>
            </>}
            {item.actual === 'not_applied' && <label>Décision pédagogique si non réalisée<textarea required maxLength={1000}
              value={item.arbitration ?? ''} onChange={event => patch(measure.id, { arbitration: event.target.value })}/></label>}
          </>}
        </fieldset>;
      })}
      {status === 'confirmed' && items.filter(item => !measures.some(measure => measure.id === item.measure_id)).map(item =>
        <p className="notice caution" key={item.measure_id}>Une mesure enregistrée est désormais hors périmètre.
          <button type="button" onClick={() => setItems(previous => previous.filter(value => value.measure_id !== item.measure_id))}>Retirer de ce brouillon</button></p>)}
      <label>Motif ou arbitrage<textarea required={status === 'no_applicable'} maxLength={1000} value={reason}
        onChange={event => setReason(event.target.value)}/></label>
      {activePreview && <div className="notice caution">
        <div><strong>Critères à réexaminer · {activePreview.affected_criteria.join(', ') || 'aucun'}</strong>
          {activePreview.copies.map(copy => <p key={copy.id}>Copie {copy.id} · {copy.decisions_to_review.length} décision(s)
            · {copy.annotations_to_review.length} annotation(s)
            {copy.feedback_to_review && ' · Appréciation à revoir'}
            {copy.export_obsolete && ' · Bilan et export à actualiser'}</p>)}
        </div>
      </div>}
      <button className="primary" disabled={action.loading || status === 'confirmed' && selected.length === 0}>
        {activePreview ? 'Confirmer les conditions' : 'Vérifier les conséquences'}</button>
      <Feedback {...action}/>
    </form>
    {data.version > 0 && <ApplicationHistory route={route}/>}
  </div>;
}

function ApplicationHistory({ route }: { route: string }) {
  const [open, setOpen] = useState(false);
  const history = useResource<{ applications: { version: number; application: Application; author: string; created_at: string }[];
    dissociations: { previous_document: string; version: number; reason: string; author: string; created_at: string }[] }>(
    open ? route + '/history' : undefined);
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Historique des conditions et justificatifs</summary>
    <Feedback error={history.error}/>
    {history.data?.applications.map(record => <p key={record.version}>v{record.version} · {statuses[record.application.status]}
      {' · '}{record.author} · {record.created_at.slice(0, 10)}</p>)}
    {history.data?.dissociations.map(receipt => <p key={receipt.previous_document}>
      Dissociation d’une source v{receipt.version} · {receipt.author} · {receipt.created_at.slice(0, 10)}<br/>{receipt.reason}</p>)}
  </details>;
}

export function AssessmentAccommodations({ workspace, data, assessments, studentId }: {
  workspace: number; data: AssessmentData; assessments: Assessment[]; studentId?: number;
}) {
  const [student, select] = useState(data.roster.some(item => item.id === studentId) ? studentId! : 0);
  const origin = `/pap/${workspace}/assessments/${data.assessment.id}/students/`;
  const route = origin + student;
  const conditions = useResource<Conditions>(student ? route : undefined);
  const action = useAction();
  const oralOnly = data.assessment.rubric.length > 0 && data.assessment.rubric.every(item => item.evidence_mode === 'oral');
  const oralCopy = data.copies.find(copy => copy.student_id === student);
  const variants = assessments.filter(item => item.group_id === data.assessment.group_id && item.profile === data.assessment.profile
    && item.variant !== data.assessment.variant);
  return <Section title="Conditions et aménagements">
    {data.roster.length ? <div className="form-stack">
      <label>Élève de cette évaluation<select value={student || ''} onChange={event => select(Number(event.target.value))}>
        <option value="">Choisir un élève</option>{data.roster.map(item => <option key={item.id} value={item.id}>{item.prenom} {item.nom} · {item.student_id}</option>)}
      </select></label>
      {student !== 0 && <a className="text-link" href={`#/eleves/${student}?onglet=amenagements`}>Consulter le dossier restreint de l’élève</a>}
      {student !== 0 && oralOnly && (oralCopy ? <a className="text-link" href={`#/copies/${oralCopy.id}/correction`}>Ouvrir la production orale</a>
        : <button type="button" disabled={action.loading} onClick={() => void action.run(async () => {
          const created = await api<{ id: number }>(`/assessments/${data.assessment.id}/copies`, 'POST', {
            student_id: student, page_ids: [], complete: true,
          });
          goto(`/copies/${created.id}/correction`);
        })}>Créer une production orale sans scan</button>)}
      <Feedback {...action}/>
      <Feedback error={conditions.error}/>
      {conditions.data?.student_id === student && <IndividualApplication key={route + ':' + conditions.data.version} route={route}
        data={conditions.data} assessment={data.assessment} variants={variants} refresh={conditions.refresh}/>}
      <PracticalGroup route={`/pap/${workspace}/assessments/${data.assessment.id}/practical-group`}
        roster={data.roster} individualVersion={conditions.data?.version} refresh={conditions.refresh}/>
    </div> : <Empty title="Aucun élève inscrit à cette évaluation"/>}
  </Section>;
}

type GroupEntry = { student_id: number; version: number };
type GroupOptions = { situations: (GroupEntry & { eligible: boolean; reason: string })[] };

function PracticalGroup({ route, roster, individualVersion, refresh }: {
  route: string; roster: Student[]; individualVersion?: number; refresh: () => void;
}) {
  const resource = useResource<GroupOptions>(route + '?revision=' + (individualVersion ?? 0));
  const action = useAction();
  const [selected, select] = useState<number[]>([]);
  const [verified, verify] = useState(false);
  const [preview, setPreview] = useState<{ basis: string; token: string }>();
  const entries = resource.data?.situations.filter(item => item.eligible && selected.includes(item.student_id))
    .map(({ student_id, version }) => ({ student_id, version })) ?? [];
  const basis = JSON.stringify(entries);
  const token = preview?.basis === basis ? preview.token : undefined;
  const students = new Map(roster.map(item => [item.id, `${item.prenom} ${item.nom} · ${item.student_id}`]));
  return <details>
    <summary>Validation groupée des dispositions pratiques</summary>
    <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      void action.run(async () => {
        if (!token) { const next = await api<{ token: string }>(route + '/preview', 'POST', { entries });
          setPreview({ basis, token: next.token }); return; }
        try {
          await api(route + '/confirm', 'POST', { entries, token, verified_realization: verified });
        } catch (error) {
          if (error instanceof ApiError && error.status === 409) { setPreview(undefined); verify(false); resource.refresh(); }
          throw error;
        }
        setPreview(undefined); verify(false); select([]); resource.refresh(); refresh();
      }, token ? 'Situations pratiques confirmées.' : '');
    }}>
      <p className="hint">Choisissez les élèves dont les conditions pratiques prévues ont été réalisées.
        Les adaptations de barème et les exceptions se traitent individuellement.</p>
      {resource.data?.situations.map(item => item.eligible
        ? <label key={item.student_id} className="check"><input type="checkbox" checked={selected.includes(item.student_id)}
            onChange={event => {
              verify(false); select(previous => event.target.checked ? [...previous, item.student_id]
                : previous.filter(id => id !== item.student_id));
            }}/>{students.get(item.student_id)} · v{item.version}</label>
        : <small key={item.student_id}>{students.get(item.student_id)} · {item.reason}</small>)}
      {token && <label className="check"><input type="checkbox" checked={verified} onChange={event => verify(event.target.checked)}/>
        Réalisation vérifiée pour les {entries.length} situation(s) sélectionnée(s)</label>}
      <button className="primary" disabled={action.loading || !entries.length || !!token && !verified}>
        {token ? 'Confirmer les situations sélectionnées' : 'Préparer la confirmation groupée'}</button>
      <Feedback error={resource.error || action.error} message={action.message}/>
    </form>
  </details>;
}
