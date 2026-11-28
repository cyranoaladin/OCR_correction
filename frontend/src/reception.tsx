import { useEffect, useState } from 'react';
import { api, apiRoot } from './api.ts';
import type { WorkspaceProps } from './students.tsx';
import type { AssessmentData, Job } from './types.ts';
import { ButtonLink, Empty, Feedback, Heading, Loading, Section, Tag, useAction, useResource } from './ui.tsx';

type Counts = Record<'sources' | 'source_pages' | 'pdf_files' | 'copies' | 'pages' | 'prepared' | 'exceptions' | 'assigned' |
  'awaiting_import' | 'processing' | 'imported' | 'reading_pending' | 'correction_pending' | 'validated' | 'pap_confirmed' | 'students' | 'inscriptions', number>;
type Lot = { id: string; version: number; group?: string; evaluation?: string; variant?: string;
  year?: string; unavailable?: boolean; stale_review?: boolean } & Partial<Counts>;
export type Overview = { configured: boolean; lots: Lot[]; summary: Counts };
type RosterList = { id: string; group: string; count: number; status?: 'published' | 'analysed' | 'partial' | 'imported'; year?: string;
  pending?: number; conflicts?: number; deferred?: number };
type PageProof = { source_id: string; page_source: number; page_derivee: number; moitie: string; recadrage_pt: number[];
  rotation_apres_affichage_horaire_deg: number; etat_zone: string };
type Pap = { status: string; version?: number } | null;
type Prepared = { id: string; state: string; pages: number; omissions: number; decisions: string[];
  identity_state: string; proposed?: string; recorded: boolean; copy_id?: number; assigned: boolean; pap: Pap;
  pedagogical_state?: string; workflow?: string; source_list: string; roster_line?: number; provenance: PageProof[];
  excluded: (Omit<PageProof, 'page_derivee' | 'etat_zone'> & { motif: string })[];
  identifier_matches: { student_id: number; assigned_copy: boolean; pap: Pap }[] };
type Handover = { id: string; year: string; group: string; version: number; copies: Prepared[];
  evaluation: { intitule?: string; variante?: string; date?: string }; sources: { id: string; pages: number }[] };
type Check = { token: string; sources: number; copies: number; confirmed_identities: number; pages: number;
  group: string; group_proposal: string; variant: string; assessment: string;
  selections: { copy_id: string; student: number | null; pages: number }[] };
type Choice = { copy_id: string; student: number | null; duplicate_reason: string };
type Receipt = Job & { result?: { copy_ids?: number[] } };
type Review = { id: number; assessment: number; state: 'confirmed' | 'stale' | 'submitted';
  picks: Choice[]; summary: Check | null; job: Receipt | null };

const listStates = { published: 'Déposée', analysed: 'Analysée', partial: 'Importée en partie', imported: 'Importée' };
const taskStates: Record<string, string> = { queued: 'En file', running: 'Import en cours', pausing: 'Mise en pause',
  paused: 'En pause', failed: 'Import en échec', cancelling: 'Annulation en cours', cancelled: 'Annulé' };
const blocked = (job: Receipt | null | undefined) =>
  Boolean(job && ['queued', 'running', 'pausing', 'paused', 'cancelling'].includes(job.state));

function Counters({ counts }: { counts: Counts }) {
  const metrics: [keyof Counts, string][] = [
    ['sources', 'PDF sources'], ['source_pages', 'Pages des PDF sources'], ['pdf_files', 'PDF préparés déposés'], ['copies', 'Copies proposées'],
    ['pages', 'Pages des copies préparées'], ['prepared', 'Préparations prêtes'], ['students', 'Élèves dans l’Atelier'],
    ['inscriptions', 'Inscriptions'], ['awaiting_import', 'Affectations confirmées à importer'],
    ['processing', 'Affectations confirmées en traitement'], ['assigned', 'Affectations importées'],
    ['imported', 'Copies importées'], ['exceptions', 'Exceptions signalées'],
    ['reading_pending', 'Lectures à préparer ou à revoir'], ['correction_pending', 'Corrections à terminer'],
    ['pap_confirmed', 'Applications d’aménagement confirmées'], ['validated', 'Corrections validées'],
  ];
  return <dl className="reception-counts">{metrics.map(([key, label]) =>
    <div key={key}><dt>{label}</dt><dd>{counts[key]}</dd></div>)}</dl>;
}

export function Reception({ workspace, state, refresh }: WorkspaceProps) {
  const slot = `atelier-reception-lot-${workspace}`;
  const [choice, setChoice] = useState(() => sessionStorage.getItem(slot) ?? '');
  const [group, setGroup] = useState('');
  const [evaluation, setEvaluation] = useState('');
  const [filter, setFilter] = useState('');
  const overview = useResource<Overview>(`/imports/reception?workspace=${workspace}`);
  const rosters = useResource<{ lists: RosterList[] }>(`/imports/lists?workspace=${workspace}`);
  const lots = overview.data?.lots ?? [];
  const matching = lots.filter(lot => (!group || lot.group === group) && (!evaluation || lot.evaluation === evaluation) &&
    (!filter || (filter === 'unavailable' ? lot.unavailable : filter === 'stale_review' ? lot.stale_review : Boolean(lot[filter as keyof Counts]))));
  function select(lot: string) {
    setChoice(lot);
    if (lot) sessionStorage.setItem(slot, lot);
    else sessionStorage.removeItem(slot);
  }
  const filterOptions = (key: 'group' | 'evaluation') =>
    [...new Set(lots.map(item => item[key] ?? '').filter(Boolean))].sort();
  return <>
    <Heading title="Réception des fichiers" subtitle={`Destination · ${state.workspaces.find(space => space.id === workspace)?.name ?? ''}`}/>
    <Feedback error={overview.error}/>
    {!overview.data && !overview.error && <Loading/>}
    {overview.data?.configured && <Section title="État de la remise" actions={<button type="button"
      onClick={() => { overview.refresh(); rosters.refresh(); }}>Actualiser la remise</button>}>
      <Counters counts={overview.data.summary}/>
    </Section>}
    <Section title="Listes de groupes" actions={<ButtonLink to="/classes">Ouvrir les classes</ButtonLink>}>
      <Feedback error={rosters.error}/>
      {rosters.data && !rosters.data.lists.length && <p>Aucune liste publiée dans cette remise.</p>}
      {!!rosters.data?.lists.length && <div className="table-wrap"><table>
        <thead><tr><th>Groupe</th><th>Effectif déclaré</th><th>État de la version publiée</th></tr></thead>
        <tbody>{rosters.data.lists.map(item => <tr key={item.id}>
          <td><a className="text-link" href={`#/classes?liste=${encodeURIComponent(item.id)}`}>{item.group}</a></td>
          <td>{item.count}</td><td>{listStates[item.status ?? 'published']}{item.year ? ` · ${item.year}` : ''}
            {!!item.deferred && <span> · {item.deferred} ligne(s) différée(s)</span>}
            {!!item.pending && <span> · {item.pending} choix à confirmer</span>}
            {!!item.conflicts && <span> · {item.conflicts} conflit(s)</span>}
          </td>
        </tr>)}</tbody>
      </table></div>}
    </Section>
    <Section title="Lots préparés" actions={<><ButtonLink to="/evaluations">Documents d’évaluation</ButtonLink>
      <ButtonLink to="/eleves">Aménagements individuels</ButtonLink></>}>
      {overview.data && !overview.data.configured && <Empty title="Zone de remise locale à configurer"/>}
      {!!lots.length && <>
        <div className="fields">
          <label>Groupe proposé<select value={group} onChange={event => setGroup(event.target.value)}>
            <option value="">Tous les groupes</option>{filterOptions('group').map(item => <option key={item}>{item}</option>)}
          </select></label>
          <label>Évaluation proposée<select value={evaluation} onChange={event => setEvaluation(event.target.value)}>
            <option value="">Toutes les évaluations</option>{filterOptions('evaluation').map(item => <option key={item}>{item}</option>)}
          </select></label>
          <label>État des lots<select value={filter} onChange={event => setFilter(event.target.value)}>
            <option value="">Tous les états</option><option value="prepared">Préparations prêtes</option><option value="exceptions">Exceptions signalées</option>
            <option value="awaiting_import">Affectations confirmées à importer</option><option value="processing">Imports en cours</option>
            <option value="imported">Copies importées</option><option value="reading_pending">Lectures à préparer ou à revoir</option>
            <option value="correction_pending">Corrections à terminer</option><option value="validated">Corrections validées</option>
            <option value="stale_review">Sélections à réexaminer</option>
            <option value="unavailable">Lots indisponibles</option>
          </select></label>
        </div>
        <label>Lot publié<select value={matching.some(item => item.id === choice) ? choice : ''}
          onChange={event => select(event.target.value)}>
          <option value="">Choisir un lot</option>
          {matching.map(lot => <option key={lot.id} value={lot.id} disabled={lot.unavailable}>
            {lot.id} · v{lot.version}{lot.unavailable ? ' · indisponible' : ` · ${lot.copies} copie(s)`}
          </option>)}
        </select></label>
        {!!matching.length && <div className="table-wrap"><table>
          <thead><tr><th>Lot et destination proposée</th><th>Sources et copies proposées</th><th>À traiter dans l’Atelier</th></tr></thead>
          <tbody>{matching.map(item => <tr key={item.id}>
            <td>{item.unavailable ? <strong>{item.id}</strong> : <button type="button" className="small" onClick={() => select(item.id)}>Ouvrir le lot {item.id}</button>}
              <p>{[item.group, item.year, item.evaluation, item.variant && `Variante ${item.variant}`].filter(Boolean).join(' · ')}</p></td>
            {item.unavailable ? <td colSpan={2}>Manifeste du lot indisponible. Vérifiez la remise publiée puis actualisez.</td> : <>
              <td>{item.sources} PDF sources · {item.source_pages} pages sources<br/>{item.copies} copies proposées · {item.pages} pages préparées</td>
              <td>{item.awaiting_import} à importer · {item.processing} en cours · {item.imported} importées<br/>
                {item.reading_pending} à lire ou à revoir · {item.correction_pending} à corriger · {item.validated} validées<br/>
                {item.exceptions} exceptions{item.stale_review && ' · Sélection à réexaminer'}</td>
            </>}
          </tr>)}</tbody>
        </table></div>}
        {!matching.length && <p>Aucun lot ne correspond aux filtres.</p>}
      </>}
    </Section>
    {choice && lots.some(lot => lot.id === choice && !lot.unavailable) &&
      <LotReview key={`${workspace}:${choice}`} id={choice} workspace={workspace} state={state}
        refresh={() => { overview.refresh(); refresh(); }}/>}
  </>;
}

function ReviewSummary({ value, roster }: { value: Check; roster?: AssessmentData['roster'] }) {
  return <div className="notice caution"><div>
    <strong>{value.copies} copie(s) · {value.pages} page(s) · {value.sources} source(s) concernée(s)</strong>
    <p>{value.assessment} · {value.group} · Variante {value.variant}</p>
    {value.group !== value.group_proposal && <p>Le groupe proposé est {value.group_proposal}. Vérifiez la destination.</p>}
    <p>{value.confirmed_identities} attribution(s) choisie(s) dans la liste de l’évaluation.</p>
    <details open><summary>Copies et élèves retenus</summary><ul className="plain-list">{value.selections.map(item => {
      const student = roster?.find(person => person.id === item.student);
      return <li key={item.copy_id}>Copie {item.copy_id} · {item.pages} page(s) · {student
        ? `${student.nom} ${student.prenom} · ${student.student_id}` : `identité locale ${item.student ?? 'à établir'}`}</li>;
    })}</ul></details>
  </div></div>;
}

function papLabel(record: Pap) {
  if (!record) return 'À vérifier après attribution';
  if (record.status === 'confirmed') return `Application confirmée · v${record.version}`;
  if (record.status === 'not_supplied') return 'Document non fourni à l’Atelier';
  return 'Aménagement à examiner avant la correction';
}

function LotReview({ id, workspace, state, refresh }: WorkspaceProps & { id: string }) {
  const path = `/imports/prepared/${encodeURIComponent(id)}`;
  const reviewPath = `${path}/review`;
  const workspaceQuery = `?workspace=${workspace}`;
  const [assessment, setAssessment] = useState<number>();
  const [selected, setSelected] = useState<Record<string, Choice>>({});
  const [quoted, setQuoted] = useState<Check>();
  const [filter, setFilter] = useState('');
  const [jobWatch, setJobWatch] = useState(false);
  const review = useResource<Review | null>(reviewPath + workspaceQuery, jobWatch ? 1000 : undefined);
  const locked = review.data?.state === 'confirmed' || review.data?.state === 'stale' || blocked(review.data?.job);
  const destinationId = locked ? review.data?.assessment : assessment;
  const lot = useResource<Handover>(path + workspaceQuery + (destinationId ? `&assessment=${destinationId}` : ''));
  const roster = useResource<AssessmentData>(destinationId ? `/assessments/${destinationId}` : undefined);
  const action = useAction();
  const activeJob = review.data?.job;
  const jobId = activeJob?.id;
  const jobState = activeJob?.state;
  const pending = blocked(activeJob);
  const wasSubmitted = review.data?.state === 'submitted';
  const { refresh: refreshLot } = lot;
  useEffect(() => {
    if (!jobState) return;
    setJobWatch(pending);
    if (!pending && wasSubmitted) { refreshLot(); refresh(); }
  }, [jobId, jobState, pending, wasSubmitted, refreshLot, refresh]);

  function update(identifier: string, value?: Choice) {
    const next = { ...selected };
    if (value) next[identifier] = value;
    else delete next[identifier];
    setSelected(next); setQuoted(undefined);
  }
  const destination = roster.data?.assessment.id === destinationId ? roster.data?.roster : undefined;
  const groups = new Set(state.groups.filter(group => group.year === lot.data?.year).map(group => group.id));
  const evaluations = state.assessments.filter(item => groups.has(item.group_id) && (!lot.data?.evaluation.variante
    || item.variant === lot.data.evaluation.variante));
  const confirmed = new Map(review.data?.picks.map(pick => [pick.copy_id, pick]));
  const payload = { workspace, assessment, copies: Object.values(selected) };
  const incomplete = payload.copies.some(pick => !pick.student);
  if (!lot.data) return <Section title="Préparation du lot"><Feedback error={lot.error}/>{!lot.error && <Loading/>}</Section>;
  const body = lot.data;
  const sourceUrl = (source: string) => `${apiRoot}${path}/sources/${encodeURIComponent(source)}/pdf${workspaceQuery}`;
  const chosen = body.copies.filter(item => {
    switch (filter) {
      case '': return true;
      case 'imported': return Boolean(item.copy_id);
      case 'confirmed': return !item.recorded && confirmed.has(item.id);
      case 'exceptions': return item.copy_id ? !item.assigned || item.workflow === 'conditions_pending' || item.workflow === 'assembly_pending'
        : item.state !== 'pret' || item.identity_state === 'a_revoir';
      case 'pending': return !item.recorded && !confirmed.has(item.id);
      default: return item.workflow === filter;
    }
  });
  const hiddenPicks = payload.copies.filter(pick => !chosen.some(item => item.id === pick.copy_id)).length;

  return <Section title={`Lot ${id} · Version ${body.version}`}>
    <div className="form-stack">
      <p>Proposition · {body.group} · {body.year} · {body.evaluation.intitule} {body.evaluation.date}
        {body.evaluation.variante && ` · Variante ${body.evaluation.variante}`}</p>
      <div className="fields">
        <label>Évaluation destinataire<select value={destinationId ?? ''} disabled={locked || action.loading} onChange={event => {
          setAssessment(event.target.value ? Number(event.target.value) : undefined);
          setSelected({}); setQuoted(undefined);
        }}><option value="">Choisir une évaluation de cet espace et de cette année</option>
          {evaluations.map(item => <option key={item.id} value={item.id}>{item.title} · {state.groups.find(g => g.id === item.group_id)?.name} · {item.variant}</option>)}
        </select></label>
        <label>État des copies<select value={filter} onChange={event => setFilter(event.target.value)}>
          <option value="">Toutes les copies</option><option value="pending">À examiner</option>
          <option value="exceptions">Attribution ou préparation à revoir</option><option value="confirmed">Sélection confirmée</option>
          <option value="imported">Importées</option><option value="reading_pending">Lectures à préparer ou à revoir</option>
          <option value="correction_pending">Corrections à terminer</option><option value="return_pending">Retours ou validations à terminer</option>
          <option value="exports_ready">Validées à exporter</option>
        </select></label>
      </div>
      {!evaluations.length && <ButtonLink to="/evaluations/nouvelle">Créer une évaluation dans cet espace</ButtonLink>}
      <details><summary>PDF sources de la remise</summary><ul>{body.sources.map(source => <li key={source.id}>
        <a className="text-link" href={sourceUrl(source.id)} target="_blank" rel="noreferrer">Ouvrir le PDF source {source.id}</a> · {source.pages} page(s)
      </li>)}</ul></details>
      <div className="table-wrap"><table>
        <thead><tr><th>Copie et provenance</th><th>Rapprochement et aménagement</th><th>État et sélection</th></tr></thead>
        <tbody>{chosen.map(item => {
          const pick = selected[item.id];
          const reviewed = confirmed.get(item.id);
          const inRoster = item.identifier_matches.length;
          const pdfUrl = apiRoot + path + `/copies/${encodeURIComponent(item.id)}/pdf` + workspaceQuery;
          const suggested = item.identifier_matches.length === 1 ? item.identifier_matches[0] : undefined;
          return <tr key={item.id}>
            <td><strong>{item.id}</strong> · {item.pages} page(s) · {item.omissions} zone(s) omise(s)
              <div><a className="text-link" href={pdfUrl} target="_blank" rel="noreferrer">Examiner le PDF</a></div>
              <details><summary>Pages et provenance</summary>
                <ol>{item.provenance.map(page => <li key={page.page_derivee}>
                  <a href={`${pdfUrl}#page=${page.page_derivee}`} target="_blank" rel="noreferrer">Feuillet {page.page_derivee}</a>
                  {' · '}<a href={`${sourceUrl(page.source_id)}#page=${page.page_source}`} target="_blank" rel="noreferrer">Source {page.source_id}, page {page.page_source}</a>, zone {page.moitie} · rotation {page.rotation_apres_affichage_horaire_deg}°
                  {' · '}{page.etat_zone.replaceAll('_', ' ')} · recadrage {page.recadrage_pt.join(', ')} pt
                </li>)}</ol>
                {item.excluded.map((zone, index) => <p key={index}>Zone hors copie · <a href={`${sourceUrl(zone.source_id)}#page=${zone.page_source}`}
                  target="_blank" rel="noreferrer">{zone.source_id} page {zone.page_source}</a> · {zone.motif.replaceAll('_', ' ')}</p>)}
                {item.decisions.map((note, index) => <p key={index}>{note}</p>)}
              </details></td>
            <td>{item.proposed ? <p>Identifiant proposé · {item.proposed}</p> : <p>Identité à établir sur la copie</p>}
              <a className="text-link" href={`#/classes?liste=${encodeURIComponent(item.source_list)}`}>
                Liste de référence{item.roster_line ? ` · ligne de données ${item.roster_line}` : ''}</a>
              {item.proposed && destination && <p>{inRoster === 1 ? (suggested?.assigned_copy
                ? 'Cet identifiant a déjà une copie dans l’évaluation.' : 'Identifiant exact retrouvé dans la liste de l’évaluation.')
                : inRoster > 1 ? 'Identifiant ambigu dans la liste de l’évaluation.' : 'Identifiant absent de la liste de l’évaluation.'}</p>}
              <p>{papLabel(item.pap ?? suggested?.pap ?? null)}</p>
              {item.copy_id && <a className="text-link" href={`#/copies/${item.copy_id}/correction`}>Vérifier les conditions de correction</a>}
            </td>
            <td>{item.recorded ? item.copy_id ? <>
              <Tag tone={item.assigned ? 'ready' : 'warn'}>{item.pedagogical_state ?? 'Importée'}</Tag>
              <div><a className="text-link" href={`#/copies/${item.copy_id}/lecture`}>Ouvrir la copie importée</a></div>
            </> : <Tag>Copie retirée</Tag> : item.state !== 'pret' ? <Tag tone="warn">Préparation à revoir</Tag> :
              locked && reviewed ? <><Tag tone="ready">Affectation confirmée</Tag>
                <p>{destination?.find(student => student.id === reviewed.student)?.student_id ?? 'Identité dans la liste figée'}</p></> :
              destination && !locked ? <label className="check"><input type="checkbox" checked={Boolean(pick)}
                disabled={action.loading} onChange={event => update(item.id, event.target.checked
                  ? { copy_id: item.id, student: null, duplicate_reason: '' } : undefined)}/>
                Copie examinée · {item.id}</label> : <Tag>À examiner</Tag>}
              {pick && destination && !locked && <><label>Élève retenu pour {item.id}<select value={pick.student ?? ''}
                disabled={action.loading} onChange={event => update(item.id, { ...pick, student: Number(event.target.value) || null })}>
                <option value="">Affectation à examiner</option>
                {destination.map(student => <option key={student.id} value={student.id}>{student.nom} {student.prenom} · {student.student_id}</option>)}
              </select></label>
              <label>Motif de conservation si doublon<input value={pick.duplicate_reason} maxLength={1000}
                onChange={event => update(item.id, { ...pick, duplicate_reason: event.target.value })}/></label></>}
            </td>
          </tr>;
        })}</tbody>
      </table></div>
      {!chosen.length && <p>Aucune copie ne correspond à cet état.</p>}
      {!!hiddenPicks && <p>{hiddenPicks} copie(s) sélectionnée(s) hors du filtre affiché. Vérifiez la sélection complète dans l’aperçu.</p>}
      {quoted && !locked && <ReviewSummary value={quoted} roster={destination}/>}
      {review.data?.state === 'confirmed' && review.data.summary && <ReviewSummary value={review.data.summary} roster={destination}/>}
      {review.data?.state === 'stale' && <Feedback error="La remise ou la liste d’évaluation a changé. Réexaminez la sélection avant l’import."/>}
      <div className="row">
        {!locked && <button className="primary" type="button"
          disabled={!assessment || !payload.copies.length || incomplete || action.loading}
          onClick={() => void action.run(async () => {
            if (!quoted) setQuoted(await api<Check>(path + '/preview', 'POST', payload));
            else {
              await api<Review>(reviewPath, 'POST', { ...payload, token: quoted.token });
              setQuoted(undefined); setSelected({}); review.refresh(); refresh();
            }
          })}>{quoted ? 'Confirmer les affectations' : 'Vérifier la sélection'}</button>}
        {quoted && !locked && <button type="button" onClick={() => setQuoted(undefined)}>Fermer l’aperçu</button>}
        {review.data?.state === 'confirmed' && <button className="primary" type="button" disabled={action.loading}
          onClick={() => void action.run(async () => {
            if (!review.data) return;
            await api<Job>(`${reviewPath}/${review.data.id}/import` + workspaceQuery, 'POST');
            setJobWatch(true); review.refresh(); refresh();
          })}>Importer la sélection confirmée</button>}
        {review.data && !blocked(activeJob) && activeJob?.state !== 'succeeded' && <button type="button" disabled={action.loading}
          onClick={() => void action.run(async () => {
            const saved = review.data;
            if (!saved) return;
            await api(`${reviewPath}/${saved.id}` + workspaceQuery, 'DELETE');
            setAssessment(saved.assessment);
            const usable = new Set(body.copies.filter(item => !item.recorded && item.state === 'pret').map(item => item.id));
            setSelected(Object.fromEntries(saved.picks.filter(pick => usable.has(pick.copy_id)).map(pick => [pick.copy_id, pick])));
            setQuoted(undefined); review.refresh(); refresh();
          })}>Modifier la sélection</button>}
        <button type="button" onClick={() => { lot.refresh(); review.refresh(); refresh(); }}>Actualiser le lot</button>
        <ButtonLink to="/parametres/taches">Suivre les traitements</ButtonLink>
      </div>
      {activeJob && <div role="status">{activeJob.state === 'succeeded'
        ? `${activeJob.result?.copy_ids?.length ?? 0} copie(s) importée(s)` : taskStates[activeJob.state] ?? activeJob.state}
        {typeof activeJob.error === 'string' && <p>{activeJob.error}</p>}
        {activeJob.state === 'succeeded' && <ul className="plain-list">{activeJob.result?.copy_ids?.map(copyId =>
          <li key={copyId}><a className="text-link" href={`#/copies/${copyId}/lecture`}>Ouvrir la copie {copyId}</a></li>)}</ul>}
      </div>}
      {activeJob && <details><summary>Détails techniques</summary><p>Traitement n° <code>{activeJob.id}</code></p></details>}
      <Feedback {...action}/><Feedback error={review.error || lot.error}/>
    </div>
  </Section>;
}

type Provenance = { lot_id: string; manifest_version: number; derivative_version: number;
  validation: { date_utc?: string; portee?: string }; decisions: { notes?: string[]; omissions?: unknown[] };
  pages: { page_id: number; page_source: number; page_derivee: number; source_id: string; original: number; lot_id: string; position: number | null;
    geometry: { recadrage_pt: number[]; rotation_apres_affichage_horaire_deg: number; moitie: string } }[] };

function ProvenanceContent({ copy, workspace }: { copy: number; workspace: number }) {
  const record = useResource<Provenance>(`/imports/prepared/copies/${copy}/provenance?workspace=${workspace}`);
  if (record.error) return <p>Cette copie ne provient pas d’un lot préparé enregistré, ou sa provenance est indisponible.</p>;
  if (!record.data) return <Loading/>;
  const origin = record.data;
  return <>
    <p>{origin.lot_id} · Manifeste v{origin.manifest_version} · Dérivé v{origin.derivative_version}
      {origin.validation.date_utc && ' · ' + origin.validation.date_utc}</p>
    <ol>{origin.pages.map(page => <li key={page.page_id}>
      {page.position ? `Feuillet ${page.position}` : `Feuillet historique ${page.page_derivee}`}
      {page.lot_id !== origin.lot_id && ` · Lot ${page.lot_id}`} · <a className="text-link"
        href={apiRoot + `/imports/prepared/originals/${page.original}?workspace=${workspace}`}>Source {page.source_id}</a>
      {' · '}page {page.page_source} · zone {page.geometry.moitie} · rotation {page.geometry.rotation_apres_affichage_horaire_deg}°
      {' · '}recadrage {page.geometry.recadrage_pt.join(', ')} pt
    </li>)}</ol>
    {!!origin.decisions.omissions?.length && <p>{origin.decisions.omissions.length} zone(s) déclarée(s) hors de cette copie.</p>}
    {!!origin.decisions.notes?.length && <ul className="plain-list">{origin.decisions.notes.map((item, i) => <li key={i}>{item}</li>)}</ul>}
  </>;
}

export function PreparedProvenance({ copy, workspace }: { copy: number; workspace: number }) {
  const [open, setOpen] = useState(false);
  return <details className="copy-controls" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Provenance du lot préparé</summary>
    {open && <ProvenanceContent copy={copy} workspace={workspace}/>}
  </details>;
}
