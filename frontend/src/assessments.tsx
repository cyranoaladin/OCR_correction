import { ArrowLeft, ArrowRight, BookOpen, ClipboardCheck, FileStack, FileText, ListChecks, Plus, Search, ShieldCheck } from 'lucide-react';
import { useState } from 'react';
import { api, goto } from './api.ts';
import { BatchAssist, BatchValidate } from './batches.tsx';
import { PosteEnseignant } from './circuit.tsx';
import { profiles, textDate } from './logic.ts';
import { AssessmentAccommodations } from './pap.tsx';
import type { WorkspaceProps } from './students.tsx';
import type { Assessment, AssessmentData } from './types.ts';
import { ButtonLink, Empty, Feedback, Heading, ListLink, Loading, Section, useAction, useResource } from './ui.tsx';

import { Copies, CopyList, PresenceRoster } from './assessment-copies.tsx';
import { Documents, ReferenceReadiness } from './assessment-documents.tsx';
import { Exports } from './assessment-exports.tsx';

const steps = [
  { id: 'documents', label: 'Documents', icon: FileText },
  { id: 'conditions', label: 'Conditions', icon: ShieldCheck },
  { id: 'copies', label: 'Copies', icon: FileStack },
  { id: 'circuit', label: 'Poste enseignant', icon: ClipboardCheck },
  { id: 'lecture', label: 'Lecture', icon: BookOpen },
  { id: 'correction', label: 'Correction', icon: ListChecks },
  { id: 'validation', label: 'Validation', icon: ShieldCheck },
  { id: 'exports', label: 'Exports', icon: ClipboardCheck },
];
const historique = new Set(['lecture', 'correction', 'validation', 'exports']);

export function AssessmentLink({ assessment, group }: { assessment: Assessment; group?: string }) {
  return <ListLink to={`/evaluations/${assessment.id}`} details={<>{group && <span>{group}</span>}<span>{textDate(assessment.date)}</span></>}>
    <span className="list-title">{assessment.title}</span>
    <span className="list-subtitle">{[assessment.profile, assessment.variant && 'Variante ' + assessment.variant, assessment.session === 'rattrapage' && 'Rattrapage'].filter(Boolean).join(' · ')}</span>
  </ListLink>;
}

export function Assessments({ state, refresh, creating }: WorkspaceProps & { creating: boolean }) {
  const action = useAction();
  const [filter, setFilter] = useState('');
  const [groupId, setGroupId] = useState<number>();
  const assessments = state.assessments.filter(item => (!groupId || item.group_id === groupId) && `${item.title} ${item.profile}`.toLocaleLowerCase('fr').includes(filter.toLocaleLowerCase('fr')));
  return <>
    <Heading title={creating ? 'Nouvelle évaluation' : 'Évaluations'}
      subtitle={creating ? 'Choisissez le groupe, le profil enseigné et la date.' : 'Ouvrez une évaluation pour préparer, lire et corriger ses copies.'}
      eyebrow={creating && <a href="#/evaluations"><ArrowLeft size={14}/> Évaluations</a>}
      actions={!creating && <ButtonLink to="/evaluations/nouvelle" primary><Plus size={17}/> Nouvelle évaluation</ButtonLink>}/>
    {creating ? <Section title="Informations de l’évaluation" className="medium">
      {state.groups.length ? <form className="form-stack" onSubmit={event => {
        event.preventDefault();
        const values = new FormData(event.currentTarget);
        void action.run(async () => {
          const item = await api<Assessment>('/assessments', 'POST', { title: values.get('title'), group_id: Number(values.get('group')), profile: values.get('profile'), date: values.get('date'),
            variant: String(values.get('variant') ?? '').trim() || 'A', session: values.get('session') });
          refresh(); goto(`/evaluations/${item.id}/documents`);
        });
      }}>
        <label>Titre<input autoFocus name="title" required placeholder="Contrôle · Suites numériques"/></label>
        <label>Classe ou groupe<select name="group" required>{state.groups.map(group => <option key={group.id} value={group.id}>{group.name} · {group.year}</option>)}</select></label>
        <div className="fields"><label>Profil<select name="profile" required>{profiles.map(profile => <option key={profile}>{profile}</option>)}</select></label>
          <label>Date<input type="date" name="date" required defaultValue={new Date().toLocaleDateString('sv-SE')}/></label>
          <label>Variante du sujet<input name="variant" maxLength={30} defaultValue="A"/></label>
          <label>Session<select name="session"><option value="initiale">Initiale</option><option value="rattrapage">Rattrapage</option></select></label></div>
        <button className="primary" disabled={action.loading}><Plus size={17}/> Créer l’évaluation</button><Feedback {...action}/>
      </form> : <Empty title="Créez d’abord une classe ou un groupe"><ButtonLink to="/classes" primary>Ouvrir les classes</ButtonLink></Empty>}
    </Section> : <Section title="Liste des évaluations" actions={<div className="row">
      <label className="search"><Search size={17}/><input value={filter} onChange={e => setFilter(e.target.value)} placeholder="Rechercher" aria-label="Rechercher une évaluation"/></label>
      <select aria-label="Filtrer les évaluations par groupe" value={groupId ?? ''} onChange={e => setGroupId(Number(e.target.value) || undefined)}><option value="">Tous les groupes</option>{state.groups.map(g => <option value={g.id} key={g.id}>{g.name}</option>)}</select>
    </div>}>
      {assessments.length ? assessments.map(assessment => <AssessmentLink key={assessment.id} assessment={assessment} group={state.groups.find(g => g.id === assessment.group_id)?.name}/>)
        : <Empty title={state.assessments.length ? 'Aucun résultat pour ce filtre' : 'Aucune évaluation enregistrée'}/>}
    </Section>}
  </>;
}

export function AssessmentScreen({ id, state, step, workspace, circuitCopy, circuitVerification, circuitFile }: WorkspaceProps & {
  id: number; step?: string; circuitCopy?: string; circuitVerification?: string; circuitFile?: string;
}) {
  const travaux = state.jobs.some(job => job.state === 'queued' || job.state === 'running');
  const resource = useResource<AssessmentData>(`/assessments/${id}`, travaux ? 2400 : undefined, true);
  const data = resource.data;
  if (!data) return resource.error ? <Feedback error={resource.error}/> : <Loading/>;
  const current = steps.find(item => item.id === step)?.id ?? (data.circuit_active ? 'circuit' : 'documents');
  const etapesVisibles = data.circuit_active ? steps.filter(item => !historique.has(item.id)) : steps;
  const ancienneEtape = data.circuit_active && historique.has(current);
  const { assessment, copies } = data;
  const group = data.group ?? state.groups.find(item => item.id === assessment.group_id);
  const counts: Record<string, number> = {
    copies: data.pages.length,
    lecture: copies.filter(c => !c.regions?.length || c.regions.some(r => !r.validated)).length,
    correction: copies.filter(c => !c.finalized && c.regions?.length).length,
    validation: copies.filter(c => !c.finalized).length,
    exports: copies.filter(c => c.finalized).length,
  };
  const base = `/evaluations/${id}`;
  return <>
    <Heading title={assessment.title} subtitle={[assessment.profile, group?.name ?? `Groupe local ${assessment.group_id}`, group?.year, textDate(assessment.date),
      assessment.variant && 'Variante ' + assessment.variant, assessment.session === 'rattrapage' && 'Rattrapage'].filter(Boolean).join(' · ')}
      eyebrow={<a href="#/evaluations"><ArrowLeft size={14}/> Évaluations</a>}/>
    <nav className="steps" aria-label="Étapes de l’évaluation">
      {etapesVisibles.map(({ id: mode, label, icon: Icon }) => <a key={mode} href={'#' + base + '/' + mode} aria-current={current === mode ? 'step' : undefined}><Icon size={18}/><span>{label}</span>{counts[mode] !== undefined && <b>{counts[mode]}</b>}</a>)}
    </nav>
    <Feedback error={resource.error}/>
    {ancienneEtape && <Section title="Poste enseignant" actions={<a className="button primary" href={`/circuit/${id}/`}>Ouvrir le poste enseignant</a>}>
      <p>Les notes de cette évaluation sont dans le poste enseignant.</p>
    </Section>}
    {current === 'documents' && <><Documents data={data} refresh={resource.refresh}/><div className="row"><ButtonLink to={base + '/copies'} primary>Passer aux copies <ArrowRight size={16}/></ButtonLink></div></>}
    {current === 'conditions' && <AssessmentAccommodations workspace={workspace} data={data} assessments={state.assessments}
      studentId={Number(new URLSearchParams(location.hash.split('?')[1]).get('eleve')) || undefined}/>}
    {current === 'copies' && <><Copies data={data} refresh={resource.refresh}/><PresenceRoster data={data} refresh={resource.refresh}/></>}
    {current === 'circuit' && <PosteEnseignant key={`${id}:${circuitCopy ?? ''}:${circuitVerification ?? ''}`}
      assessmentId={id} copie={circuitCopy} verification={circuitVerification} file={circuitFile}/>}
    {!data.circuit_active && <>
      {current === 'correction' && (!data.reference_status.rubric || data.reference_status.warnings.length > 0
        || data.reference_status.questions.some(item => item.missing.length > 0)) &&
        <ReferenceReadiness status={data.reference_status} assessmentId={assessment.id} link/>}
      {['lecture', 'correction', 'validation'].includes(current) && <CopyList key={current} data={data} mode={current}/>}
      {current === 'validation' && <BatchValidate data={data} refresh={resource.refresh}/>}
      {(current === 'lecture' || current === 'correction') && <BatchAssist key={current} data={data} mode={current}/>}
      {current === 'exports' && <Exports key={assessment.id} data={data} assessments={state.assessments}/>}
    </>}
  </>;
}
