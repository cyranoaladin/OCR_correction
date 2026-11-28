import { useState } from 'react';
import { ArrowLeft, FileUp, Plus, Search } from 'lucide-react';
import { api, apiRoot, goto } from './api.ts';
import { errorKinds, formatScore, textDate } from './logic.ts';
import { StudentAccommodations } from './pap.tsx';
import { ButtonLink, Download, Empty, Feedback, Heading, ListLink, Loading, Section, Tag, useAction, useResource } from './ui.tsx';
import type { AppState, ErrorKind, ImportPreview, Student } from './types.ts';
import { StudentSummary } from './student-summary.tsx';

export type WorkspaceProps = { state: AppState; workspace: number; refresh: () => void };

type RosterProgress = {
  status: 'published' | 'analysed' | 'partial' | 'imported'; year?: string;
  pending?: number; conflicts?: number; deferred?: number; created?: number; matched?: number; enrolled?: number;
};
type RosterLayout = {
  year: string; separator?: string | null; encoding: string; default_group: string; trusted_ids: boolean;
  header_row: number; column_map?: Record<string, number> | null; full_name_convention?: string | null;
};
type PublishedRoster = RosterProgress & { id: string; group: string; count: number; sha256: string; resume?: RosterLayout };
type CsvPreview = ImportPreview & {
  columns?: string[]; proposed_map?: Record<string, number>; detected_rows?: number; pending?: number;
  token?: string | null; receipt?: RosterProgress; deferred_lines?: number[];
};

const rosterStatus = { published: 'Déposée', analysed: 'Analysée', partial: 'À compléter', imported: 'Importée' };

function academicYear() {
  const date = new Date();
  const first = date.getMonth() >= 7 ? date.getFullYear() : date.getFullYear() - 1;
  return `${first}-${first + 1}`;
}

export function Classes({ state, workspace, refresh, initialList = '' }: WorkspaceProps & { initialList?: string }) {
  const action = useAction();
  const importer = useAction();
  const [year, setYear] = useState(academicYear);
  const [className, setClassName] = useState('');
  const [csv, setCsv] = useState('');
  const [preview, setPreview] = useState<CsvPreview>();
  const [selectedList, setSelectedList] = useState(initialList);
  const [delimiter, setDelimiter] = useState('');
  const [headerRow, setHeaderRow] = useState(1);
  const [role, setRole] = useState('roster');
  const [defaultGroup, setDefaultGroup] = useState('');
  const [trustedIds, setTrustedIds] = useState(false);
  const [encoding, setEncoding] = useState('utf-8');
  const [fullName, setFullName] = useState(false);
  const [columnMap, setColumnMap] = useState<Record<string, number>>();
  const [identities, setIdentities] = useState<Record<number, number>>({});
  const [previewKey, setPreviewKey] = useState('');
  const [previewPage, setPreviewPage] = useState(0);
  const delivery = useResource<{ lists: PublishedRoster[] }>(`/imports/lists?workspace=${workspace}`);
  const published = delivery.data?.lists.find(item => item.id === selectedList);
  const resume = published?.resume;
  const publishedRoute = published ? '/imports/lists/' + encodeURIComponent(published.id) : undefined;
  const classCount = (id: number) => state.students.filter(s => s.group_id === id || s.group_ids?.includes(id) || s.groups?.split(',').includes(String(id))).length;
  const options = { year, workspace, role, default_group: defaultGroup, trusted_ids: trustedIds,
    column_map: columnMap, identities, header_row: headerRow,
    ...(fullName ? { full_name_convention: 'surname_uppercase_first' } : {}), ...(delimiter ? { separator: delimiter } : {}) };
  const input = published ? { ...options, encoding, ...resume, sha256: published.sha256 } : { ...options, csv };
  const inputKey = JSON.stringify(input);
  const previewCurrent = previewKey === inputKey;
  const schema = preview;
  function resetPreview() {
    setPreview(undefined); setColumnMap(undefined); setIdentities({}); setPreviewKey(''); setPreviewPage(0); setFullName(false);
  }
  const previewRows = preview?.rows ?? preview?.students ?? [];
  const firstDeferred = previewRows.findIndex(row => schema?.deferred_lines?.includes(row.line ?? -1));
  const mapping = resume ? resume.column_map ?? schema?.proposed_map : columnMap ?? schema?.proposed_map;
  return <>
    <Heading title="Classes et groupes" subtitle="Inscriptions par année scolaire et import des listes d’élèves."/>
    <div className="two-columns start">
      <Section title="Groupes enregistrés">
        <form className="form-stack" onSubmit={event => {
          event.preventDefault();
          void action.run(async () => {
            await api('/groups', 'POST', { name: className, year, workspace });
            setClassName(''); refresh();
          }, 'Groupe créé.');
        }}>
          <div className="fields"><label>Nom de classe ou de groupe<input required value={className} onChange={e => setClassName(e.target.value)} placeholder="Première A"/></label>
            <label>Année scolaire<input required value={year} onChange={e => { setYear(e.target.value); setPreview(undefined); }}/></label>
          </div>
          <button className="primary" disabled={action.loading}><Plus size={17}/> Créer le groupe</button>
          <Feedback {...action}/>
        </form>
        {state.groups.length ? <div className="list">
          {state.groups.map(group => <ListLink key={group.id} to={`/eleves/groupe-${group.id}`} details={<><Tag>{group.year}</Tag><span>{group.student_count ?? classCount(group.id)} élèves</span></>}>
            <span className="list-title">{group.name}</span>
          </ListLink>)}
        </div> : <Empty title="Aucun groupe enregistré"/>}
      </Section>
      <Section title="Importer les élèves">
        <div className="form-stack">
          <p>Destination · <strong>{state.workspaces.find(space => space.id === workspace)?.name}</strong></p>
          <div className="fields">
            <label>Rôle du CSV<select value={role} onChange={event => { setRole(event.target.value); setSelectedList(''); resetPreview(); }}>
              <option value="roster">Liste d’élèves</option><option value="mapping">Cartographie de copies</option>
              <option value="matching">Propositions de rapprochement</option>
            </select></label>
            <label>Encodage du fichier<select value={resume?.encoding ?? encoding} disabled={!!resume}
              onChange={event => { setEncoding(event.target.value); resetPreview(); }}>
              <option value="utf-8">UTF-8</option><option value="windows-1252">Windows-1252</option>
            </select></label>
          </div>
          {role === 'roster' && !!delivery.data?.lists.length && <label>Liste remise par le préparateur<select
            value={selectedList} disabled={importer.loading} onChange={event => {
              const reference = delivery.data?.lists.find(item => item.id === event.target.value);
              setSelectedList(reference?.id ?? '');
              setCsv(''); setDefaultGroup(reference?.group ?? ''); setTrustedIds(false); resetPreview();
            }}><option value="">Choisir une liste publiée</option>
            {delivery.data.lists.map(item => <option key={item.id} value={item.id}>
              {item.group} · {item.count} ligne(s) · {rosterStatus[item.status]}{item.year ? ' ' + item.year : ''}
            </option>)}
          </select></label>}
          {!!selectedList && delivery.data && !published && <p role="alert">La liste sélectionnée est absente de la remise publiée.</p>}
          {published && <div className="row">
            <Tag tone={published.status === 'imported' ? 'ready' : published.status === 'partial' ? 'warn' : ''}>{rosterStatus[published.status]}</Tag>
            {['partial', 'imported'].includes(published.status) && <span>{published.enrolled ?? 0} inscription(s) · {published.matched ?? 0} identité(s) retrouvée(s)</span>}
            {!!((published.pending ?? 0) + (published.conflicts ?? 0) + (published.deferred ?? 0)) &&
              <Tag tone="warn">{(published.pending ?? 0) + (published.conflicts ?? 0) + (published.deferred ?? 0)} point(s) à revoir</Tag>}
          </div>}
          {!selectedList && <><label className="file-picker"><FileUp size={20}/> Ouvrir un fichier CSV<input type="file" accept=".csv,.tsv,text/csv,text/tab-separated-values" onChange={event => {
            const file = event.target.files?.[0];
            if (file) void importer.run(async () => {
              try { setCsv(new TextDecoder(encoding, { fatal: true }).decode(await file.arrayBuffer())); }
              catch { throw new Error('Le fichier ne correspond pas à cet encodage. Choisissez l’encodage puis ouvrez-le de nouveau.'); }
              resetPreview();
            });
          }}/></label>
          <label>Contenu CSV<textarea rows={5} value={csv} onChange={event => { setCsv(event.target.value); resetPreview(); }} placeholder={'student_id;nom;prenom;classe\n001;Élève fictif;Célia;Première A'}/></label></>}
          <div className="fields"><label>Séparateur<select value={resume ? resume.separator ?? '' : delimiter}
            disabled={!!resume} onChange={e => { setDelimiter(e.target.value); resetPreview(); }}>
            <option value="">Détection automatique</option><option value=";">Point-virgule</option><option value=",">Virgule</option><option value={'\t'}>Tabulation</option>
          </select></label><label>Ligne d’en-tête<input type="number" min={1} max={50}
            value={resume?.header_row ?? headerRow} disabled={!!resume}
            onChange={e => { setHeaderRow(Number(e.target.value)); resetPreview(); }}/></label>
            <label>Année d’inscription<input value={resume?.year ?? year} disabled={!!resume}
              onChange={e => { setYear(e.target.value); setPreview(undefined); }}/></label></div>
          {role === 'roster' && <>
            <label>Groupe si absent du CSV<input value={resume ? resume.default_group || published?.group || '' : defaultGroup || published?.group || ''} disabled={!!resume}
              onChange={event => setDefaultGroup(event.target.value)}/></label>
            <label className="check"><input type="checkbox" checked={resume?.trusted_ids ?? trustedIds} disabled={!!resume}
              onChange={event => setTrustedIds(event.target.checked)}/>
              Les identifiants appartiennent au même domaine institutionnel que ceux de cet espace</label>
            {schema?.columns?.length ? <fieldset><legend>Colonnes de la liste</legend><div className="fields">
              {Object.entries({ student_id: 'Identifiant', nom: 'Nom', prenom: 'Prénom', classe: 'Classe', groupe: 'Groupe', full_name: 'Nom complet' }).map(([field, label]) =>
                <label key={field}>{label}<select aria-label={"Associer " + label} value={mapping?.[field] ?? ''} disabled={!!resume}
                  onChange={event => {
                    const next = { ...(columnMap ?? schema.proposed_map) };
                    if (event.target.value === '') delete next[field];
                    else next[field] = Number(event.target.value);
                    setColumnMap(next); setIdentities({});
                  }}><option value="">Ignorer / non fourni</option>
                  {schema.columns?.map((name, position) => <option key={position} value={position}>{position + 1} · {name}</option>)}
                </select></label>)}
            </div></fieldset> : null}
            {typeof mapping?.full_name === 'number' &&
              <label className="check"><input type="checkbox" checked={resume ? !!resume.full_name_convention : fullName} disabled={!!resume}
                onChange={event => setFullName(event.target.checked)}/>
                La colonne de nom complet commence par le nom en majuscules, suivi du prénom</label>}
          </>}
          <div className="row">
            <button type="button" disabled={(!published && !csv.trim()) || importer.loading} onClick={() => void importer.run(async () => {
              const path = publishedRoute ? publishedRoute + '/preview' : '/students/preview';
              setPreview(await api<CsvPreview>(path, 'POST', input));
              setPreviewPage(0); setPreviewKey(inputKey);
              if (published) delivery.refresh();
            })}>Afficher l’aperçu</button>
            {role === 'roster' && preview && <button className="primary" type="button"
              disabled={importer.loading || !previewCurrent || !!preview.errors?.length || !!schema?.pending ||
                (!!selectedList && (!publishedRoute || !preview.token))}
              onClick={() => void importer.run(async () => {
                if (publishedRoute) {
                  await api(publishedRoute + '/import', 'POST', { ...input, token: preview.token });
                  delivery.refresh();
                } else {
                  await api('/students/import', 'POST', input);
                }
                resetPreview(); setCsv(''); refresh();
            }, 'Élèves enregistrés.')}>Valider l’import</button>}
            <a className="text-link" href={'data:text/csv;charset=utf-8,' + encodeURIComponent('student_id;nom;prenom;classe;groupe\n001;Élève fictif;Célia;Première A;G1\n002;Élève fictif;Célia;Première A;G2\n')} download="exemple-eleves.csv">CSV exemple</a>
          </div>
          <Feedback {...importer}/>
        </div>
        {preview && <div className="preview">
          <h3>Aperçu de l’import</h3>
          {schema?.receipt?.status === 'imported' && <p>Cette version est déjà importée pour l’année {schema.receipt.year}.</p>}
          {firstDeferred >= 0 && <button type="button" onClick={() => setPreviewPage(Math.floor(firstDeferred / 100))}>
            Accéder aux lignes différées
          </button>}
          {!previewCurrent && <p>Actualisez l’aperçu pour vérifier vos modifications.</p>}
          {role !== 'roster' && <p>{schema?.detected_rows ?? 0} proposition(s) détectée(s). Ce rôle ne crée aucune identité.</p>}
          {!!preview.errors?.length && <ul className="error-list">{preview.errors.map((error, index) => <li key={index}>{typeof error === 'string' ? error : `Ligne ${error.line} — ${error.message ?? error.error ?? 'entrée invalide'}`}</li>)}</ul>}
          {previewRows.length > 0 ? <div className="table-wrap"><table><thead><tr><th>Ligne</th><th>Identifiant</th><th>Élève</th><th>Classe</th><th>État</th></tr></thead>
            <tbody>{previewRows.slice(previewPage * 100, (previewPage + 1) * 100).map((row, index) => <tr key={row.line ?? index}><td>{row.line ?? '—'}</td><td><code>{row.student_id ?? 'Attribué à l’import'}</code></td><td>{row.nom} {row.prenom}</td><td>{row.classe ?? row.group}</td><td>{row.status ?? String(row.action ?? 'À importer')}
              {Array.isArray(row.inscriptions_nouvelles) && row.inscriptions_nouvelles.length > 0 &&
                <p className="hint">Inscription(s) à ajouter · {row.inscriptions_nouvelles.join(', ')}</p>}
              {row.action === 'à confirmer' && row.line !== undefined && <label>Décision ligne {row.line}<select
                value={identities[row.line] ?? ''} onChange={event => {
                  const next = { ...identities };
                  if (event.target.value === '') delete next[row.line!];
                  else next[row.line!] = Number(event.target.value);
                  setIdentities(next);
                }}><option value="">Choisir</option><option value="-1">Laisser en attente</option>
                <option value="0">Confirmer une identité distincte</option>
                {(row.candidates as Array<Student & { groups: string[] }> | undefined)?.map(candidate =>
                  <option key={candidate.id} value={candidate.id}>{candidate.nom} {candidate.prenom} · {candidate.student_id}
                    {candidate.groups.length ? ' · ' + candidate.groups.join(', ') : ''}</option>)}
              </select></label>}</td></tr>)}</tbody></table></div> : !preview.errors?.length && <Empty title="Aucune ligne à afficher"/>}
          {previewRows.some(row => row.action === 'à confirmer' && !(row.candidates as unknown[] | undefined)?.length)
            && <button type="button" onClick={() => {
              const next = { ...identities };
              const names = new Map<string, number>();
              previewRows.forEach(row => {
                const key = (row.nom + '\n' + row.prenom).toLocaleLowerCase('fr').normalize('NFD').replace(/\p{Diacritic}/gu, '');
                names.set(key, (names.get(key) ?? 0) + 1);
              });
              previewRows.forEach(row => {
                const key = (row.nom + '\n' + row.prenom).toLocaleLowerCase('fr').normalize('NFD').replace(/\p{Diacritic}/gu, '');
                if (row.line !== undefined && row.action === 'à confirmer' && next[row.line] === undefined &&
                    !(row.candidates as unknown[] | undefined)?.length && names.get(key) === 1) next[row.line] = 0;
              });
              setIdentities(next);
            }}>Confirmer ensemble les nouveaux élèves sans homonyme</button>}
          {previewRows.length > 100 && <div className="row">
            <button type="button" disabled={!previewPage} onClick={() => setPreviewPage(previewPage - 1)}>Lignes précédentes</button>
            <span>{previewPage * 100 + 1}–{Math.min((previewPage + 1) * 100, previewRows.length)} sur {previewRows.length}</span>
            <button type="button" disabled={(previewPage + 1) * 100 >= previewRows.length}
              onClick={() => setPreviewPage(previewPage + 1)}>Lignes suivantes</button>
          </div>}
        </div>}
      </Section>
    </div>
  </>;
}
type Evaluation = { assessment_id: number; title: string; date: string; profile: string; variant: string; attendance: string; grade: string | null; has_newer_attempt?: boolean;
  adaptation?: { variant: string; reference_variant: string; questions_not_asked: string[] } };
type HistoryItem = { assessment?: { id: number }; copy_id?: number };
type Skill = { skill: string; count: number; successes: number; state: string; not_evaluated: number; not_observable: number; not_solicited?: number };
type Observation = { skill?: string; objective_id?: string; criterion_id: string; label: string; points: string; max: string; date: string; motive: string;
  title: string; question: string; difficulty: string | null; copy_id: number; snapshot_id: number;
  proof: { id?: string; page_id?: number; text: string; kind?: 'oral' } | null; error_kind?: ErrorKind | null };
type Interview = { recent_successes: Observation[]; recurring_gaps: Array<{ skill: string; error_kind?: ErrorKind; observations: Observation[] }>;
  contrasts: Array<{ skill: string; difficulty: string | null; observations: Observation[] }>;
  review_plan: Array<{ skill: string; error_kind?: ErrorKind; action: string; observations: Observation[] }> };
type StudentHistory = { student: Student; evaluations: Evaluation[]; history: HistoryItem[]; observations: Observation[]; skills: Skill[]; rule: string;
  interview: Interview };
function ObservationLinks({ items }: { items: Observation[] }) {
  return <ul className="plain-list">{items.map(item => <li key={item.snapshot_id + '-' + item.criterion_id}>
    <a className="text-link" href={`#/copies/${item.copy_id}/validation`}>{item.title} · {item.question} · {item.label}</a>
    <small>{textDate(item.date)} · {formatScore(item.points)} / {formatScore(item.max)}
      {item.error_kind && ` · ${errorKinds[item.error_kind]}`}</small>
  </li>)}</ul>;
}
const attendanceLabels: Record<string, string> = { present: 'Présent', absent: 'Absent', exempt: 'Dispensé', not_submitted: 'Copie non remise', not_imported: 'Copie non importée' };
type RetainedSource = { kind: string; sha256: string; page_ids: number[] };
type PrivacyImpact = {
  blockers: {code: string; message: string}[];
  counts?: Record<string, number>;
  deletion_available?: boolean;
  preview_token?: string | null;
  dissociation_available?: boolean;
  dissociation_token?: string | null;
  retained_files?: RetainedSource[];
  shared_purge?: {
    preview_token: string;
    retired_sources: string[];
    retained_page_ids: number[];
    rasterized_page_ids: number[];
  } | null;
};
type DissociationReceipt = {
  status: 'dissocié';
  retained_files: RetainedSource[];
  cleanup_pending: boolean;
  archives_before_purge: 'bloquées';
};
const retainedSourceLabels: Record<string, string> = {
  source: 'Fichier PDF ou image d’origine',
  container: 'Archive ZIP d’origine',
  page_jpeg: 'Image de page partagée',
  thumbnail_jpeg: 'Miniature partagée',
  derived_image: 'Image dérivée partagée',
};
function RetainedSources({ files }: { files: RetainedSource[] }) {
  return <ul className="plain-list">
    {files.map(file => <li className="form-stack tight" key={file.kind + file.sha256}>
      <strong>{retainedSourceLabels[file.kind] ?? 'Fichier partagé'}</strong>
      <span>Pages liées au périmètre examiné · {file.page_ids.join(', ')}</span>
      <code className="reference-text">{file.sha256}</code>
    </li>)}
  </ul>;
}
function History({ studentId, students, workspace, refresh }: { studentId: number; students: Student[]; workspace: number; refresh: () => void }) {
  const resource = useResource<StudentHistory>(`/students/${studentId}/history`);
  const record = resource.data;
  const [impact, setImpact] = useState<PrivacyImpact>();
  const [externalChecked, setExternalChecked] = useState(false);
  const [retainedChecked, setRetainedChecked] = useState(false);
  const [replacementChecked, setReplacementChecked] = useState(false);
  const [purged, setPurged] = useState<{ cleanup_pending?: boolean }>();
  const [dissociated, setDissociated] = useState<DissociationReceipt>();
  const privacy = useAction();
  const student = record?.student ?? students.find(s => s.id === studentId);
  const scopedStudent = students.find(item => item.id === studentId);
  const accommodations = new URLSearchParams(location.hash.split('?')[1]).get('onglet') === 'amenagements';
  const retainedFiles = impact?.retained_files ?? [];
  const dissociationToken = impact?.dissociation_available && retainedFiles.length ? impact.dissociation_token : null;
  const purgeToken = impact?.deletion_available && !impact.dissociation_available && !retainedFiles.length ? impact.preview_token : null;
  const separation = impact?.shared_purge;
  if (dissociated) return <>
    <Heading title={dissociated.retained_files.length ? 'Dossier dissocié ; données encore présentes dans une source partagée.' : 'Dossier dissocié'}/>
    <Section title="Résultat de la dissociation">
      <div className="form-stack">
        <p>Les liens et données du dossier individuel ont été retirés de l’Atelier. Les fichiers partagés ci-dessous restent stockés à l’identique. Ils peuvent encore contenir des données de l’élève.</p>
        <RetainedSources files={dissociated.retained_files}/>
        {dissociated.archives_before_purge === 'bloquées' && <p>Les archives antérieures de cette installation sont bloquées à la restauration.</p>}
        {dissociated.cleanup_pending && <p>Le nettoyage des fichiers propres au dossier reste en attente. Consultez le diagnostic.</p>}
        <ButtonLink to="/eleves">Revenir aux élèves</ButtonLink>
      </div>
    </Section>
  </>;
  if (purged) return <>
    <Heading title="Dossier supprimé"/>
    <Section title="Résultat de la purge">
      <p>Les archives antérieures de cette installation sont bloquées à la restauration.
        {purged.cleanup_pending && ' Le nettoyage des fichiers reste en attente. Consultez le diagnostic.'}</p>
      <ButtonLink to="/eleves">Revenir aux élèves</ButtonLink>
    </Section>
  </>;
  return <>
    <Heading title={student ? `${student.prenom} ${student.nom}` : 'Historique de l’élève'} eyebrow={<a href="#/eleves"><ArrowLeft size={14}/> Élèves</a>}/>
    {scopedStudent && <nav className="steps" aria-label="Dossier élève">
      <a href={`#/eleves/${studentId}`} aria-current={!accommodations ? 'page' : undefined}>Résultats</a>
      <a href={`#/eleves/${studentId}?onglet=amenagements`} aria-current={accommodations ? 'page' : undefined}>Aménagements</a>
    </nav>}
    {accommodations && scopedStudent ? <StudentAccommodations workspace={workspace} student={scopedStudent} students={students}/> : <>
    <Feedback error={resource.error}/>
    {!record && !resource.error && <Loading/>}
    {record && <>
      <Section title="Évaluations et résultats">
        {record.evaluations.length ? <div className="table-wrap"><table><thead><tr><th>Évaluation</th><th>Date</th><th>Note sur 20</th><th>État</th></tr></thead><tbody>
          {record.evaluations.map(item => {
            const copy = record.history.find(history => history.assessment?.id === item.assessment_id);
            return <tr key={item.assessment_id}><td>{copy?.copy_id ? <a className="text-link" href={`#/copies/${copy.copy_id}/validation`}>{item.title}</a> : item.title}<small>{item.profile} · variante {item.variant}</small>
              {item.adaptation && <small>Variante adaptée {item.adaptation.variant} · Questions non demandées {item.adaptation.questions_not_asked.join(', ')}</small>}</td>
              <td>{textDate(item.date)}</td><td>{formatScore(item.grade)}</td><td>{item.grade !== null ? 'Validé' : item.attendance === 'present' ? 'Résultat en attente' : attendanceLabels[item.attendance] ?? item.attendance}
                {item.has_newer_attempt && <small>Dernière note validée · nouvelle tentative en cours</small>}</td></tr>;
          })}
        </tbody></table></div> : <Empty title="Aucune évaluation inscrite dans l’historique"/>}
      </Section>
      <Section title="Synthèse des compétences">
        {record.skills.length ? <div className="table-wrap"><table><thead><tr><th>Compétence</th><th>Observations</th><th>Réussites complètes</th><th>Occasions sans observation</th><th>État</th></tr></thead><tbody>
          {record.skills.map(item => <tr key={item.skill}><td>{item.skill}</td><td>{item.count}</td><td>{item.successes}</td>
            <td>{item.not_evaluated > 0 && <small>{item.not_evaluated} non évaluée(s)</small>}
              {item.not_observable > 0 && <small>{item.not_observable} non observable(s)</small>}
              {!!item.not_solicited && <small>{item.not_solicited} non sollicitée(s)</small>}
              {!item.not_evaluated && !item.not_observable && !item.not_solicited && '—'}</td>
            <td><Tag tone={item.state === 'maîtrisé' ? 'ready' : ''}>{item.state}</Tag></td></tr>)}
        </tbody></table></div> : <Empty title="Aucune compétence définie dans les barèmes"/>}
        <p className="hint inner">{record.rule}</p>
      </Section>
      {record.interview && <Section title="Préparer un entretien">
        <div className="form-stack">
          <h3>Réussites récentes</h3>
          {record.interview.recent_successes.length ? <ObservationLinks items={record.interview.recent_successes}/>
            : <p className="hint">Aucune réussite validée avec preuve.</p>}
          <h3>Difficultés récurrentes</h3>
          {record.interview.recurring_gaps.length ? record.interview.recurring_gaps.map(item =>
            <details key={item.skill + (item.error_kind ?? '')}><summary>{item.skill} · {item.observations.length} observations
              {item.error_kind && ` · ${errorKinds[item.error_kind]}`}</summary>
              <ObservationLinks items={item.observations}/></details>)
            : <p className="hint">Les observations disponibles concernent moins de deux évaluations par difficulté.</p>}
          {record.interview.contrasts.length > 0 && <details><summary>Observations contrastées</summary>
            {record.interview.contrasts.map((item, index) => <div key={index}>
              <h4>{item.skill} · {item.difficulty ?? 'Difficulté non renseignée'}</h4><ObservationLinks items={item.observations}/>
            </div>)}
          </details>}
          {record.interview.review_plan.length > 0 && <>
            <h3>Plan de révision</h3>
            {record.interview.review_plan.map(item => <div key={item.skill + (item.error_kind ?? '')}><p>{item.action}</p><ObservationLinks items={item.observations}/></div>)}
          </>}
        </div>
      </Section>}
      <StudentSummary studentId={studentId} evaluations={record.evaluations}/>
      <Section title="Dossier individuel">
        <div className="row">
          <Download url={`${apiRoot}/students/${studentId}/privacy/export`}>Exporter les données de l’élève</Download>
          <button type="button" disabled={privacy.loading} onClick={() => void privacy.run(async () => {
            setExternalChecked(false);
            setRetainedChecked(false);
            setReplacementChecked(false);
            setImpact(undefined);
            setImpact(await api(`/students/${studentId}/privacy/impact`));
          })}>Examiner le périmètre de conservation</button>
        </div>
        {impact && <div className="inner form-stack"><p>Vérifiez les documents actifs, les exports et les sauvegardes.</p>
          {!!impact.blockers.length && <ul>{impact.blockers.map(item => <li key={item.code}>{item.message}</li>)}</ul>}
          {!!retainedFiles.length && <div className="notice caution"><div>
            <h3>Fichiers partagés conservés</h3>
            <p>En cas de dissociation, les PDF, images ou ZIP listés restent stockés octet pour octet. Ils peuvent encore contenir des données de l’élève.</p>
            <RetainedSources files={retainedFiles}/>
          </div></div>}
          {(purgeToken || dissociationToken || separation) && <>
            <p>Cette opération est définitive dans l’Atelier. Elle bloquera les anciennes sauvegardes de cette installation.</p>
            <label className="check"><input type="checkbox" checked={externalChecked} disabled={privacy.loading} onChange={e => setExternalChecked(e.target.checked)}/>
              J’ai pris en compte les téléchargements, tirages et autres copies conservées hors de l’Atelier.</label>
          </>}
          {dissociationToken && <>
            <label className="check"><input type="checkbox" checked={retainedChecked} disabled={privacy.loading} onChange={e => setRetainedChecked(e.target.checked)}/>
              Je reconnais que les fichiers partagés listés resteront présents à l’identique et peuvent encore contenir des données de l’élève.</label>
            <button type="button" className="danger-text" disabled={!externalChecked || !retainedChecked || privacy.loading} onClick={() => {
              if (!window.confirm('Confirmer la dissociation définitive du dossier et la conservation des fichiers partagés listés ?')) return;
              void privacy.run(async () => {
                const outcome = await api<DissociationReceipt>(`/students/${studentId}/privacy/dissociate`, 'POST', {
                  preview_token: dissociationToken, acknowledge_external: true, acknowledge_retained_source: true,
                });
                setDissociated(outcome); refresh();
              });
            }}>Dissocier ce dossier</button>
          </>}
          {separation && <div className="form-stack">
            <h3>Séparer le lot et supprimer le dossier</h3>
            <p>La purge retire {separation.retired_sources.length} source(s) partagée(s) et conserve les pages voisines {separation.retained_page_ids.join(', ')} avec leurs décisions et leurs annotations.</p>
            {separation.rasterized_page_ids.length > 0 && <p>Les pages {separation.rasterized_page_ids.join(', ')} gardent l’image intégrale déjà préparée par l’Atelier. Le PDF commun est effacé avec sa couche texte, ses objets vectoriels et ses métadonnées. Vérifiez que ces images suffisent pour les dossiers voisins.</p>}
            <label className="check"><input type="checkbox" checked={replacementChecked} disabled={privacy.loading} onChange={e => setReplacementChecked(e.target.checked)}/>
              J’ai vérifié l’attribution et le contenu des pages voisines et j’autorise l’effacement des sources partagées indiquées.</label>
            <button type="button" className="danger-text" disabled={!externalChecked || !replacementChecked || privacy.loading} onClick={() => {
              if (!window.confirm('Confirmer la séparation du lot et la suppression définitive du dossier sélectionné ?')) return;
              void privacy.run(async () => {
                const outcome = await api<{ cleanup_pending?: boolean }>(`/students/${studentId}/privacy/purge-shared`, 'POST', {
                  preview_token: separation.preview_token, acknowledge_external: true, acknowledge_source_changes: true,
                });
                setPurged(outcome); refresh();
              });
            }}>Séparer le lot et supprimer définitivement ce dossier</button>
          </div>}
          {purgeToken && <button type="button" className="danger-text" disabled={!externalChecked || privacy.loading} onClick={() => {
            if (!window.confirm('Confirmer la suppression définitive du dossier sélectionné ?')) return;
            void privacy.run(async () => {
              const outcome = await api<{ cleanup_pending?: boolean }>(`/students/${studentId}/privacy/purge`, 'POST',
                {preview_token: purgeToken, acknowledge_external: true});
              setPurged(outcome); refresh();
            });
          }}>Supprimer définitivement ce dossier</button>}
        </div>}
        <Feedback {...privacy}/>
      </Section>
      <Section title="Observations">
        {record.observations.length ? <div className="table-wrap"><table><thead><tr><th>Compétence et critère</th><th>Points</th><th>Décision et preuve</th><th>Évaluation</th></tr></thead><tbody>
          {record.observations.map((item, index) => <tr key={index}>
            <td>{item.skill || '—'}<small>{item.criterion_id} · {item.label}</small>
              {item.objective_id && <small>Repère Atelier · {item.objective_id}</small>}
              {item.difficulty && <small>Difficulté · {item.difficulty}</small>}</td>
            <td>{formatScore(item.points)} / {formatScore(item.max)}</td>
            <td>{item.motive}{item.proof && <details><summary>{item.proof.kind === 'oral' ? 'Preuve orale' : `Région ${item.proof.id}`}</summary>
              {item.proof.text && <blockquote>{item.proof.text}</blockquote>}
              {item.proof.page_id && <a className="text-link" href={`${apiRoot}/pages/${item.proof.page_id}/image`} target="_blank" rel="noreferrer">Ouvrir la page de preuve</a>}
            </details>}</td>
            <td><a className="text-link" href={`#/copies/${item.copy_id}/validation`}>{item.title}</a><small>{textDate(item.date)}</small></td>
          </tr>)}
        </tbody></table></div> : <Empty title="Aucune observation validée"/>}
      </Section>
    </>}</>}
  </>;
}
export function Students({ state, workspace, studentId, groupId, refresh }: WorkspaceProps & { studentId?: number; groupId?: number }) {
  const [filter, setFilter] = useState('');
  if (studentId) return <History key={studentId} studentId={studentId} students={state.students} workspace={workspace} refresh={refresh}/>;
  const needle = filter.trim().toLocaleLowerCase('fr');
  const filtered = state.students.filter(student =>
    (!groupId || student.group_id === groupId || student.group_ids?.includes(groupId) || student.groups?.split(',').includes(String(groupId))) &&
    `${student.student_id} ${student.nom} ${student.prenom} ${student.prenom} ${student.nom}`.toLocaleLowerCase('fr').includes(needle)
  );
  const selected = state.groups.find(g => g.id === groupId);
  return <>
    <Heading title={selected ? `Élèves · ${selected.name}` : 'Élèves'} subtitle="Consulter les inscriptions, les résultats et les observations de chaque élève."
      actions={<ButtonLink to="/classes"><FileUp size={16}/> Importer une liste</ButtonLink>}/>
    <Section title="Liste des élèves" actions={<div className="row">
      <label className="search"><Search size={17}/><input value={filter} onChange={e => setFilter(e.target.value)} placeholder="Nom ou identifiant" aria-label="Rechercher un élève"/></label>
      <select aria-label="Filtrer par groupe" value={groupId ?? ''} onChange={event => goto(event.target.value ? '/eleves/groupe-' + event.target.value : '/eleves')}>
        <option value="">Tous les groupes</option>{state.groups.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
      </select></div>}>
      {filtered.length ? filtered.map(s => <ListLink to={`/eleves/${s.id}`} key={s.id} details={<Tag>{s.student_id}</Tag>}><span className="list-title">{s.prenom} {s.nom}</span></ListLink>)
        : <Empty title={filter ? 'Aucun élève correspondant' : 'Aucun élève inscrit'}/>}
    </Section>
  </>;
}
