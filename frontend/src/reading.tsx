import { useId, useState } from 'react';
import { ArrowDown, ArrowUp, Check, Merge, Plus, RotateCcw, ScanLine, Split, Trash2 } from 'lucide-react';
import CodeMirror from '@uiw/react-codemirror';
import { python } from '@codemirror/lang-python';
import katex from 'katex';
import { regionKinds, sortedIssues } from './logic.ts';
import { Empty, Tag } from './ui.tsx';
import type { Copy, Criterion, Region } from './types.ts';

const pythonHighlight = [python()];
const readingSignals: Record<string, string> = {
  low_resolution: 'Résolution faible', almost_blank: 'Surface presque blanche', omitted_region: 'Zone omise dans la lecture proposée',
  read_divergence: 'Lectures divergentes', critical_symbol: 'Symbole déterminant à vérifier',
  structure: 'Structure ou continuation à vérifier', reported_doubt: 'Doute signalé',
  pedagogical_impact: 'Impact pédagogique indiqué',
  numeric_inconsistency: 'Égalité numérique incohérente. Vérifiez ce qui figure sur le scan.',
};

function MathPreview({ tex }: { tex: string }) {
  if (!tex.trim()) return null;
  if (tex.length > 2000) return <div role="status" className="hint">Présentation LaTeX trop longue pour l’aperçu.</div>;
  try {
    return <div className="math-preview" dangerouslySetInnerHTML={{ __html: katex.renderToString(tex, { throwOnError: true, trust: false, maxExpand: 100, maxSize: 8, output: 'htmlAndMathml' }) }}/>;
  } catch {
    return <div role="status" className="hint">Vérifiez la syntaxe LaTeX.</div>;
  }
}
export function Reading({ regions, selected, choose, update, add, undo, canUndo, change, questions, criteria, draw, onReposition, merge,
  acceptedBySample, confirmIndividually }: {
  regions: Region[]; selected?: Region; choose: (region: Region) => void; update: (region: Region) => void; add: () => void;
  undo: () => void; canUndo: boolean; change: (items: Region[]) => void; questions: string[]; criteria: Criterion[]; draw: boolean; onReposition: () => void;
  merge: (regions: Region[], source: string, target: string) => void;
  acceptedBySample?: Copy['reading_acceptances']; confirmIndividually: (region: Region) => void;
}) {
  const issues = sortedIssues(regions);
  const retainedAlerts = regions.filter(region => region.validated && !region.contradiction &&
    region.doubt_signals?.some(signal => signal === 'omitted_region' || signal === 'numeric_inconsistency'));
  const kindId = useId();
  const [resolution, setResolution] = useState('');
  const index = regions.findIndex(item => item.id === selected?.id);
  const following = index >= 0 ? regions[index + 1] : undefined;
  const sampled = selected?.validated && acceptedBySample?.[selected.id];
  const canMerge = selected && following && selected.page_id === following.page_id
    && selected.question === following.question && selected.crossed_out === following.crossed_out
    && selected.margin === following.margin && !selected.contradiction && !following.contradiction
    && !selected.unreadable && !following.unreadable && !following.continuation && !following.arrow_to
    && selected.draft === following.draft && selected.checked_box === following.checked_box
    && JSON.stringify([...(selected.criterion_ids ?? [])].sort()) === JSON.stringify([...(following.criterion_ids ?? [])].sort());
  function move(offset: number) {
    const next = [...regions];
    [next[index], next[index + offset]] = [next[index + offset], next[index]];
    change(next);
  }
  return <div className="studio-pane reading-pane">
    <div className="pane-title"><h2>Transcription</h2><div className="row">
      <button type="button" className="icon-button" aria-label="Annuler la dernière retouche" title="Annuler la dernière retouche" disabled={!canUndo} onClick={undo}><RotateCcw size={17}/></button>
      <button type="button" className={draw ? 'small active-button' : 'small'} onClick={add}><Plus size={16}/>{draw ? 'Annuler le tracé' : 'Ajouter une région'}</button>
    </div></div>
    {issues.length > 0 && <details className="issue-panel" open>
      <summary><strong>Incertitudes à revoir</strong><Tag tone="warn">{issues.length}</Tag></summary>
      <ul>{issues.map(issue => <li key={issue.id}><button type="button" className="issue-item" onClick={() => choose(issue)}>{issue.question || 'Sans question'} · {issue.issue}</button></li>)}</ul>
    </details>}
    {retainedAlerts.length > 0 && <details className="issue-panel" open>
      <summary><strong>Signaux sur des lectures vérifiées</strong><Tag tone="warn">{retainedAlerts.length}</Tag></summary>
      <ul>{retainedAlerts.map(region => <li key={region.id}><button type="button" className="issue-item" onClick={() => choose(region)}>
        {region.question || 'Sans question'} · {region.doubt_signals?.filter(signal => signal === 'omitted_region' || signal === 'numeric_inconsistency')
          .map(signal => readingSignals[signal]).join(' · ')}
      </button></li>)}</ul>
    </details>}
    {regions.length ? <div className="region-tabs" aria-label="Régions de la copie">
      {regions.map((item, offset) => <button type="button" className="small" key={item.id} aria-pressed={selected?.id === item.id} onClick={() => choose(item)}>
        {item.question || `Région ${offset + 1}`}{item.validated ? acceptedBySample?.[item.id]
          ? <span aria-label="Acceptée après échantillonnage">≈</span> : <Check size={14}/>
          : item.issue ? <span aria-label="Incertitude">!</span> : null}
      </button>)}
    </div> : <Empty title="Aucune région transcrite" description="Délimitez une région sur le scan pour commencer."/>}
    {selected && <div className="form-stack">
      <div className="row region-operations">
        <Tag tone={selected.validated && !selected.contradiction && !sampled ? 'ready' : 'warn'}>{selected.contradiction ? 'Lecture contestée'
          : selected.unreadable ? 'Passage illisible' : sampled ? 'Acceptée après échantillonnage'
          : selected.validated ? 'Lecture validée' : 'Lecture à vérifier'}</Tag>
        <button type="button" className="icon-button" title="Déplacer la région" aria-label="Redélimiter la région" onClick={onReposition}><ScanLine size={16}/></button>
        <button type="button" className="icon-button" aria-label="Monter la région" disabled={index <= 0} onClick={() => move(-1)}><ArrowUp size={16}/></button>
        <button type="button" className="icon-button" aria-label="Descendre la région" disabled={index >= regions.length - 1} onClick={() => move(1)}><ArrowDown size={16}/></button>
        <button type="button" className="icon-button" aria-label="Fusionner avec la région suivante"
          title="Fusionner deux régions consécutives de même page, question, critères et marques" disabled={!canMerge} onClick={() => {
            if (!following || !canMerge) return;
            const [x, y, width, height] = selected.box;
            const [nextX, nextY, nextWidth, nextHeight] = following.box;
            const left = Math.min(x, nextX);
            const top = Math.min(y, nextY);
            const combined: Region = { ...selected, kind: selected.kind === following.kind ? selected.kind : 'mixed',
              box: [left, top, Math.max(x + width, nextX + nextWidth) - left, Math.max(y + height, nextY + nextHeight) - top],
              text: [selected.text, following.text].filter(Boolean).join('\n'), validated: false,
              issue: 'Deux régions fusionnées, lecture à revoir', impact: Math.max(1, selected.impact ?? 0, following.impact ?? 0),
              presentation: '', presentation_disputed: false, alternatives: [],
              arrow_to: selected.arrow_to === following.id ? null : selected.arrow_to,
              continuation: selected.continuation === following.id ? null : selected.continuation, variant_id: null };
            const joined = regions.filter(item => item.id !== following.id).map(item => {
              if (item.id === selected.id) return combined;
              const continuation = item.continuation === following.id ? combined.id : item.continuation;
              const arrowTo = item.arrow_to === following.id ? combined.id : item.arrow_to;
              return continuation !== item.continuation || arrowTo !== item.arrow_to
                ? { ...item, continuation, arrow_to: arrowTo, validated: false } : item;
            });
            merge(joined, following.id, combined.id);
            choose(combined);
          }}><Merge size={16}/></button>
        <button type="button" className="icon-button" aria-label="Scinder la région" disabled={selected.box[3] < .02} onClick={() => {
          const [x,y,w,h] = selected.box;
          const end = selected.text.indexOf('\n', Math.floor(selected.text.length / 2));
          const split = end < 0 ? Math.floor(selected.text.length / 2) : end;
          const newId = crypto.randomUUID();
          const first: Region = { ...selected, text: selected.text.slice(0, split), box: [x, y, w, h / 2], validated: false };
          const second: Region = { ...selected, id: newId, text: selected.text.slice(split + (end < 0 ? 0 : 1)), box: [x, y + h / 2, w, h / 2], validated: false };
          change([...regions.slice(0, index), first, second, ...regions.slice(index + 1)]); choose(second);
        }}><Split size={16}/></button>
        <button type="button" className="icon-button danger-text" aria-label="Supprimer la région" onClick={() => {
          if (window.confirm('Supprimer cette région de la version courante ?')) change(regions.filter(item => item.id !== selected.id)
            .map(item => ({ ...item, continuation: item.continuation === selected.id ? null : item.continuation,
              arrow_to: item.arrow_to === selected.id ? null : item.arrow_to })));
        }}><Trash2 size={16}/></button>
      </div>
      <div className="fields">
        <div className="form-field">
          <label htmlFor={kindId}>Type</label>
          <select id={kindId} value={selected.kind} onChange={e => update({ ...selected, kind: e.target.value, validated: false })}>
            {regionKinds.map(kind => <option key={kind.value} value={kind.value}>{kind.label}</option>)}
          </select>
        </div>
        <label>Question<input list="reading-questions" value={selected.question} onChange={e => update({ ...selected, question: e.target.value, criterion_ids: [], continuation: null, validated: false })}/>
          <datalist id="reading-questions">{questions.map(q => <option key={q} value={q}/>)}</datalist></label>
      </div>
      <details><summary>Rattachement et marques du manuscrit</summary>
        <div className="form-stack tight">
          <label className="check"><input type="checkbox" checked={selected.crossed_out ?? false} onChange={e => update({ ...selected, crossed_out: e.target.checked, validated: false })}/> Passage barré</label>
          <label className="check"><input type="checkbox" checked={selected.margin ?? false} onChange={e => update({ ...selected, margin: e.target.checked, validated: false })}/> Ajout en marge</label>
          <label className="check"><input type="checkbox" checked={selected.draft ?? false} onChange={e => update({ ...selected, draft: e.target.checked, validated: false })}/> Brouillon repéré</label>
          <label className="check"><input type="checkbox" checked={selected.checked_box ?? false} onChange={e => update({ ...selected, checked_box: e.target.checked, validated: false })}/> Case cochée visible</label>
          <label>Flèche vers une autre région<select value={selected.arrow_to ?? ''} onChange={e => update({ ...selected, arrow_to: e.target.value || null, validated: false })}>
            <option value="">Aucune région reliée par une flèche</option>
            {regions.filter(item => item.id !== selected.id).map(item =>
              <option key={item.id} value={item.id}>{item.question || 'Région'} · {item.text.slice(0, 35) || item.id}</option>)}
          </select></label>
          <label>Continuation de la région<select value={selected.continuation ?? ''} onChange={e => update({ ...selected, continuation: e.target.value || null, continued: Boolean(e.target.value), validated: false })}>
            <option value="">Aucune région reliée</option>
            {regions.filter(item => item.id !== selected.id && (!item.question || !selected.question || item.question === selected.question)).map(item =>
              <option key={item.id} value={item.id}>{item.question || 'Région'} · {item.text.slice(0, 35) || item.id}</option>)}
          </select></label>
          <fieldset><legend>Critères concernés</legend>
            <p className="hint">Sans sélection, la région concerne tous les critères de sa question.</p>
            {criteria.filter(item => !selected.question || item.question === selected.question).map(item =>
              <label className="check" key={item.id}><input type="checkbox" checked={selected.criterion_ids?.includes(item.id) ?? false} onChange={e => {
                const old = selected.criterion_ids ?? [];
                update({ ...selected, criterion_ids: e.target.checked ? [...old, item.id] : old.filter(id => id !== item.id), validated: false });
              }}/>{item.id} · {item.label}</label>)}
          </fieldset>
        </div>
      </details>
      {selected.kind === 'code' ?
        <label>Code observé<CodeMirror value={selected.text} minHeight="9rem" extensions={pythonHighlight} aria-label="Code observé" onChange={value => update({ ...selected, text: value, validated: false })}/></label> :
        <label>Transcription littérale<textarea rows={7} value={selected.text} onChange={e => update({ ...selected, text: e.target.value, validated: false })} spellCheck={false}/></label>}
      {selected.kind === 'formula' && <>
        <label>Présentation LaTeX<input className="mono" placeholder="\\frac{1}{x^2}" value={selected.presentation ?? ''} onChange={e => update({ ...selected, presentation: e.target.value, presentation_disputed: false })}/></label>
        {!!selected.presentation?.trim() && <div className="form-stack tight">
          <label className="check"><input type="checkbox" checked={selected.presentation_disputed ?? false}
            onChange={e => update({ ...selected, presentation_disputed: e.target.checked })}/> Signaler une présentation discordante</label>
          {selected.presentation_disputed
            ? <p className="hint" role="status">Présentation signalée. La correction utilise la transcription littérale validée.</p>
            : <MathPreview tex={selected.presentation}/>}
        </div>}
      </>}
      {!!selected.alternatives?.length && <div className="form-stack tight"><strong>Lectures alternatives</strong>{selected.alternatives.map((alternative, offset) => <button type="button" key={offset} onClick={() => update({ ...selected, text: alternative, validated: false })}>{alternative}</button>)}</div>}
      <div className="fields"><label>Doute de lecture<input value={selected.issue ?? ''} onChange={e => update({ ...selected, issue: e.target.value || null, validated: false })}/></label>
        <label>Impact<select value={selected.impact ?? 0} onChange={e => update({ ...selected, impact: Number(e.target.value), validated: false })}>
          <option value={0}>Sans effet sur les points</option><option value={1}>Contexte à préciser</option><option value={2}>Fragment absent</option>
          <option value={3}>Structure du code</option><option value={4}>Symbole déterminant</option><option value={5}>Identité ou page</option>
        </select></label>
      </div>
      {!!selected.doubt_signals?.length && <ul className="plain-list" aria-label="Indices de doute">
        {selected.doubt_signals.map(signal => <li key={signal}>{readingSignals[signal] ?? signal}</li>)}
      </ul>}
      {selected.contradiction && <label>Motif d’arbitrage de la contradiction<textarea rows={2} value={resolution} onChange={e => setResolution(e.target.value)}/></label>}
      <div className="row">{sampled ? <button type="button" className="primary" onClick={() => confirmIndividually(selected)}>
        <Check size={17}/> Confirmer individuellement</button> : <button type="button" className="primary"
        disabled={Boolean(selected.unreadable) || (selected.contradiction ? !resolution.trim() : selected.validated || !selected.text.trim() && !['figure', 'table', 'graph'].includes(selected.kind))}
        onClick={() => {
          update({ ...selected, validated: true, ...(selected.contradiction ? { contradiction: false, resolution: resolution.trim() } : {}) });
          setResolution('');
        }}><Check size={17}/> {selected.contradiction ? 'Confirmer la lecture' : 'Valider la lecture'}</button>}
        {selected.unreadable ? <button type="button" onClick={() => update({ ...selected, unreadable: false, validated: false, issue: 'Lecture à vérifier après réouverture' })}>Reprendre la lecture</button>
          : <button type="button" onClick={() => update({ ...selected, unreadable: true, issue: 'Passage illisible', impact: 4, validated: false })}>Déclarer illisible</button>}</div>
    </div>}
  </div>;
}
