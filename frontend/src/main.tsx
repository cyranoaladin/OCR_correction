import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ArrowRight, BookOpen, CircleHelp, ClipboardList, LayoutGrid, Menu, PanelLeftClose, PenLine, Plus, Settings2, Users, UserRound, FlaskConical, HardDrive, FileUp } from 'lucide-react';
import { api, goto, ouvrirExemplePoste } from './api.ts';
import { ButtonLink, Empty, Feedback, Heading, Loading, Section, Tag, useAction, useResource } from './ui.tsx';
import { Classes, Students } from './students.tsx';
import { AssessmentLink, AssessmentScreen, Assessments } from './assessments.tsx';
import { CopyStudio } from './studio.tsx';
import { Reception, type Overview } from './reception.tsx';
import { Settings } from './settings.tsx';
import { CorrectionGuide } from './guide.tsx';
import type { AppState } from './types.ts';
import 'katex/dist/katex.min.css';
import './style.css';

const nav = [
  { path: '/', label: 'Tableau de bord', icon: LayoutGrid },
  { path: '/imports', label: 'Réception', icon: FileUp },
  { path: '/classes', label: 'Classes', icon: Users },
  { path: '/evaluations', label: 'Évaluations', icon: ClipboardList },
  { path: '/eleves', label: 'Élèves', icon: UserRound },
  { path: '/guide', label: 'Guide de correction', icon: CircleHelp },
  { path: '/parametres', label: 'Paramètres', icon: Settings2 },
];

type WorkStage = 'assignment_pending' | 'conditions_pending' | 'assembly_pending' | 'reading_pending' |
  'correction_pending' | 'return_pending' | 'exports_ready' | 'outside_correction' | 'circuit_copies' | 'circuit_to_prepare';
type Workflow = { workspace: number; assessments: ({ id: number; copies: number; references_missing: boolean;
  missing_references: number; reference_warnings: number } & Record<WorkStage, number>)[] };

function DashboardWork({ state, workspace }: { state: AppState; workspace: number }) {
  const workflow = useResource<Workflow>(`/workspaces/${workspace}/workflow`);
  const receipt = useResource<Overview>(`/imports/reception?workspace=${workspace}`);
  const readiness = receipt.data?.summary;
  const stages: [WorkStage, string, string][] = [
    ['assignment_pending', 'à attribuer', 'copies'], ['assembly_pending', 'assemblages à revoir', 'copies'],
    ['conditions_pending', 'conditions à revoir', 'conditions'], ['reading_pending', 'lectures à préparer ou à revoir', 'lecture'],
    ['correction_pending', 'corrections à terminer', 'correction'], ['return_pending', 'retours ou validations à terminer', 'validation'],
    ['exports_ready', 'copies validées à exporter', 'exports'], ['outside_correction', 'copies hors correction', 'copies'],
    ['circuit_copies', 'dans le poste enseignant', 'circuit'], ['circuit_to_prepare', 'à préparer pour le poste enseignant', 'circuit'],
  ];
  return <Section title="Travail à suivre" actions={<button type="button" onClick={() => { workflow.refresh(); receipt.refresh(); }}>Actualiser les étapes</button>}>
    <div className="form-stack">
      <div className="row"><ButtonLink to="/imports">Ouvrir la réception</ButtonLink>
        {receipt.data?.configured && readiness && <span>{readiness.copies} copies proposées · {readiness.awaiting_import} affectations à importer
          · {readiness.processing} imports en cours · {readiness.exceptions} exceptions</span>}</div>
      {receipt.error && <p className="hint">{receipt.error}</p>}
      <Feedback error={workflow.error}/>
      {workflow.data?.workspace === workspace && workflow.data.assessments.length > 0 && <div className="table-wrap"><table>
        <thead><tr><th>Évaluation</th><th>Références</th><th>Copies et étapes</th></tr></thead>
        <tbody>{workflow.data.assessments.map(item => {
          const assessment = state.assessments.find(entry => entry.id === item.id);
          if (!assessment) return null;
          const base = `#/evaluations/${item.id}/`;
          return <tr key={item.id}><td><a className="text-link" href={base + 'documents'}>{assessment.title}</a></td>
            <td>{item.references_missing ? <a href={base + 'documents'}>Barème à enregistrer</a> :
              item.missing_references ? <a href={base + 'documents'}>{item.missing_references} question(s) à documenter</a> :
              item.reference_warnings ? <a href={base + 'documents'}>Cohérence à relire</a> : 'Références renseignées'}</td>
            <td>{item.copies ? <ul className="plain-list">{stages.filter(([key]) => item[key] > 0).map(([key, label, path]) =>
              <li key={key}><a href={base + path}>{item[key]} {label}</a></li>)}</ul> : <a href={base + 'copies'}>Aucune copie assemblée</a>}</td></tr>;
        })}</tbody>
      </table></div>}
    </div>
  </Section>;
}

function Dashboard({ state, refresh, workspace, selectWorkspace }: { state: AppState; refresh: () => void; workspace: number; selectWorkspace: (id: number) => void }) {
  const action = useAction();
  const ongoing = (state.jobs ?? []).filter(job => ['queued', 'running', 'paused', 'awaiting_review', 'outcome_unknown'].includes(job.state));
  return <>
    <Heading title="Tableau de bord" subtitle="Classes, copies en cours et résultats validés." actions={
      <ButtonLink to="/evaluations/nouvelle" primary><Plus size={18}/> Nouvelle évaluation</ButtonLink>
    }/>
    <p className="dashboard-motto">
      L’IA éclaire la correction.<br/>
      À l’enseignant, la décision.<br/>
      À l’élève, des retours pour sa progression.
    </p>
    {(state.assessments ?? []).length === 0 && <div className="welcome">
      <div className="welcome-main">
        <div className="welcome-icon"><PenLine size={23}/></div>
        <h2>Préparer votre première correction</h2>
        <p>Importez les élèves de votre classe, ajoutez une évaluation puis assemblez ses copies scannées.</p>
        <div className="row"><ButtonLink to="/classes" primary>Gérer les classes <ArrowRight size={16}/></ButtonLink>
          <button className="button demo-button" type="button" disabled={action.loading}
            onClick={() => void action.run(() => ouvrirExemplePoste(selectWorkspace))}>
            <FlaskConical size={17}/> Essayer le poste sur une évaluation fictive</button>
          <button className="button demo-button" type="button" disabled={action.loading} onClick={() => void action.run(async () => {
            const demo = await api<{ workspace_id: number }>('/demo', 'POST', { workspace });
            selectWorkspace(demo.workspace_id); refresh();
            goto('/evaluations');
          })}>Charger les exercices de démonstration</button></div>
        <Feedback error={action.error}/>
      </div>
      <div className="welcome-plan">
        {[
          ['1', 'Inscrire les élèves', 'Saisie ou fichier CSV'],
          ['2', 'Préparer l’évaluation', 'Sujet, corrigé et barème'],
          ['3', 'Traiter les copies', 'Lecture, points et validation'],
        ].map(([number, title, hint]) => <div className="welcome-step" key={number}><span>{number}</span><div><strong>{title}</strong><small>{hint}</small></div></div>)}
      </div>
    </div>}
    <div className="metrics">
      {[
        { value: state.groups.length, label: 'Classes et groupes', icon: Users, to: '/classes' },
        { value: state.students.length, label: 'Élèves inscrits', icon: UserRound, to: '/eleves' },
        { value: state.assessments.length, label: 'Évaluations', icon: BookOpen, to: '/evaluations' },
        { value: ongoing.length, label: 'Traitements ouverts', icon: ClipboardList, to: '/parametres/taches' },
      ].map(({ label, value, icon: Icon, to }) => <a className="card metric" href={'#' + to} key={to}>
        <div className="metric-icon"><Icon size={19}/></div><strong>{value}</strong><span>{label}</span>
      </a>)}
    </div>
    <DashboardWork key={workspace} state={state} workspace={workspace}/>
    <Section title="Évaluations récentes" actions={<a className="text-link" href="#/evaluations">Toutes les évaluations <ArrowRight size={15}/></a>}>
      {state.assessments.length ? state.assessments.slice(0, 5).map(assessment =>
        <AssessmentLink key={assessment.id} assessment={assessment} group={state.groups.find(g => g.id === assessment.group_id)?.name}/>
      ) : <Empty title="Aucune évaluation enregistrée" description="Les évaluations apparaîtront ici après leur création."/>}
    </Section>
  </>;
}
function useHash() {
  const read = () => location.hash.slice(1) || '/';
  const [path, setPath] = useState(read);
  useEffect(() => {
    const onHash = () => setPath(read());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  return path;
}
function useRouteAnnouncement(path: string, fallback: string) {
  const main = useRef<HTMLElement>(null);
  const announcement = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const content = main.current;
    const status = announcement.current;
    if (!content || !status) return;
    const cible = new URLSearchParams(path.split('?')[1]).get('cible');
    const repair = cible ? document.getElementById(`regler-${cible}`) : null;
    if (!repair?.contains(document.activeElement)) {
      if (!cible) window.scrollTo(0, 0);
      content.focus({ preventScroll: true });
    }

    function updateTitle() {
      const heading = content?.querySelector('h1')?.textContent?.trim() || fallback;
      const activeStep = content?.querySelector('.steps [aria-current="step"]');
      const step = (activeStep?.querySelector('span') ?? activeStep)?.textContent?.trim();
      const label = step ? `${heading} · ${step}` : heading;
      document.title = `${label} · Atelier de correction`;
      if (status && status.textContent !== label) status.textContent = label;
    }

    updateTitle();
    const observer = new MutationObserver(updateTitle);
    observer.observe(content, { childList: true, subtree: true, characterData: true, attributeFilter: ['aria-current'] });
    return () => observer.disconnect();
  }, [path, fallback]);
  return { main, announcement };
}
function App() {
  const path = useHash();
  const [workspace, setWorkspace] = useState(() => Number(sessionStorage.getItem('atelier-workspace')) || 1);
  function selectWorkspace(id: number) {
    sessionStorage.setItem('atelier-workspace', String(id)); setWorkspace(id);
  }
  const [navOpen, setNavOpen] = useState(false);
  const resource = useResource<AppState>(`/state?workspace=${workspace}`, 5000);
  const state = resource.data;
  useEffect(() => { setNavOpen(false); }, [path]);
  const [route, query] = path.split('?');
  const parts = route.split('/').filter(Boolean);
  const section = parts[0];
  const fallback = section === 'copies' ? 'Copie' : nav.find(item => item.path === `/${section ?? ''}`)?.label ?? 'Tableau de bord';
  const { main, announcement } = useRouteAnnouncement(path, fallback);
  let content = <Loading/>;
  if (section === 'guide') content = <CorrectionGuide/>;
  else if (state) {
    const common = { state, workspace, selectWorkspace, refresh: resource.refresh };
    if (section === 'imports') content = <Reception key={workspace} {...common}/>;
    else if (section === 'classes') {
      const list = new URLSearchParams(query).get('liste') ?? '';
      content = <Classes key={`${workspace}:${list}`} initialList={list} {...common}/>;
    }
    else if (section === 'eleves') content = <Students {...common} studentId={Number(parts[1]) || undefined} groupId={parts[1]?.startsWith('groupe-') ? Number(parts[1].slice(7)) : undefined}/>;
    else if (section === 'evaluations' && Number(parts[1])) {
      const params = new URLSearchParams(query);
      content = <AssessmentScreen key={parts[1]} {...common} id={Number(parts[1])} step={parts[2]}
        circuitCopy={params.get('copie') ?? undefined} circuitVerification={params.get('verification') ?? undefined}
        circuitFile={params.get('etat') ?? undefined}/>;
    }
    else if (section === 'evaluations') content = <Assessments {...common} creating={parts[1] === 'nouvelle'}/>;
    else if (section === 'copies' && Number(parts[1])) content = <CopyStudio key={parts[1]} {...common} id={Number(parts[1])} mode={parts[2]} anonymous={new URLSearchParams(query).has('pseudonyme')}/>;
    else if (section === 'parametres') content = <Settings {...common} showJobs={parts[1] === 'taches'}/>;
    else content = <Dashboard {...common}/>;
  } else if (resource.error) content = <><Feedback error={resource.error}/><button type="button" onClick={resource.refresh}>Réessayer</button></>;
  const selectedPath = (item: string) => item === '/' ? path === '/' : path.startsWith(item) || item === '/evaluations' && section === 'copies';
  return <div className={'shell' + (navOpen ? ' nav-open' : '')}>
    <div ref={announcement} className="screen-reader" role="status" aria-live="polite" aria-atomic="true" data-annonce-navigation=""/>
    <a href="#main" className="skip" onClick={event => { event.preventDefault(); document.getElementById('main')?.focus(); }}>Aller au contenu</a>
    <button type="button" className="mobile-menu icon-button" title="Menu" aria-label="Menu" aria-expanded={navOpen} onClick={() => setNavOpen(!navOpen)}>{navOpen ? <PanelLeftClose/> : <Menu/>}</button>
    <aside className="sidebar">
      <a className="brand" href="#/"><span className="brand-mark"><PenLine size={21}/></span><span>Atelier<span>de correction</span></span></a>
      <nav aria-label="Navigation principale">
        {nav.map(({ path: item, label, icon: Icon }) => <a key={item} href={'#' + item} aria-current={selectedPath(item) ? 'page' : undefined}><Icon size={18}/>{label}</a>)}
      </nav>
      <div className="sidebar-bottom">
        {state && !!state.workspaces.length && <label htmlFor="workspace">Espace de travail<select id="workspace" value={workspace} onChange={event => { selectWorkspace(Number(event.target.value)); goto('/'); }}>
          {state.workspaces.map(space => <option key={space.id} value={space.id}>{space.name}</option>)}
        </select></label>}
        <p><HardDrive size={15}/> Données sur ce poste</p>
      </div>
    </aside>
    <main ref={main} id="main" className={section === 'copies' ? 'main studio-main' : 'main'} tabIndex={-1}>
      <div className="topline"><span>Atelier enseignant</span>
        <Tag tone={resource.error ? 'warn' : 'ready'}><span className="status-dot"/>
          <span role="status">{resource.stale >= 2 && resource.disconnectedSince !== undefined
            ? `Connexion perdue depuis ${new Date(resource.disconnectedSince).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })}. Les données affichées peuvent être périmées.`
            : resource.error ? 'Serveur inaccessible' : 'Session locale'}</span>
        </Tag>
      </div>
      <div className="content">{content}</div>
    </main>
  </div>;
}
createRoot(document.getElementById('root')!).render(<App/>);
