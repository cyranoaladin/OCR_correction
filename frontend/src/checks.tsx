import { useEffect, useState } from 'react';
import { ScanLine, TerminalSquare } from 'lucide-react';
import { apiRoot, errorText } from './api.ts';
import { Feedback, Tag, useAction, useResource } from './ui.tsx';
import type { Job, Region } from './types.ts';

export type Health = { migration?: number; local_ocr?: boolean; isolation?: boolean; worker?: boolean };
function useJob(id?: number | string) {
  const resource = useResource<Job>(id === undefined ? undefined : `/jobs/${id}`, 1400);
  return resource.data;
}
export function LocalRead({ pageId, health, submit, refresh }: {
  pageId?: number; health?: Health; submit: (route: string, payload: object) => Promise<Job>; refresh: () => Promise<void>;
}) {
  const action = useAction();
  const [jobId, setJobId] = useState<Job['id']>();
  const job = useJob(jobId);
  useEffect(() => {
    if (job?.state === 'awaiting_review' || job?.state === 'succeeded') {
      void refresh().catch(problem => action.setError(errorText(problem)));
    }
  // The completed job's first observed transition refreshes the saved copy.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.state]);
  if (!health?.local_ocr || !pageId) return null;
  return <div className="studio-pane">
    <div className="pane-title"><h2>Lecture hors ligne</h2><Tag>Tesseract</Tag></div>
    <div className="form-stack">
      <p className="hint">Prépare un brouillon de la page affichée, à vérifier entièrement. La lecture manuscrite, les formules et l’indentation peuvent demander une retouche.</p>
      <button type="button" disabled={action.loading || !!job && ['queued','running'].includes(job.state)}
        onClick={() => void action.run(async () => { setJobId((await submit('/read-local', { page_id: pageId })).id); }, 'Lecture locale ajoutée à la file.')}>
        <ScanLine size={17}/> Lire la page localement
      </button>
      {job && <p className="hint">Traitement #{job.id} · {job.error || (['awaiting_review', 'succeeded'].includes(job.state) ? 'Brouillon à revoir' : job.state)} · <a className="text-link" href="#/parametres/taches">Détail</a></p>}
      <Feedback {...action}/>
    </div>
  </div>;
}
type PythonCheck = { job_id: number; code_role: 'reading' | 'repair'; state: string; created_at: string };
type PythonEvidence = { reading: string; repair: string | null; diff: string;
  reading_sha256: string; repair_sha256: string | null; copy_version: number; region_id: string;
  source: { page_id: number; original_sha256: string } | null };

export function Checks({ copyId, region, health, submit }: {
  copyId: number; region?: Region; health?: Health; submit: (route: string, payload: object) => Promise<Job>;
}) {
  const action = useAction();
  const [kind, setKind] = useState<'python' | 'math'>('math');
  const [input, setInput] = useState('');
  const [expected, setExpected] = useState('');
  const [mathJob, setMathJob] = useState<Job['id']>();
  const [pythonJob, setPythonJob] = useState<Job['id']>();
  const [source, setSource] = useState<'reading' | 'repair'>('reading');
  const [repair, setRepair] = useState('');
  const [functionName, setFunctionName] = useState('');
  const [variable, setVariable] = useState('');
  const [domain, setDomain] = useState('real');
  const job = useJob(kind === 'python' ? pythonJob : mathJob);
  const checkBase = `/copies/${copyId}/checks/python/history`;
  const history = useResource<PythonCheck[]>(kind === 'python' && region?.kind === 'code'
    ? checkBase + '?' + new URLSearchParams({ region_id: region.id }) : undefined, 1400);
  const evidence = useResource<PythonEvidence>(kind === 'python' && pythonJob !== undefined ? checkBase + '/' + pythonJob : undefined);
  const codeReady = region?.kind === 'code' && region.validated && !region.contradiction && !region.crossed_out && !region.unreadable;
  useEffect(() => {
    setPythonJob(undefined); setSource('reading'); setRepair('');
  }, [copyId, region?.id, region?.text]);
  return <details className="studio-pane optional-panel">
    <summary><TerminalSquare size={17}/> Vérifications locales</summary>
    {health && !health.isolation && <p className="hint">Environnement isolé indisponible. Analyse statique uniquement.</p>}
      <form className="form-stack" onSubmit={event => {
        event.preventDefault();
        void action.run(async () => {
          if (kind === 'python') {
            const cases = functionName.trim()
              ? [{ function: functionName.trim(), args: JSON.parse(input), expected: JSON.parse(expected) }]
              : [{ input, expected }];
            const payload = { region_id: region?.id, cases, ...(source === 'repair' ? { repair } : {}) };
            setPythonJob((await submit('/checks/python', payload)).id);
          } else {
            setMathJob((await submit('/checks/math', { left: input, right: expected,
              assumptions: variable.trim() ? { [variable.trim()]: domain } : {} })).id);
          }
        }, 'Vérification ajoutée à la file. Les points retenus restent décidés par le professeur.');
      }}>
        <label>Vérification<select aria-label="Vérification" value={kind} onChange={e => { setKind(e.target.value as 'python' | 'math'); setInput(''); setExpected(''); }}>
          <option value="math">Comparer deux expressions</option><option value="python" disabled={region?.kind !== 'code'}>Tester une région Python</option>
        </select></label>
        {kind === 'python' && <>
          <details><summary>Transcription de la région</summary>
            <pre className="mono reference-text">{region?.text}</pre>
            {region && <a className="text-link" href={`${apiRoot}/pages/${region.page_id}/image`} target="_blank" rel="noreferrer">Ouvrir le code remis sur la page source</a>}
          </details>
          <label>Version à tester<select value={source} onChange={event => setSource(event.target.value as 'reading' | 'repair')}>
            <option value="reading">Transcription validée</option><option value="repair">Proposition réparée</option>
          </select></label>
          {source === 'repair' && <div className="form-stack tight">
            <label>Proposition de réparation<textarea className="mono" rows={5} value={repair} required maxLength={50000}
              onChange={event => setRepair(event.target.value)}/></label>
            <button type="button" onClick={() => setRepair(region?.text ?? '')}>Copier la transcription dans la proposition</button>
            <p className="hint">La proposition et son résultat seront conservés séparément. Les points restent liés à la production remise.</p>
          </div>}
          {!codeReady && <p className="hint">Validez une lecture Python sans ambiguïté avant le test.</p>}
          <label>Fonction à appeler (facultatif)<input placeholder="taille" value={functionName} onChange={e => setFunctionName(e.target.value)}/></label>
        </>}
        <div className="fields">
          <label>{kind === 'python' ? functionName ? 'Arguments JSON (tableau)' : 'Entrée standard' : 'Expression observée'}<textarea rows={3} className="mono" value={input} onChange={e => setInput(e.target.value)} required={kind === 'math'}/></label>
          <label>{kind === 'python' ? functionName ? 'Valeur de retour JSON' : 'Sortie standard attendue' : 'Expression de référence'}<textarea rows={3} className="mono" value={expected} onChange={e => setExpected(e.target.value)} required={kind === 'math'}/></label>
        </div>
        {kind === 'math' && <div className="fields">
          <label>Variable (facultatif)<input value={variable} onChange={e => setVariable(e.target.value)} placeholder="x"/></label>
          <label>Domaine déclaré<select value={domain} onChange={e => setDomain(e.target.value)}><option value="real">Réel</option><option value="nonzero">Non nul</option><option value="positive">Strictement positif</option><option value="nonnegative">Positif ou nul</option><option value="negative">Strictement négatif</option><option value="nonpositive">Négatif ou nul</option></select></label>
        </div>}
        <button type="submit" disabled={!health?.isolation || action.loading || kind === 'python' && !codeReady}>Lancer en environnement isolé</button>
        {!!history.data?.length && kind === 'python' && <label>Historique des vérifications Python<select value={pythonJob ?? ''}
          onChange={event => setPythonJob(event.target.value || undefined)}>
          <option value="">Choisir un contrôle</option>
          {history.data.map(entry => <option value={entry.job_id} key={entry.job_id}>#{entry.job_id} · {entry.code_role === 'repair' ? 'Proposition réparée' : 'Transcription validée'} · {entry.state}</option>)}
        </select></label>}
        {evidence.data && evidence.data.region_id === region?.id && <details open><summary>{evidence.data.repair === null ? 'Transcription validée' : 'Proposition réparée'} · version {evidence.data.copy_version}</summary>
          <div className="form-stack tight">
            {evidence.data.source && <p>Source de la copie · <a className="text-link" href={`${apiRoot}/pages/${evidence.data.source.page_id}/image`} target="_blank" rel="noreferrer">page {evidence.data.source.page_id}</a>
              <br/><code className="reference-text">{evidence.data.source.original_sha256}</code></p>}
            <p>Empreinte de la transcription · <code className="reference-text">{evidence.data.reading_sha256}</code></p>
            {evidence.data.repair !== null && <>
              <p>Empreinte de la proposition · <code className="reference-text">{evidence.data.repair_sha256}</code></p>
              <pre className="mono reference-text" aria-label="Différences de la réparation">{evidence.data.diff}</pre>
              <details><summary>Texte intégral de la proposition</summary><pre className="mono reference-text">{evidence.data.repair}</pre></details>
            </>}
            <details><summary>Transcription conservée pour ce test</summary><pre className="mono reference-text">{evidence.data.reading}</pre></details>
          </div>
        </details>}
        {job && <details open><summary>Traitement #{job.id} · {job.state}</summary>
          {job.error && <p className="hint">{job.error}</p>}
          {job.result ? <div className="reference-text">{JSON.stringify(job.result, null, 2)}</div>
            : !job.error && <p className="hint">Résultat en attente.</p>}
        </details>}
        <Feedback error={history.error || evidence.error}/>
        <Feedback {...action}/>
      </form>
  </details>;
}
