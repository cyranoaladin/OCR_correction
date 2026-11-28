import { useState } from 'react';
import { ListChecks } from 'lucide-react';
import { api } from './api.ts';
import { copyStatus, grade } from './logic.ts';
import { Feedback, Tag, useAction } from './ui.tsx';
import type { Assessment, AssessmentData } from './types.ts';

type Impact = {
  criteria: string[];
  copies: { id: number; final_id?: number | null }[];
  participants: unknown[];
  rule: string;
};
export function Calibration({ data, onSaved, canApply }: { data: AssessmentData; onSaved: (assessment: Assessment) => void; canApply: boolean }) {
  const [criterionId, setCriterionId] = useState('');
  const [copyIds, setCopyIds] = useState<number[]>([]);
  const [rule, setRule] = useState('');
  const [reason, setReason] = useState('');
  const [review, setReview] = useState<{ key: string; impact: Impact }>();
  const action = useAction();
  const assessment = data.assessment;
  const candidates = data.copies.filter(copy => (copy.page_ids ?? copy.pages ?? []).length > 0);
  const chosen = candidates.filter(copy => copyIds.includes(copy.id));
  const payload = { version: assessment.version, criterion_id: criterionId, copy_ids: chosen.map(copy => copy.id), rule: rule.trim(), reason: reason.trim() };
  const key = JSON.stringify(payload);
  const preview = review?.key === key ? review.impact : undefined;
  const endpoint = `/assessments/${assessment.id}/calibration`;
  if (candidates.length < 3 || !assessment.rubric.length) return null;
  return <details className="card optional-panel">
    <summary><ListChecks size={17}/> Étalonnage du barème</summary>
    <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      void action.run(async () => {
        if (!preview) {
          const impact = await api<Impact>(endpoint + '/preview', 'POST', payload);
          setReview({ key, impact });
        } else {
          const updated = await api<Assessment>(endpoint, 'POST', payload);
          onSaved(updated);
          setReview(undefined); setCopyIds([]); setRule(''); setReason('');
        }
      }, preview ? 'Règle d’étalonnage enregistrée.' : 'Impact calculé. Vérifiez les copies à réexaminer.');
    }}>
      <p className="hint">Choisissez de trois à cinq copies qui illustrent des démarches ou niveaux différents. Examinez-les et formulez une règle commune.</p>
      <label>Critère à étalonner<select aria-label="Critère à étalonner" required value={criterionId} onChange={event => setCriterionId(event.target.value)}>
        <option value="">Choisir un critère</option>{assessment.rubric.map(criterion => <option key={criterion.id} value={criterion.id}>{criterion.id} · {criterion.label}</option>)}
      </select></label>
      <details><summary>Copies pour l’étalonnage <Tag>{chosen.length} / 5</Tag></summary>
        <div className="choice-list">{candidates.map(copy => {
          const selected = copyIds.includes(copy.id);
          const student = data.roster.find(item => item.id === copy.student_id);
          const note = grade(copy.score);
          return <div className="row" key={copy.id}>
            <label className="check"><input type="checkbox" checked={selected} disabled={!selected && chosen.length >= 5}
              onChange={e => setCopyIds(ids => e.target.checked ? [...ids, copy.id] : ids.filter(id => id !== copy.id))}/>
              {student ? `${student.prenom} ${student.nom} · ${student.student_id}` : `Copie ${copy.id}`} · {copyStatus(copy)}{note !== null && ` · ${note} / 20`}
            </label>
            <a href={`#/copies/${copy.id}/correction`} className="text-link" target="_blank" rel="noreferrer">Examiner la copie {copy.id} ↗</a>
          </div>;
        })}</div>
      </details>
      <div className="fields">
        <label>Règle commune<textarea rows={4} required maxLength={1200} value={rule} onChange={event => setRule(event.target.value)}/></label>
        <label>Motif de l’arbitrage<textarea rows={4} required maxLength={3000} value={reason} onChange={event => setReason(event.target.value)}/></label>
      </div>
      {preview && <div className="notice caution" role="status"><div>
        <strong>{preview.copies.length} copie(s) à réexaminer · {preview.participants.length} copie(s) d’étalonnage</strong>
        <p>Critères concernés · {preview.criteria.join(', ') || '—'}</p>
        <p>{preview.copies.filter(copy => copy.final_id).length} validation(s) antérieure(s) passeront dans l’historique.</p>
        <div className="reference-text">{preview.rule}</div>
      </div></div>}
      {!canApply && <p className="hint">Enregistrez le brouillon de barème avant d’appliquer la règle d’étalonnage.</p>}
      <div className="row">
        <button type="submit" className="primary" disabled={action.loading || !criterionId || chosen.length < 3 || !rule.trim() || !reason.trim() || Boolean(preview && !canApply)}>
          {preview ? 'Appliquer cette règle' : 'Vérifier l’impact de la règle'}
        </button>{preview && <button type="button" onClick={() => setReview(undefined)}>Fermer l’aperçu</button>}
      </div>
      <Feedback {...action}/>
    </form>
  </details>;
}
