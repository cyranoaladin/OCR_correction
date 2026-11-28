import { useEffect, useState } from 'react';
import { ArrowDown, ArrowUp } from 'lucide-react';
import { api, apiRoot } from './api.ts';
import type { AssessmentData, Copy, Page } from './types.ts';
import { Empty, Feedback, Section, Tag, useAction, useResource } from './ui.tsx';

type PageRole = 'answer' | 'continuation' | 'annex' | 'blank';
type Placement = { page_id: number; role: PageRole; printed_number: number | null; note: string };
export type AssemblyPage = Page & Partial<Omit<Placement, 'page_id'>> & { suggested_students?: number[]; file_id?: number };
type Gap = { kind: 'missing_page' | 'missing_back'; label: string; questions: string[] };
type AssemblyCopy = Copy & { pagination_gaps?: Gap[]; pagination_warnings?: string[]; feedback_needs_review?: boolean };
type Conditions = { version: number; expected_variant: string | null; accommodations: { criterion_id: string; instruction: string }[] };
const roles: Record<PageRole, string> = { answer: 'Page de réponse', continuation: 'Continuation', annex: 'Annexe', blank: 'Page blanche' };
type DraftPage = Omit<Placement, 'note'>;
type SplitDraft = {
  draft_id: string;
  version: number;
  file_id: number;
  method: 'count' | 'separators';
  groups: DraftPage[][];
  separators_after: number[];
  stale: boolean;
};

function asPlacement(page: AssemblyPage): Placement {
  return { page_id: page.id, role: page.role ?? 'answer', printed_number: page.printed_number ?? null, note: page.note ?? '' };
}

function pagesOf(copy: Copy, pages: AssemblyPage[]) {
  return (copy.page_ids ?? []).flatMap(id => {
    const page = pages.find(item => item.id === id);
    return page ? [asPlacement(page)] : [];
  });
}

function copyName(copy: Copy, data: AssessmentData) {
  const student = data.roster.find(item => item.id === copy.student_id);
  return student ? `Copie ${copy.id} · ${student.nom} ${student.prenom} · ${student.student_id}` : `Copie ${copy.id} · Attribution à vérifier`;
}

function SplitAssistant({ data, refresh }: { data: AssessmentData; refresh: () => void }) {
  const route = `/assessments/${data.assessment.id}/assembly/draft`;
  const resource = useResource<SplitDraft | null>(route);
  const action = useAction();
  const [saved, setSaved] = useState<SplitDraft | null>(null);
  const [groups, setGroups] = useState<DraftPage[][]>([]);
  const [file, setFile] = useState('');
  const [method, setMethod] = useState<SplitDraft['method']>('count');
  const [count, setCount] = useState('2');
  const [separators, setSeparators] = useState<number[]>([]);
  const [dragged, setDragged] = useState<number>();
  const [reason, setReason] = useState('');
  const allPages = data.pages as AssemblyPage[];
  const pageById = new Map(allPages.map(page => [page.id, page]));
  const pdfs = new Map<number, AssemblyPage[]>();
  for (const page of allPages) {
    if (page.file_id && /\.pdf$/i.test(page.name)) {
      const existing = pdfs.get(page.file_id) ?? [];
      existing.push(page);
      pdfs.set(page.file_id, existing);
    }
  }
  const eligible = [...pdfs].filter(([, pages]) => pages.length > 1 && pages.every(page => !page.copy_id));
  const source = eligible.find(([id]) => id === Number(file))?.[1] ?? [];
  const dirty = !!saved && groups !== saved.groups;
  const duplicate = groups.some(group => group.some(page => pageById.get(page.page_id)?.duplicate));

  function load(draft: SplitDraft | null) {
    setSaved(draft);
    setGroups(draft?.groups ?? []);
    setDragged(undefined);
  }
  useEffect(() => {
    if (resource.data !== undefined) load(resource.data);
  }, [resource.data]);
  function move(pageId: number, target: number, index: number) {
    setGroups(current => {
      const origin = current.findIndex(group => group.some(page => page.page_id === pageId));
      if (origin < 0 || !current[target] || (origin !== target && current[target].length >= 100)) return current;
      const offset = current[origin].findIndex(page => page.page_id === pageId);
      if (origin === target && offset === index) return current;
      const next = current.map(group => [...group]);
      const [page] = next[origin].splice(offset, 1);
      next[target].splice(index, 0, page);
      return next.filter(group => group.length);
    });
  }
  function split(groupIndex: number, index: number) {
    setGroups(current => {
      const group = current[groupIndex];
      return [...current.slice(0, groupIndex), group.slice(0, index + 1), group.slice(index + 1),
        ...current.slice(groupIndex + 1)];
    });
  }
  function merge(index: number) {
    setGroups(current => [...current.slice(0, index), [...current[index], ...current[index + 1]], ...current.slice(index + 2)]);
  }
  function change(pageId: number, fields: Partial<DraftPage>) {
    setGroups(current => current.map(group => group.map(page =>
      page.page_id === pageId ? { ...page, ...fields } : page)));
  }
  async function propose() {
    const options = method === 'count' ? { pages_per_copy: Number(count) } : { separators_after: separators };
    load(await api<SplitDraft>(route, 'POST', { file_id: Number(file), method, ...options }));
  }
  function reload() {
    if (dirty && !window.confirm('Abandonner les modifications locales de ce brouillon ?')) return;
    void action.run(async () => load(await api<SplitDraft | null>(route)), 'Brouillon actualisé.');
  }
  async function cancel() {
    if (!saved || !window.confirm('Annuler ce brouillon de découpage ? Les pages restent disponibles.')) return;
    await api(route, 'DELETE', { draft_id: saved.draft_id, version: saved.version });
    load(null);
    setReason('');
  }
  async function save() {
    if (!saved) return;
    load(await api<SplitDraft>(route, 'PUT', { draft_id: saved.draft_id, version: saved.version, groups }));
  }
  async function confirm() {
    if (!saved) return;
    await api(route + '/confirm', 'POST', { draft_id: saved.draft_id, version: saved.version, duplicate_reason: reason.trim() });
    load(null);
    setReason('');
    refresh();
  }
  if (!eligible.length && !saved && !action.message && !resource.error) return null;
  return <Section title="Découper un PDF de classe">
    <div className="form-stack">
      {!saved && resource.data !== undefined && !!eligible.length && <form className="form-stack" onSubmit={event => {
        event.preventDefault(); void action.run(propose, 'Proposition enregistrée en brouillon.');
      }}>
        <div className="fields">
          <label>PDF à découper<select value={source.length ? file : ''} onChange={event => { setFile(event.target.value); setSeparators([]); }}>
            <option value="">Choisir un PDF</option>
            {eligible.map(([id, pages]) => <option value={id} key={id}>{pages[0].name} · {pages.length} pages</option>)}
          </select></label>
          <label>Méthode de découpage<select value={method} onChange={event => setMethod(event.target.value as SplitDraft['method'])}>
            <option value="count">Par nombre de pages</option><option value="separators">Par séparateurs choisis</option>
          </select></label>
          {method === 'count' && <label>Nombre de pages par copie<input type="number" min={1} max={100} required value={count}
            onChange={event => setCount(event.target.value)}/></label>}
        </div>
        {method === 'separators' && !!source.length && <fieldset>
          <legend>Coupures après les pages choisies</legend>
          <p className="hint">Chaque page choisie reste dans le groupe qui la précède. Vérifiez les feuillets présumés blancs.</p>
          <div className="row">
            {source.slice(0, -1).map(page => <label className="check" key={page.id}>
              <input type="checkbox" aria-label={`Couper après la page ${page.number}`} checked={separators.includes(page.id)}
                onChange={event => setSeparators(event.target.checked ? [...separators, page.id] : separators.filter(id => id !== page.id))}/>
              Page {page.number}{page.blank ? ' · blanche présumée' : ''}
              <a className="text-link" href={`${apiRoot}/pages/${page.id}/image`} target="_blank" rel="noreferrer"
                aria-label={`Voir la page ${page.number} du PDF`}>Voir</a>
            </label>)}
          </div>
        </fieldset>}
        <button type="submit" disabled={!source.length || (method === 'separators' && !separators.length) || action.loading}>Proposer le découpage</button>
      </form>}
      {saved && <>
        <div className="row">
          <Tag tone="warn">{saved.stale ? 'Brouillon périmé' : dirty ? 'Modifications à enregistrer' : 'Brouillon enregistré'}</Tag>
          {!saved.stale && <span>{groups.length} groupe(s) · {groups.reduce((total, group) => total + group.length, 0)} page(s)</span>}
        </div>
        <p className="hint">{saved.stale ? 'Les pages du PDF ont changé ou ont été attribuées. Annulez ce brouillon pour recommencer.'
          : 'Réorganisez les groupes puis enregistrez le brouillon pour le reprendre plus tard. Les copies créées resteront à attribuer et leur pagination à confirmer.'}</p>
        {!saved.stale && groups.map((group, groupIndex) => <fieldset key={groupIndex} disabled={action.loading}
          onDragOver={event => event.preventDefault()} onDrop={event => {
          event.preventDefault(); if (!action.loading && dragged !== undefined) move(dragged, groupIndex, group.length); setDragged(undefined);
        }}>
          <legend>Groupe {groupIndex + 1} · {group.length} page(s)</legend>
          <ol className="order-list">{group.map((entry, index) => {
            const page = pageById.get(entry.page_id);
            const number = page?.number ?? entry.page_id;
            return <li key={entry.page_id} draggable={!action.loading} onDragStart={event => {
              event.dataTransfer.effectAllowed = 'move';
              event.dataTransfer.setData('text/plain', String(entry.page_id)); setDragged(entry.page_id);
            }} onDragEnd={() => setDragged(undefined)} onDragOver={event => event.preventDefault()} onDrop={event => {
              event.preventDefault(); event.stopPropagation();
              if (!action.loading && dragged !== undefined) move(dragged, groupIndex, index); setDragged(undefined);
            }}>
              <div className="row">
                <a className="text-link" href={`${apiRoot}/pages/${entry.page_id}/image`} target="_blank" rel="noreferrer">Page {number}</a>
                {Boolean(page?.blank) && <Tag tone="warn">Blanche présumée</Tag>}
                {saved.separators_after.includes(entry.page_id) && <Tag>Coupure proposée après cette page</Tag>}
                {Boolean(page?.duplicate) && <Tag tone="warn">Doublon possible</Tag>}
              </div>
              <div className="fields">
                <label>Type de page<select aria-label={`Type de la page ${number}`} value={entry.role} onChange={event =>
                  change(entry.page_id, { role: event.target.value as PageRole })}>
                  {Object.entries(roles).map(([value, text]) => <option value={value} key={value}>{text}</option>)}
                </select></label>
                <label>Numéro inscrit<input type="number" min={1} max={500} value={entry.printed_number ?? ''}
                  onChange={event => change(entry.page_id, { printed_number: event.target.value ? Number(event.target.value) : null })}/></label>
                {groups.length > 1 && <label>Déplacer vers un groupe<select aria-label={`Destination de la page ${number}`} value="" onChange={event => {
                  const target = Number(event.target.value);
                  if (event.target.value) move(entry.page_id, target, groups[target].length);
                }}>
                  <option value="">Choisir un groupe</option>
                  {groups.map((other, target) => target !== groupIndex && <option key={target} value={target} disabled={other.length >= 100}>Groupe {target + 1}</option>)}
                </select></label>}
              </div>
              <div className="row">
                <button type="button" className="icon-button" disabled={index === 0 || action.loading} aria-label={`Monter la page ${number}`}
                  onClick={() => move(entry.page_id, groupIndex, index - 1)}><ArrowUp size={15}/></button>
                <button type="button" className="icon-button" disabled={index === group.length - 1 || action.loading} aria-label={`Descendre la page ${number}`}
                  onClick={() => move(entry.page_id, groupIndex, index + 1)}><ArrowDown size={15}/></button>
                {index < group.length - 1 && <button type="button" disabled={action.loading}
                  onClick={() => split(groupIndex, index)}>Couper après la page {number}</button>}
              </div>
            </li>;
          })}</ol>
          {groupIndex + 1 < groups.length && <button type="button" disabled={action.loading || group.length + groups[groupIndex + 1].length > 100}
            onClick={() => merge(groupIndex)}>Fusionner le groupe {groupIndex + 1} avec le suivant</button>}
        </fieldset>)}
        {duplicate && <label>Motif de conservation si pages identiques<input value={reason} maxLength={1000} onChange={event => setReason(event.target.value)}/></label>}
        <div className="row">
          {!saved.stale && <>
            <button type="button" disabled={action.loading || !dirty} onClick={() => void action.run(save, 'Brouillon enregistré.')}>Enregistrer le brouillon</button>
            <button type="button" className="primary" disabled={action.loading || dirty} onClick={() => void action.run(confirm,
              `${groups.length} copie(s) créée(s). Il reste à vérifier leur attribution et leur pagination.`)}>Confirmer et créer les copies</button>
          </>}
          <button type="button" disabled={action.loading} onClick={reload}>Actualiser le brouillon</button>
          <button type="button" disabled={action.loading} onClick={() => void action.run(cancel)}>Annuler le brouillon</button>
        </div>
      </>}
      <Feedback error={resource.error || action.error} message={action.message}/>
    </div>
  </Section>;
}

function RosterConditions({ data, refresh }: { data: AssessmentData; refresh: () => void }) {
  const [student, setStudent] = useState('');
  const [variant, setVariant] = useState('');
  const [criterion, setCriterion] = useState('');
  const [instruction, setInstruction] = useState('');
  const route = `/assessments/${data.assessment.id}/roster/${student}/conditions`;
  const resource = useResource<Conditions>(student ? route : undefined);
  const action = useAction();
  const saved = resource.data;
  useEffect(() => {
    setVariant(saved?.expected_variant ?? '');
    setCriterion('');
    setInstruction('');
  }, [saved, student]);
  useEffect(() => {
    setInstruction(saved?.accommodations.find(rule => rule.criterion_id === criterion)?.instruction ?? '');
  }, [criterion, saved]);
  async function save(remove = false) {
    if (!saved) return;
    let rules = saved.accommodations;
    if (criterion) {
      rules = rules.filter(rule => rule.criterion_id !== criterion);
      if (!remove && instruction.trim()) rules = [...rules, { criterion_id: criterion, instruction: instruction.trim() }];
    }
    await api(route, 'PUT', { version: saved.version, expected_variant: variant.trim() || null, accommodations: rules });
    resource.refresh();
    refresh();
  }
  return <details>
    <summary>Conditions de correction individuelles</summary>
    <div className="form-stack">
      <label>Élève de la liste<select value={student} onChange={e => setStudent(e.target.value)}>
        <option value="">Choisir un élève</option>
        {data.roster.map(item => <option key={item.id} value={item.id}>{item.nom} {item.prenom} · {item.student_id}</option>)}
      </select></label>
      {student && saved && <>
        <label>Variante attendue<input value={variant} onChange={e => setVariant(e.target.value)} placeholder="Variante commune si vide"/></label>
        <label>Critère de la consigne<select value={criterion} onChange={e => setCriterion(e.target.value)}>
          <option value="">Aucune consigne à modifier</option>
          {data.assessment.rubric.map(item => <option key={item.id} value={item.id}>{item.id} · {item.label}</option>)}
        </select></label>
        {criterion && <label>Consigne applicable au critère<textarea value={instruction} maxLength={1000} onChange={e => setInstruction(e.target.value)} rows={2}
          placeholder="Précisez uniquement l’adaptation attendue pour la notation, sans identité ni motif médical."/></label>}
        {!!saved.accommodations.length && <ul>{saved.accommodations.map(rule => <li key={rule.criterion_id}><strong>{rule.criterion_id}</strong> · {rule.instruction}</li>)}</ul>}
        <div className="row"><button type="button" disabled={action.loading || Boolean(criterion && !instruction.trim())}
          onClick={() => void action.run(() => save(), 'Conditions enregistrées.')}>Enregistrer les conditions</button>
          {criterion && saved.accommodations.some(rule => rule.criterion_id === criterion) &&
          <button type="button" disabled={action.loading} onClick={() => void action.run(() => save(true), 'Consigne retirée.')}>Retirer la consigne</button>}</div>
      </>}
      <Feedback error={resource.error || action.error} message={action.message}/>
    </div>
  </details>;
}

export function AssemblyEditor({ data, refresh }: { data: AssessmentData; refresh: () => void }) {
  const [active, setActive] = useState<number>();
  const [draft, setDraft] = useState<Placement[]>([]);
  const [picked, setPicked] = useState<number[]>([]);
  const [target, setTarget] = useState('');
  const [pool, setPool] = useState('');
  const [dragged, setDragged] = useState<number>();
  const [reason, setReason] = useState('');
  const [label, setLabel] = useState('');
  const [kind, setKind] = useState<Gap['kind']>('missing_page');
  const [questions, setQuestions] = useState<string[]>([]);
  const action = useAction();
  const copies: AssemblyCopy[] = data.copies;
  const source = copies.find(item => item.id === active);
  const original = data.pages as AssemblyPage[];
  const knownQuestions = [...new Set(data.assessment.rubric.map(item => item.question))];
  const poolPages = original.filter(page => !page.copy_id);
  const originalsById = new Map(original.map(page => [page.id, page]));
  const possibleDuplicate = draft.some(page => originalsById.get(page.page_id)?.duplicate);
  useEffect(() => {
    setDraft(source ? pagesOf(source, original) : []);
    setPicked([]);
    setTarget('');
    setPool('');
    setReason('');
  // A poll leaves staged edits intact while the same copy version is current.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [source?.id, source?.version]);

  function move(pageId: number, index: number) {
    setDraft(previous => {
      if (index < 0 || index >= previous.length) return previous;
      const next = [...previous];
      const from = next.findIndex(page => page.page_id === pageId);
      if (from < 0) return previous;
      const [page] = next.splice(from, 1);
      next.splice(index, 0, page);
      return next;
    });
  }
  function change(pageId: number, values: Partial<Placement>) {
    setDraft(list => list.map(page => page.page_id === pageId ? { ...page, ...values } : page));
  }
  async function save(transfer: boolean) {
    if (!source) return;
    const to = copies.find(item => item.id === Number(target));
    const moving = transfer ? draft.filter(page => picked.includes(page.page_id)) : [];
    const left = transfer ? draft.filter(page => !picked.includes(page.page_id)) : draft;
    if (transfer && !window.confirm(`Déplacer ${moving.length} page(s) ? Confirmez ensuite la complétude des copies concernées. Les critères touchés devront être revus.`)) return;
    const placements = [{ copy_id: source.id, version: source.version, pages: left },
      ...(transfer ? [to ? { copy_id: to.id, version: to.version, pages: [...pagesOf(to, original), ...moving] } : { pages: moving }] : [])];
    await api(`/assessments/${data.assessment.id}/assembly`, 'POST', { placements, duplicate_reason: reason.trim() });
    refresh();
  }
  async function changeGaps(gaps: Gap[], complete?: boolean) {
    if (!source) return;
    await api(`/copies/${source.id}`, 'PATCH', { version: source.version, pagination_gaps: gaps, ...(complete !== undefined ? { complete } : {}) });
    refresh();
  }
  return <>
    <SplitAssistant key={data.assessment.id} data={data} refresh={refresh}/>
    <Section title="Revoir l’assemblage et la pagination">
    <div className="form-stack">
      {copies.length ? <label>Copie à vérifier<select value={source?.id ?? ''} onChange={e => setActive(Number(e.target.value) || undefined)}>
        <option value="">Choisir une copie</option>
        {copies.map(copy => <option value={copy.id} key={copy.id}>{copyName(copy, data)}</option>)}
      </select></label> : <Empty title="Aucune copie assemblée"/>}
      {source && <>
        <div className="row"><a className="text-link" href={`#/copies/${source.id}/lecture`}>Ouvrir la copie</a>
          <Tag tone={source.complete ? 'ready' : 'warn'}>{source.complete ? 'Pagination confirmée' : 'Pagination à contrôler'}</Tag></div>
        {!!source.pagination_warnings?.length && <ul className="error-list">{source.pagination_warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>}
        {source.feedback_needs_review && <p className="hint">Relisez puis enregistrez l’appréciation depuis la fiche de la copie.</p>}
        <ol className="order-list">{draft.map((entry, index) => {
          const originalPage = originalsById.get(entry.page_id);
          return <li key={entry.page_id} draggable onDragStart={() => setDragged(entry.page_id)} onDragOver={e => e.preventDefault()} onDrop={e => {
            e.preventDefault(); if (dragged !== undefined) move(dragged, index); setDragged(undefined);
          }}>
            <div className="form-stack tight">
              <label className="check"><input type="checkbox" checked={picked.includes(entry.page_id)} onChange={e => setPicked(list =>
                e.target.checked ? [...list, entry.page_id] : list.filter(id => id !== entry.page_id))}/>
                {originalPage?.name} · p. {originalPage?.number}</label>
              <div className="fields">
                <label>Type de page<select value={entry.role} onChange={e => change(entry.page_id, { role: e.target.value as PageRole })}>
                  {Object.entries(roles).map(([value, text]) => <option value={value} key={value}>{text}</option>)}</select></label>
                <label>Numéro inscrit<input type="number" min={1} max={500} value={entry.printed_number ?? ''} onChange={e =>
                  change(entry.page_id, { printed_number: e.target.value ? Number(e.target.value) : null })}/></label>
                <label>Note de pagination<input value={entry.note} maxLength={300} onChange={e => change(entry.page_id, { note: e.target.value })}/></label>
              </div>
            </div>
            <div className="row"><button type="button" className="icon-button" disabled={index === 0} aria-label="Monter dans l’assemblage" onClick={() => move(entry.page_id, index - 1)}><ArrowUp size={15}/></button>
              <button type="button" className="icon-button" disabled={index === draft.length - 1} aria-label="Descendre dans l’assemblage" onClick={() => move(entry.page_id, index + 1)}><ArrowDown size={15}/></button></div>
          </li>;
        })}</ol>
        <div className="row"><label>Page disponible à ajouter<select value={pool} onChange={e => setPool(e.target.value)}>
          <option value="">Choisir une page</option>
          {poolPages.filter(page => !draft.some(entry => entry.page_id === page.id)).map(page =>
            <option value={page.id} key={page.id}>{page.name} · p. {page.number}</option>)}</select></label>
          <button type="button" disabled={!pool} onClick={() => {
            const page = originalsById.get(Number(pool));
            if (page) setDraft(previous => [...previous, asPlacement(page)]);
            setPool('');
          }}>Ajouter à cet assemblage</button></div>
        {possibleDuplicate && <label>Motif de conservation si pages identiques<input value={reason} maxLength={1000} onChange={e => setReason(e.target.value)}/></label>}
        <div className="row"><button type="button" disabled={action.loading}
          onClick={() => void action.run(() => save(false), 'Assemblage enregistré.')}>Enregistrer l’assemblage</button>
          <button type="button" disabled={!picked.length || action.loading} onClick={() => {
            setDraft(list => list.filter(page => !picked.includes(page.page_id))); setPicked([]);
          }}>Libérer la sélection</button>
          <label>Destination de la sélection<select value={target} onChange={e => setTarget(e.target.value)}>
            <option value="">Choisir la destination</option><option value="new">Nouvelle copie à attribuer</option>
            {copies.filter(copy => copy.id !== source.id).map(copy => <option value={copy.id} key={copy.id}>{copyName(copy, data)}</option>)}</select></label>
          <button type="button" disabled={!draft.some(page => picked.includes(page.page_id)) || !target || action.loading}
            onClick={() => void action.run(() => save(true))}>Déplacer les pages sélectionnées</button></div>
        <div className="form-stack">
          <h3>Feuillets signalés</h3>
          {!!source.pagination_gaps?.length && <ul>{source.pagination_gaps.map((gap, index) => <li key={index}>
            {gap.kind === 'missing_back' ? 'Verso absent' : 'Page manquante'} · {gap.label} · {gap.questions.join(', ') || 'Périmètre à déterminer'}
            <button type="button" disabled={action.loading} onClick={() => void action.run(() =>
              changeGaps((source.pagination_gaps ?? []).filter((_, position) => position !== index)), 'Signalement retiré.')}>Retirer le signalement</button>
          </li>)}</ul>}
          <div className="fields">
            <label>Type de signalement<select value={kind} onChange={e => setKind(e.target.value as Gap['kind'])}>
              <option value="missing_page">Page manquante</option><option value="missing_back">Verso absent</option></select></label>
            <label>Feuillet attendu<input value={label} onChange={e => setLabel(e.target.value)} maxLength={250} placeholder="Exemple : page 3"/></label>
            <label>Questions touchées<select multiple value={questions} onChange={e => setQuestions(Array.from(e.target.selectedOptions, item => item.value))}>
              {knownQuestions.map(question => <option key={question}>{question}</option>)}</select></label>
          </div>
          <p className="hint">Sans question sélectionnée, le signalement bloque tous les critères jusqu’à clarification.</p>
          <div className="row"><button type="button" disabled={!label.trim() || action.loading} onClick={() => void action.run(async () => {
            await changeGaps([...(source.pagination_gaps ?? []), { kind, label: label.trim(), questions }]);
            setLabel(''); setQuestions([]);
          }, 'Signalement enregistré.')}>Signaler le feuillet</button>
          <button type="button" disabled={source.complete || !!source.pagination_gaps?.length || !source.page_ids?.length || action.loading}
            onClick={() => void action.run(() => changeGaps([], true), 'Pagination confirmée.')}>Confirmer la complétude</button></div>
        </div>
      </>}
      <Feedback {...action}/>
      <RosterConditions data={data} refresh={refresh}/>
    </div>
    </Section>
  </>;
}
