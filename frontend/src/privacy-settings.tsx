import { useState } from 'react';
import { api, apiRoot } from './api.ts';
import { Download, Feedback, Section, useAction, useResource } from './ui.tsx';

const identityFields = { establishment: 'Établissement', jurisdiction: 'Juridiction',
  controller: 'Responsable de traitement', privacy_contact: 'Contact confidentialité' };
const retentionFields = { active_days: 'Dossiers actifs', exports_days: 'Exports', backups_days: 'Sauvegardes' };
const processorFields = { name: 'Organisme', purpose: 'Finalité', location: 'Lieu de traitement', note: 'Précisions' };
type Processor = Record<keyof typeof processorFields, string>;
type Policy = Record<keyof typeof identityFields, string> & { version: number; notice: string; processors: Processor[];
  retention: Record<keyof typeof retentionFields, number | null> };

export function PrivacySettings() {
  const resource = useResource<Policy>('/privacy/settings');
  const action = useAction();
  const [draft, setDraft] = useState<Policy>();
  const policy = draft ?? resource.data;
  function edit(values: Partial<Policy>) {
    if (policy) setDraft({ ...policy, ...values });
  }
  return <Section title="Confidentialité et conservation" actions={
    <Download url={`${apiRoot}/privacy/notice`}>Télécharger l’information</Download>}>
    {policy && <details className="details-block"><summary>Renseigner la politique de l’établissement</summary>
      <form className="form-stack" onSubmit={event => {
        event.preventDefault();
        if (!draft) return;
        void action.run(async () => {
          await api('/privacy/settings', 'PUT', draft);
          setDraft(undefined); resource.refresh();
        }, 'Politique de confidentialité enregistrée.');
      }}>
        <div className="fields">{Object.entries(identityFields).map(([key, label]) => {
          const field = key as keyof typeof identityFields;
          return <label key={field}>{label}<input value={policy[field]} maxLength={240}
            onChange={event => edit({ [field]: event.target.value })}/></label>;
        })}</div>
        <div className="fields">{Object.entries(retentionFields).map(([key, label]) => {
          const field = key as keyof typeof retentionFields;
          return <label key={field}>{label} · durée en jours<input type="number" min={1} max={36500} step={1}
            value={policy.retention[field] ?? ''} onChange={event => edit({ retention: { ...policy.retention,
              [field]: event.target.value ? Number(event.target.value) : null } })}/></label>;
        })}</div>
        <label>Informations complémentaires<textarea rows={4} value={policy.notice} maxLength={16000}
          onChange={event => edit({ notice: event.target.value })}/></label>
        <h3>Sous-traitants déclarés</h3>
        {policy.processors.map((processor, index) => <div className="form-stack tight" key={index}>
          <div className="fields">{Object.entries(processorFields).map(([key, label]) => {
            const field = key as keyof Processor;
            return <label key={field}>{label}<input value={processor[field]} maxLength={240}
              required={field === 'name' || field === 'purpose'} onChange={event => edit({
                processors: policy.processors.map((entry, position) => position === index ? { ...entry, [field]: event.target.value } : entry),
              })}/></label>;
          })}</div>
          <button type="button" onClick={() => edit({ processors: policy.processors.filter((_, position) => position !== index) })}>Retirer ce sous-traitant</button>
        </div>)}
        <div className="row">
          <button type="button" disabled={policy.processors.length === 30} onClick={() => edit({
            processors: [...policy.processors, { name: '', purpose: '', location: '', note: '' }],
          })}>Ajouter un sous-traitant</button>
          <button type="submit" className="primary" disabled={!draft || action.loading}>Enregistrer la politique</button>
          {draft && <button type="button" onClick={() => { setDraft(undefined); resource.refresh(); action.setError(''); }}>Relire la politique enregistrée</button>}
        </div>
      </form>
    </details>}
    <Feedback error={action.error || resource.error} message={action.message}/>
  </Section>;
}
