import { ArrowDown, ArrowUp, FileUp, Layers3, RotateCw, Trash2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { api, apiRoot, errorText, fileForm, goto } from './api.ts';
import { AssemblyEditor, type AssemblyPage } from './assembly.tsx';
import { attendance, copyStatus, grade, regionKinds, sortedIssues } from './logic.ts';
import type { AssessmentData, Copy, Job } from './types.ts';
import { Empty, Feedback, ListLink, Section, Tag, useAction } from './ui.tsx';

export function Copies({ data, refresh }: { data: AssessmentData; refresh: () => void }) {
  const action = useAction();
  const upload = useAction();
  const [selected, setSelected] = useState<number[]>([]);
  const [student, setStudent] = useState('');
  const [complete, setComplete] = useState(false);
  const [duplicateReason, setDuplicateReason] = useState('');
  const [jobId, setJobId] = useState<number | string>();
  const [job, setJob] = useState<Job>();
  const [fileErrors, setFileErrors] = useState<string[]>([]);
  const [dragged, setDragged] = useState<number>();
  const [batchCount, setBatchCount] = useState(2);
  const assigned = new Set(data.copies.flatMap(c => c.page_ids ?? c.pages?.map(p => p.id) ?? []));
  const available = (data.pages as AssemblyPage[]).filter(p => !assigned.has(p.id) && !p.assigned && !p.copy_id);
  const pageById = (id: number) => available.find(p => p.id === id);
  const candidates = [...new Set(selected.flatMap(id => pageById(id)?.suggested_students ?? []))].flatMap(id => {
    const item = data.roster.find(student => student.id === id);
    return item ? [item] : [];
  });
  useEffect(() => {
    if (jobId === undefined) return;
    let active = true;
    const check = async () => {
      try {
        const result = await api<Job>(`/jobs/${jobId}`);
        if (!active) return;
        setJob(result);
        if (['failed', 'succeeded', 'awaiting_review', 'cancelled'].includes(result.state)) {
          setJobId(undefined); refresh();
        }
      } catch (problem) {
        if (active) { upload.setError(errorText(problem)); setJobId(undefined); }
      }
    };
    void check();
    const timer = setInterval(check, 1000);
    return () => { active = false; clearInterval(timer); };
  // The polling closure only reloads the currently mounted assessment.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId]);

  function reorder(id: number, destination: number) {
    setSelected(list => {
      const from = list.indexOf(id);
      if (from < 0 || destination < 0 || destination >= list.length) return list;
      const result = [...list]; result.splice(from, 1); result.splice(destination, 0, id); return result;
    });
  }
  async function assemble() {
    const copy = await api<Copy>(`/assessments/${data.assessment.id}/copies`, 'POST', { student_id: student ? Number(student) : null, page_ids: selected, complete, duplicate_reason: duplicateReason.trim() });
    setSelected([]); setDuplicateReason(''); refresh();
    goto(`/copies/${copy.id}/lecture`);
  }
  return <>
    <Section title="Importer des scans" actions={<Tag>{available.length} page(s) à assembler</Tag>}>
      <div className="form-stack">
        <p className="hint">PDF multipage, images PNG et JPEG, ou archive ZIP. L’original est conservé.</p>
        <label className="file-picker"><FileUp size={20}/> Choisir un ou plusieurs fichiers<input aria-label="Scans des copies" type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.zip" disabled={upload.loading || jobId !== undefined} onChange={event => {
          const files = Array.from(event.currentTarget.files ?? []);
          event.currentTarget.value = '';
          if (!files.length) return;
          void upload.run(async () => {
            const errors = [];
            for (const file of files) {
              try {
                const job = await api<Job | { job: Job }>(`/assessments/${data.assessment.id}/upload`, 'POST', fileForm(file));
                const queued = 'job' in job ? job.job : job;
                setJob(queued); setJobId(queued.id);
              } catch (error) { errors.push(`${file.name} — ${errorText(error)}`); }
            }
            setFileErrors(errors); refresh();
          }, 'Demandes d’import enregistrées. Les traitements apparaissent dans la file.');
        }}/></label>
        <Feedback error={upload.error || job?.error || undefined} message={upload.message}/>
        {!!fileErrors.length && <ul className="error-list">{fileErrors.map((error, index) => <li key={index}>{error}</li>)}</ul>}
        {job && <div className="row"><Tag tone={job.state === 'succeeded' ? 'ready' : 'warn'}>{job.state === 'succeeded' ? 'Préparation terminée' : 'Traitement ' + job.state}</Tag><a className="text-link" href="#/parametres/taches">Voir la file de tâches</a></div>}
      </div>
    </Section>
    <div className="two-columns start">
      <Section title="Pages disponibles">
        {available.length ? <div className="page-grid">
          {available.map(page => <div className={'page-tile' + (selected.includes(page.id) ? ' selected' : '')} key={page.id}>
            <button type="button" aria-pressed={selected.includes(page.id)} onClick={() => setSelected(list => list.includes(page.id) ? list.filter(id => id !== page.id) : [...list, page.id])}>
              <img loading="lazy" src={`${apiRoot}/pages/${page.id}/image?thumbnail=true`} alt={`Aperçu page ${page.number}`} style={{ transform: `rotate(${page.rotation || 0}deg)` }}/>
              <span>{page.name} · p. {page.number}</span>
            </button>
            <div className="tile-status">
              <small>{page.width} × {page.height} px · {page.width === page.height ? 'Carré' : page.width > page.height ? 'Paysage' : 'Portrait'}
                {Boolean(page.source_rotation) && ` · rotation source ${page.source_rotation}°`}</small>
              {typeof page.source_bytes === 'number' && <div><small>Fichier source {page.source_bytes.toLocaleString('fr-FR')} octets</small></div>}
              {typeof page.dark_fraction === 'number' && <div><small>Surface sombre {page.dark_fraction.toLocaleString('fr-FR', {
                style: 'percent', maximumFractionDigits: 2,
              })}</small></div>}
            </div>
            <div className="row tile-status">
              <button type="button" className="icon-button" title="Tourner la page" aria-label={`Tourner la page ${page.number}`} onClick={() => void action.run(async () => {
                await api(`/pages/${page.id}`, 'PATCH', { rotation: ((page.rotation ?? 0) + 90) % 360, expected_rotation: page.rotation ?? 0 }); refresh();
              })}><RotateCw size={15}/></button>
              {Boolean(page.blank) && <Tag tone="warn">Blanche présumée</Tag>}{Boolean(page.duplicate) && <Tag tone="warn">Doublon possible</Tag>}
            </div>
          </div>)}
        </div> : <Empty title="Aucune page à assembler" description="Les pages deviennent disponibles après la préparation des fichiers."/>}
        {!!available.length && <div className="row inner"><label className="inline-field">Pages à sélectionner<input type="number" min={1} max={available.length} value={batchCount} onChange={e => setBatchCount(Number(e.target.value))}/></label>
          <button type="button" disabled={!batchCount} onClick={() => setSelected(available.slice(0, batchCount).map(page => page.id))}>Choisir les premières pages</button></div>}
      </Section>
      <Section title="Assembler et attribuer">
        <form className="form-stack" onSubmit={e => { e.preventDefault(); void action.run(assemble); }}>
          {selected.length ? <ol className="order-list">{selected.map((id, index) => {
            const page = pageById(id);
            return <li key={id} draggable onDragStart={() => setDragged(id)} onDragOver={e => e.preventDefault()} onDrop={e => {
              e.preventDefault(); if (dragged !== undefined) reorder(dragged, index); setDragged(undefined);
            }}><span>{page?.name} · p. {page?.number}</span><div className="row">
              <button type="button" className="icon-button" disabled={index === 0} aria-label="Monter la page" onClick={() => reorder(id, index - 1)}><ArrowUp size={15}/></button>
              <button type="button" className="icon-button" disabled={index === selected.length - 1} aria-label="Descendre la page" onClick={() => reorder(id, index + 1)}><ArrowDown size={15}/></button>
              <button type="button" className="icon-button" aria-label="Retirer la page" onClick={() => setSelected(list => list.filter(item => item !== id))}><Trash2 size={15}/></button>
            </div></li>;
          })}</ol> : <p className="hint">Sélectionnez les pages dans l’ordre de la copie. Vous pouvez ensuite les déplacer.</p>}
          {candidates.length === 1 && <div className="row"><span>Nom ou identifiant repéré dans les fichiers : {candidates[0].nom} {candidates[0].prenom} · {candidates[0].student_id}</span>
            <button type="button" onClick={() => setStudent(String(candidates[0].id))}>Choisir cet élève</button></div>}
          {candidates.length > 1 && <p className="hint">Plusieurs identités correspondent aux fichiers sélectionnés. Contrôlez les pages avant l’attribution.</p>}
          {selected.some(id => pageById(id)?.duplicate) && <label>Motif de conservation si pages identiques<input value={duplicateReason}
            onChange={e => setDuplicateReason(e.target.value)} maxLength={1000}/></label>}
          <label>Élève<select value={student} onChange={e => setStudent(e.target.value)}><option value="">Attribution à vérifier</option>{data.roster.map(s => <option key={s.id} value={s.id}>{s.nom} {s.prenom} · {s.student_id}</option>)}</select></label>
          <label className="check"><input type="checkbox" checked={complete} onChange={e => setComplete(e.target.checked)}/> Toutes les pages attendues sont présentes</label>
          <button className="primary" disabled={action.loading || !selected.length}><Layers3 size={17}/> Assembler la copie</button>
          <Feedback {...action}/>
        </form>
      </Section>
    </div>
    <AssemblyEditor data={data} refresh={refresh}/>
    <CopyList data={data} mode="lecture"/>
  </>;
}

export function CopyList({ data, mode }: { data: AssessmentData; mode: string }) {
  const [pseudonym, setPseudonym] = useState(false);
  const [filter, setFilter] = useState(false);
  const [question, setQuestion] = useState('');
  const [kind, setKind] = useState('');
  const [issue, setIssue] = useState('');
  const [copyId, setCopyId] = useState('');
  const questions = [...new Set(data.assessment.rubric.map(item => item.question))];
  const reasons = [...new Set(data.copies.flatMap(copy => sortedIssues(copy.regions).flatMap(region => region.issue ? [region.issue] : [])))].sort();
  const matches = (copy: Copy) => sortedIssues(copy.regions.filter(region =>
    (!question || region.question === question) && (!kind || region.kind === kind) && (!issue || region.issue === issue)));
  const copies = data.copies.filter(copy => (!copyId || copyId === String(copy.id))
    && (!(question || kind || issue) || matches(copy).length > 0)
    && (!filter || (mode === 'lecture' ? copy.regions.some(region => !region.validated || region.contradiction)
      || !copy.regions.length : !copy.finalized)));
  const sorted = [...copies].sort((a, b) => (matches(b)[0]?.impact ?? 0) - (matches(a)[0]?.impact ?? 0));
  const query = new URLSearchParams({ ...(question ? { question } : {}), ...(pseudonym ? { pseudonyme: '1' } : {}) });
  return <Section title={mode === 'lecture' ? 'Copies à lire' : mode === 'validation' ? 'Résultats des copies' : 'Correction par copie'} actions={<div className="row">
    <label className="check"><input checked={pseudonym} onChange={e => setPseudonym(e.target.checked)} type="checkbox"/> Pseudonymes</label>
    <label className="check"><input checked={filter} onChange={e => setFilter(e.target.checked)} type="checkbox"/> À traiter</label>
  </div>}>
    {mode === 'lecture' && <div className="fields">
      <label>Filtrer les lectures par copie<select value={copyId} onChange={e => setCopyId(e.target.value)}><option value="">Toutes</option>
        {data.copies.map(copy => <option key={copy.id} value={copy.id}>Copie {copy.id}</option>)}</select></label>
      <label>Filtrer les doutes par question<select value={question} onChange={e => setQuestion(e.target.value)}><option value="">Toutes</option>
        {questions.map(item => <option key={item}>{item}</option>)}</select></label>
      <label>Filtrer les doutes par type de région<select value={kind} onChange={e => setKind(e.target.value)}><option value="">Tous</option>
        {regionKinds.map(item => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label>
      <label>Filtrer les doutes par motif<select value={issue} onChange={e => setIssue(e.target.value)}><option value="">Tous</option>
        {reasons.map(reason => <option key={reason}>{reason}</option>)}</select></label>
    </div>}
    {sorted.length ? sorted.map(copy => {
      const student = data.roster.find(s => s.id === copy.student_id);
      const errors = matches(copy).length;
      const score = grade(copy.score);
      return <ListLink key={copy.id} to={`/copies/${copy.id}/${mode}${query.size ? '?' + query : ''}`} details={<>
        {errors > 0 && <Tag tone="warn">{errors} incertitude{errors !== 1 ? 's' : ''}</Tag>}
        {copy.finalized && score !== null && <strong>{score} / 20</strong>}
        <Tag tone={copy.finalized ? 'ready' : ''}>{copyStatus(copy)}</Tag>
      </>}>
        <span className="list-title">{pseudonym || !student ? copy.pseudonym ?? `Copie ${copy.id}` : `${student.nom} ${student.prenom}`}</span>
        <span className="list-subtitle">{(copy.page_ids ?? copy.pages ?? []).length} page(s)</span>
      </ListLink>;
    }) : <Empty title={filter || question || kind || issue || copyId ? 'Aucune copie à traiter ici' : 'Aucune copie assemblée'}/>}
  </Section>;
}

export function PresenceRoster({ data, refresh }: { data: AssessmentData; refresh: () => void }) {
  const action = useAction();
  if (!data.roster.length) return null;
  return <Section title="Présences et copies attendues">
    <Feedback {...action}/>
    <div className="table-wrap"><table><thead><tr><th>Élève</th><th>Identifiant</th><th>Présence</th></tr></thead><tbody>
      {data.roster.map(student => <tr key={student.id}>
        <td>{student.nom} {student.prenom}</td><td><code>{student.student_id}</code></td>
        <td><select aria-label={`Présence de ${student.prenom} ${student.nom}, ${student.student_id}`} disabled={action.loading} value={student.attendance ?? 'not_imported'}
          onChange={event => {
            const value = event.target.value;
            void action.run(async () => {
              await api(`/assessments/${data.assessment.id}/roster/${student.id}`, 'PUT', { attendance: value, version: student.condition_version }); refresh();
            }, 'Présence enregistrée.');
          }}>{attendance.map(item => <option key={item.value} value={item.value}>{item.label}</option>)}</select></td>
      </tr>)}
    </tbody></table></div>
  </Section>;
}

