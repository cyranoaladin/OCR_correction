import { useState } from 'react';
import { api, ApiError } from './api.ts';
import { Feedback, Tag, useAction, useResource } from './ui.tsx';
import type { Copy, Region } from './types.ts';

const base = '/reading-qualifications';
const contents: Record<string, string> = { text: 'Texte', formula: 'Formule', code: 'Code', table: 'Tableau',
  graph: 'Graphique', figure: 'Figure', mixed: 'Contenu mixte' };
const states: Record<string, string> = { synthetic: 'Preuve fictive', stale: 'Périmée', qualified: 'Attestée',
  active: 'Active', disabled: 'Désactivée', superseded: 'Remplacée' };
const changedLabels: Record<string, string> = { account: 'compte', schema: 'schéma de lecture', prompt: 'consignes',
  preprocessing: 'prétraitement', rubric: 'barème et références', profile: 'profil',
  assessment_version: 'version des références', connection_revision: 'révision de la connexion' };

type Qualification = { id: number; content: string; provider: string; model: string; reported_model: string; reference: string; results: string;
  state: string; changed: string[]; held_out_count: number; created_at: string; author: string };
type Policy = { id: number; qualification_id: number; sample_percent: number; state: string; created_at: string; changes: string[] };
type Status = { profile: string; records: Qualification[]; policies: Policy[] };
type Preview = { token: string; version: number; policy_id: number; eligible: string[]; sample: string[]; remaining: string[]; ready: boolean };

export function ReadingPolicies({ workspace, copy, assessmentId, version, persist, refresh, choose }: {
  workspace: number; copy: Copy; assessmentId: number; version: () => number; persist: () => Promise<boolean>;
  refresh: () => Promise<void>; choose: (region: Region) => void;
}) {
  const [open, setOpen] = useState(false);
  const query = '?workspace=' + workspace;
  const resource = useResource<Status>(open ? base + query + '&assessment_id=' + assessmentId : undefined);
  const action = useAction();
  const [selected, select] = useState(0);
  const [samplePercent, setSamplePercent] = useState(20);
  const [preview, setPreview] = useState<Preview>();
  const status = resource.data;
  const active = status?.policies.filter(policy => policy.state === 'active') ?? [];
  const current = preview?.version === copy.version && preview.policy_id === selected ? preview : undefined;
  const scope = base + '/copies/' + copy.id;
  const recordFor = (id: number) => status?.records.find(row => row.id === id);
  const describe = (record: Qualification | undefined) => record
    ? `${contents[record.content]} · ${record.provider} · ${record.model}` : '';
  return <details className="studio-pane" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Revue de lecture et résultats des essais</summary>
    {open && <div className="form-stack">
      <p className="hint">Revue intégrale par défaut. Une absence d’alerte indique une lecture proposée à contrôler.</p>
      <Feedback error={resource.error || action.error} message={action.message}/>
      {!!active.length && <div className="form-stack">
        <label>Périmètre de revue<select value={selected || ''} onChange={event => { select(Number(event.target.value)); setPreview(undefined); }}>
          <option value="">Choisir une politique active</option>
          {active.map(policy => <option key={policy.id} value={policy.id}>{describe(recordFor(policy.qualification_id))} · {policy.sample_percent}%</option>)}
        </select></label>
        <button type="button" disabled={!selected || action.loading} onClick={() => void action.run(async () => {
          if (!await persist()) throw new Error('Enregistrez les retouches avant de préparer l’échantillon.');
          setPreview(await api(scope + '/preview' + query, 'POST', { policy_id: selected, version: version() }));
        })}>Préparer l’échantillon</button>
        {current && <div className="proposal">
          <p>{current.eligible.length} région(s) sans alerte de ce périmètre. {current.sample.length} à relire individuellement dans l’échantillon.</p>
          <ul>{current.sample.map(id => {
            const region = copy.regions.find(item => item.id === id);
            return region && <li key={id}><button type="button" className="small" onClick={() => choose(region)}>
              {region.question || 'Sans question'} · {region.text.slice(0, 55)}
              {' · '}{current.remaining.includes(id) ? 'À relire' : 'Vérifiée individuellement'}</button></li>;
          })}</ul>
          <button type="button" className="primary" disabled={!current.ready || action.loading} onClick={() => void action.run(async () => {
            try {
              await api(scope + '/confirm' + query, 'POST', { policy_id: selected, version: version(), token: current.token, confirmed: true });
            } catch (error) {
              if (error instanceof ApiError && error.status === 409) { setPreview(undefined); resource.refresh(); }
              throw error;
            }
            setPreview(undefined); await refresh();
          }, 'Revue échantillonnée enregistrée.')}>Accepter le reste du périmètre sans alerte</button>
        </div>}
      </div>}
      {!!status?.records.length && <div className="form-stack">
        <label>Échantillon à contrôler (%)<input type="number" min={1} max={100} value={samplePercent}
          onChange={event => setSamplePercent(Number(event.target.value))}/></label>
        {status.records.map(record => {
          const currentPolicy = status.policies.find(item => item.qualification_id === record.id);
          return <div className="proposal" key={record.id}>
            <p><strong>{describe(record)}</strong> · <Tag>{states[record.state]}</Tag></p>
            <p>{record.reference} · {record.held_out_count} cas tenus à l’écart · {record.author} · {record.created_at.slice(0, 10)}</p>
            <p>{record.results}</p>
            <small>Modèle renvoyé · {record.reported_model}</small>
            {record.state === 'stale' && <p className="hint">{record.changed.map(field => changedLabels[field] ?? field).join(', ')}</p>}
            {currentPolicy && <p>Politique {(states[currentPolicy.state] ?? currentPolicy.state).toLocaleLowerCase('fr')} · {currentPolicy.sample_percent}%</p>}
            {currentPolicy?.state === 'stale' && <p className="hint">{currentPolicy.changes.map(field => changedLabels[field] ?? field).join(', ')}</p>}
            {record.state === 'qualified' && <button type="button" disabled={action.loading || samplePercent < 1 || samplePercent > 100}
              onClick={() => void action.run(async () => {
                const disable = currentPolicy?.state === 'active';
                await api(`${base}/${record.id}/policies${disable ? '/disable' : ''}${query}`, 'POST', {
                  assessment_id: assessmentId, sample_percent: samplePercent, confirmed: true,
                });
                setPreview(undefined); resource.refresh();
              })}>{currentPolicy?.state === 'active' ? 'Revenir à la revue intégrale pour ce périmètre'
                : currentPolicy?.state === 'stale' ? 'Réactiver explicitement la revue échantillonnée' : 'Activer la revue échantillonnée'}</button>}
          </div>;
        })}
      </div>}
      <details><summary>Enregistrer le résultat d’un essai de lecture</summary>
        <form className="form-stack" onSubmit={event => {
          event.preventDefault();
          const fields = Object.fromEntries(new FormData(event.currentTarget));
          void action.run(async () => {
            await api(base + query, 'POST', { ...fields, assessment_id: assessmentId,
              held_out_count: Number(fields.held_out_count), teacher_attested: true });
            resource.refresh();
          }, 'Preuve enregistrée dans l’historique.');
        }}>
          {status && <p className="hint">Profil · {status.profile}. La preuve conserve la version du traitement et du barème utilisés. L’activation est propre à l’évaluation.</p>}
          <div className="fields">
            <label>Contenu de lecture<select name="content">{Object.entries(contents).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
            <label>Connexion<select name="provider"><option value="openai">OpenAI API</option><option value="chatgpt">ChatGPT</option></select></label>
            <label>Modèle demandé<input name="model" required maxLength={160}/></label>
            <label>Modèle renvoyé<input name="reported_model" required maxLength={160}/></label>
            <label>Type de preuve<select name="evidence_kind"><option value="synthetic">Essai fictif</option>
              <option value="representative">Corpus représentatif attesté</option></select></label>
            <label>Cas tenus à l’écart de la calibration<input type="number" name="held_out_count" min={1} max={10000} required/></label>
          </div>
          <label>Référence de la preuve et de la revue humaine<input name="reference" required maxLength={500}/></label>
          <label>Résultats et limites sur les cas tenus à l’écart<textarea name="results" required maxLength={3000}
            rows={3} aria-describedby="reading-attestation-guidance"/></label>
          <p className="hint" id="reading-attestation-guidance">Indiquez les écarts de lecture mesurés et les cas couverts par l’essai, sans données nominatives.</p>
          <label className="check"><input type="checkbox" required/> J’atteste la catégorie de preuve, le corpus et les résultats déclarés</label>
          <button type="submit" disabled={action.loading}>Enregistrer la preuve</button>
        </form>
      </details>
    </div>}
  </details>;
}
