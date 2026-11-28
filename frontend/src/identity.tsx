import { useEffect, useRef } from 'react';
import { ScanLine } from 'lucide-react';
import type { Job, Student } from './types.ts';
import { errorText } from './api.ts';
import { Feedback, Tag, useAction, useResource } from './ui.tsx';

export type IdentityProposals = { candidate_ids: number[]; multiple: boolean; added_masks: number };

export function IdentityPanel({ detect, latestPath, onResult, roster, anonymous, localOcr }: {
  detect: () => Promise<Job>; latestPath: string; onResult: () => Promise<void>;
  roster: Student[]; anonymous: boolean; localOcr?: boolean;
}) {
  const action = useAction();
  const { setError: afficherErreur } = action;
  const observed = useRef<Job['id'] | undefined>(undefined);
  const latest = useResource<(Omit<Job, 'result'> & { result: IdentityProposals | null }) | null>(latestPath, 1500);
  const task = latest.data;
  const result = task?.result;
  const active = task ? ['queued', 'running', 'paused', 'pausing', 'cancelling'].includes(task.state) : false;
  useEffect(() => {
    if (task?.state !== 'succeeded' || task.id === observed.current) return;
    observed.current = task.id;
    void onResult().catch(error => afficherErreur(errorText(error)));
  }, [task, onResult, afficherErreur]);
  return <div className="form-stack tight">
    <button type="button" disabled={!localOcr || action.loading || active} onClick={() => void action.run(async () => {
      try { await detect(); } finally { latest.refresh(); }
    })}><ScanLine size={16}/> Détecter et préparer les masques</button>
    {active && task && <p className="hint" role="status">Lecture locale nº {task.id} · {task.state === 'paused' ? 'En pause' : 'En cours ou en file'}. <a href="#/parametres/taches">Voir les traitements</a></p>}
    {task?.state === 'failed' && <Feedback error={typeof task.error === 'string' ? task.error : 'La lecture de l’en-tête a échoué.'}/>}
    {localOcr === false && <p className="hint">Lecture locale indisponible. Délimitez les masques manuellement.</p>}
    <Feedback error={action.error || latest.error}/>
    {result && <div className="form-stack tight" role="status">
      {result.multiple && <Tag tone="warn">Plusieurs identités possibles sur cette page</Tag>}
      {result.candidate_ids.length ? <>
        <strong>Candidats à contrôler pour l’attribution</strong>
        <ul>{result.candidate_ids.map(id => {
          const student = roster.find(item => item.id === id);
          return <li key={id}>{student && !anonymous ? `${student.prenom} ${student.nom} · ${student.student_id}` : `Élève ${id}`}</li>;
        })}</ul>
      </> : <p>Aucun nom complet ni identifiant déclaré repéré dans l’en-tête.</p>}
      <p className="hint">{result.added_masks ? `${result.added_masks} masque(s) ajouté(s) à vérifier. ` : ''}
        Contrôlez la page entière avant d’approuver le masquage.</p>
    </div>}
  </div>;
}
