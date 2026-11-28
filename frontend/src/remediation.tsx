import { useState } from 'react';
import { BookOpen, Plus, Trash2 } from 'lucide-react';
import { api } from './api.ts';
import { Feedback, Loading, Tag, useAction, useResource } from './ui.tsx';
import type { Assessment, Copy } from './types.ts';

type Activity = { id: string; criterion_id: string; title: string; instructions: string; solution: string; validated: boolean };
type Bank = { version: number; activities: Activity[] };

function ActivityEditor({ assessment, initial, refresh }: { assessment: Assessment; initial: Bank; refresh: () => void }) {
  const [bank, setBank] = useState(initial);
  const action = useAction();
  function update(id: string, changes: Partial<Activity>) {
    setBank(data => ({ ...data, activities: data.activities.map(activity => activity.id === id ? { ...activity, ...changes } : activity) }));
  }
  const endpoint = `/assessments/${assessment.id}/remediation`;
  return <form className="form-stack" onSubmit={event => {
    event.preventDefault();
    void action.run(async () => {
      const stored = await api<Bank>(endpoint, 'PUT', bank);
      setBank(stored);
      refresh();
    }, 'Banque d’activités enregistrée.');
  }}>
    <p className="hint">Associez une activité et sa solution à un critère. Relisez les deux avant d’autoriser la proposition de l’activité dans les copies.</p>
    {bank.activities.map((activity, index) => <fieldset className="criterion-edit" key={activity.id} disabled={action.loading}>
      <legend>Activité {index + 1}</legend>
      <div className="fields">
        <label>Titre de l’activité<input required maxLength={180} value={activity.title} onChange={e => update(activity.id, { title: e.target.value, validated: false })}/></label>
        <label>Critère de l’activité<select required aria-label="Critère de l’activité" value={activity.criterion_id} onChange={e => update(activity.id, { criterion_id: e.target.value, validated: false })}>
          <option value="">Choisir un critère</option>{assessment.rubric.map(criterion => <option key={criterion.id} value={criterion.id}>{criterion.id} · {criterion.label}</option>)}
        </select></label>
        <label>Consigne de l’activité<textarea required rows={4} maxLength={3000} value={activity.instructions} onChange={e => update(activity.id, { instructions: e.target.value, validated: false })}/></label>
        <label>Solution de l’activité<textarea required rows={4} maxLength={4000} value={activity.solution} onChange={e => update(activity.id, { solution: e.target.value, validated: false })}/></label>
      </div>
      <div className="row inner">
        <label className="check"><input type="checkbox" checked={activity.validated}
          disabled={!activity.title.trim() || !activity.criterion_id || !activity.instructions.trim() || !activity.solution.trim()}
          onChange={e => update(activity.id, { validated: e.target.checked })}/> Autoriser l’activité après relecture de la consigne et de la solution</label>
        <button className="icon-button danger-text" type="button" aria-label={`Retirer l’activité ${index + 1}`}
          onClick={() => setBank(data => ({ ...data, activities: data.activities.filter(item => item.id !== activity.id) }))}><Trash2 size={16}/></button>
      </div>
    </fieldset>)}
    <div className="row">
      <button type="button" disabled={action.loading || !assessment.rubric.length || bank.activities.length >= 80} onClick={() => setBank(data => ({
        ...data, activities: [...data.activities, { id: crypto.randomUUID(), criterion_id: '', title: '', instructions: '', solution: '', validated: false }],
      }))}><Plus size={16}/> Ajouter une activité</button>
      <button type="submit" className="primary" disabled={action.loading}>Enregistrer la banque d’activités</button>
    </div>
    <Feedback {...action}/>
  </form>;
}
export function RemediationBank({ assessment, refresh }: { assessment: Assessment; refresh: () => void }) {
  const [loaded, setLoaded] = useState(false);
  const resource = useResource<Bank>(loaded ? `/assessments/${assessment.id}/remediation` : undefined);
  return <details className="card optional-panel" onToggle={e => { if (e.currentTarget.open) setLoaded(true); }}>
    <summary><BookOpen size={16}/> Banque d’activités de remédiation</summary>
    {loaded && (resource.data ? <ActivityEditor assessment={assessment} initial={resource.data} refresh={() => { resource.refresh(); refresh(); }}/>
      : resource.error ? <Feedback error={resource.error}/> : <Loading/>)}
  </details>;
}
export function RemediationSuggestions({ copy, feedback }: { copy: Copy; feedback: (value: string) => void }) {
  const resource = useResource<{ activities: Activity[] }>(`/copies/${copy.id}/remediation`);
  if (!resource.data?.activities.length) return null;
  return <details className="issue-panel">
    <summary>Activités de remédiation <Tag>{resource.data.activities.length}</Tag></summary>
    <div className="form-stack tight">{resource.data.activities.map(activity => {
      const text = `${activity.title}\n${activity.instructions}`;
      const added = Boolean(copy.feedback?.includes(text));
      return <div className="proposal" key={activity.id}>
        <h3>{activity.title}</h3>
        <div className="reference-text">{activity.instructions}</div>
        <details><summary>Solution pour l’enseignant</summary><div className="reference-text">{activity.solution}</div></details>
        <button type="button" className="small" disabled={added}
          onClick={() => feedback([copy.feedback?.trim(), text].filter(Boolean).join('\n\n'))}>{added ? 'Ajoutée à l’appréciation' : 'Ajouter à l’appréciation'}</button>
      </div>;
    })}</div>
  </details>;
}
