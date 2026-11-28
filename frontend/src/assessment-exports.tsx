import { useEffect, useState } from 'react';
import { api, apiRoot } from './api.ts';
import { attendance, formatScore } from './logic.ts';
import type { Assessment, AssessmentData, Job } from './types.ts';
import { Download, Feedback, Loading, Section, Tag, useAction, useResource } from './ui.tsx';

type PointsSummary = { count: number; total: string; maximum: string; rate: string | null };
type RecurrentGap = { criterion_id: string; question: string; label: string; count: number };
type Report = {
  count: number; registered: number; average: string | null; median: string | null; dispersion: string | null;
  exclusions: Record<string, number>; questions: Record<string, PointsSummary>;
  skill_matrix: Array<PointsSummary & { skill: string; question: string }>;
  recurring_gaps: RecurrentGap[];
  differentiating_questions: Array<{ question: string; count: number; spread: string }>;
  class_review_plan: Array<RecurrentGap & { action: string }>;
};
const reportExclusions: Record<string, string> = { incomplete: 'Copie incomplète', not_finalized: 'Résultat à valider' };
type Comparison = { left_variant: string; right_variant: string;
  criteria: Array<{ left_id: string; right_id: string; left: PointsSummary; right: PointsSummary }> };

function VariantMapping({ assessment, otherId }: { assessment: Assessment; otherId: number }) {
  const other = useResource<AssessmentData>(`/assessments/${otherId}`);
  const action = useAction();
  const [comparison, setComparison] = useState<Comparison>();
  if (!other.data) return other.error ? <Feedback error={other.error}/> : <Loading/>;
  const criteria = other.data.assessment.rubric;
  return <form className="form-stack" onChange={() => setComparison(undefined)} onSubmit={event => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const pairs = assessment.rubric.flatMap(item => {
      const mapped = data.get(item.id);
      return mapped ? [{ left: item.id, right: String(mapped) }] : [];
    });
    void action.run(async () => {
      setComparison(await api<Comparison>(`/assessments/${assessment.id}/compare-variants`, 'POST', {
        other_assessment_id: otherId, criteria: pairs,
      }));
    });
  }}>
    <div className="fields">
      {assessment.rubric.map(item => <label key={item.id}>{item.id} · {item.label}
        <select name={item.id} defaultValue=""><option value="">Sans correspondance</option>
          {criteria.map(criterion => <option key={criterion.id} value={criterion.id}>{criterion.id} · {criterion.label}</option>)}
        </select>
      </label>)}
    </div>
    <button type="submit" disabled={action.loading}>Comparer les critères associés</button>
    <Feedback {...action}/>
    {comparison && <div className="table-wrap"><table><thead><tr><th>Correspondance</th>
      <th>Variante {comparison.left_variant}</th><th>Variante {comparison.right_variant}</th></tr></thead>
      <tbody>{comparison.criteria.map(item => <tr key={item.left_id}><td>{item.left_id} ↔ {item.right_id}</td>
        {[item.left, item.right].map((summary, index) => <td key={index}>
          {summary.rate === null ? '—' : formatScore(summary.rate) + ' %'} <small>{summary.count} résultat(s)</small>
        </td>)}
      </tr>)}</tbody></table></div>}
  </form>;
}

type ZipJob = Omit<Job, 'result'> & { result?: { preparation?: { copies: number; total: number }; available?: boolean; copies?: number; expires_at?: string } };
const zipStages: Record<string, string> = {
  queued: 'En file', running: 'Préparation en cours', pausing: 'Mise en pause', paused: 'En pause',
  cancelling: 'Annulation en cours', cancelled: 'Préparation annulée', succeeded: 'ZIP prêt', failed: 'Préparation arrêtée',
};

export function Exports({ data, assessments }: { data: AssessmentData; assessments: Assessment[] }) {
  const [separator, setSeparator] = useState(';');
  const [decimal, setDecimal] = useState(',');
  const [otherId, setOtherId] = useState<number>();
  const [submittedZip, setSubmittedZip] = useState<ZipJob>();
  const [zipPoll, setZipPoll] = useState(6000);
  const action = useAction();
  const report = useResource<Report>(`/assessments/${data.assessment.id}/report`);
  const base = `${apiRoot}/assessments/${data.assessment.id}/export`;
  const zipPath = `/assessments/${data.assessment.id}/exports/zip`;
  const archive = useResource<ZipJob | null>(submittedZip ? `${zipPath}?job_id=${submittedZip.id}` : zipPath, zipPoll);
  const zip = submittedZip && archive.data?.id !== submittedZip.id ? submittedZip : archive.data;
  const preparing = zip && ['queued', 'running', 'pausing', 'paused', 'cancelling'].includes(zip.state);
  useEffect(() => { setZipPoll(preparing ? 1200 : 6000); }, [preparing]);
  async function controlZip(id: ZipJob['id'], command: 'pause' | 'resume' | 'cancel') {
    await api(`/jobs/${id}/control`, 'POST', { action: command });
    archive.refresh();
  }
  const count = data.copies.filter(c => Boolean(c.finalized)).length;
  const variants = assessments.filter(item => item.group_id === data.assessment.group_id
    && item.profile === data.assessment.profile && item.variant !== data.assessment.variant);
  return <>
    <Section title="Télécharger les résultats" actions={<Tag tone={count ? 'ready' : ''}>{count} copie(s) validée(s)</Tag>}>
      <div className="form-stack">
        <p className="hint">Les exports s’appuient sur les résultats validés de cette évaluation.</p>
        {count > 0 && <><div className="fields">
          <label>Séparateur CSV<select value={separator} onChange={e => setSeparator(e.target.value)}><option value=";">Point-virgule</option><option value=",">Virgule</option><option value={'\t'}>Tabulation</option></select></label>
          <label>Séparateur décimal<select value={decimal} onChange={e => setDecimal(e.target.value)}><option value=",">Virgule</option><option value=".">Point</option></select></label>
        </div><div className="row">
          <Download url={base + '?' + new URLSearchParams({ format: 'csv', separator, decimal })}>Relevé CSV</Download>
          <button type="button" disabled={action.loading || Boolean(preparing)} onClick={() => void action.run(async () => {
            setSubmittedZip(await api<ZipJob>(zipPath, 'POST', { version: data.assessment.version, separator, decimal }));
            archive.refresh();
          })}>Préparer les copies PDF (ZIP)</button>
          <Download url={base + '?format=json'}>Résultats JSON</Download>
        </div></>}
        {zip && <div className="form-stack">
          <p role="status">{zip.state === 'succeeded' && !zip.result?.available ? 'ZIP expiré ou indisponible' : zipStages[zip.state]}
            {zip.result?.preparation && ` · ${zip.result.preparation.copies} / ${zip.result.preparation.total} copie(s)`}</p>
          <div className="row">
            {['queued', 'running'].includes(zip.state) && <button type="button" disabled={action.loading}
              onClick={() => void action.run(() => controlZip(zip.id, 'pause'))}>Mettre en pause</button>}
            {zip.state === 'paused' && <button type="button" disabled={action.loading}
              onClick={() => void action.run(() => controlZip(zip.id, 'resume'))}>Reprendre</button>}
            {['queued', 'running', 'pausing', 'paused'].includes(zip.state) && <button type="button" disabled={action.loading}
              onClick={() => void action.run(() => controlZip(zip.id, 'cancel'))}>Annuler</button>}
            {zip.state === 'succeeded' && zip.result?.available && <Download url={`${apiRoot}${zipPath}/${zip.id}/download`}>Télécharger le ZIP</Download>}
          </div>
          {zip.state === 'succeeded' && zip.result?.available && <p className="hint">Téléchargement disponible pendant 30 minutes.</p>}
        </div>}
        <Feedback error={action.error || archive.error || zip?.error || undefined}/>
      </div>
    </Section>
    <Section title="Bilan de classe" actions={<Download url={`${apiRoot}/assessments/${data.assessment.id}/report/class-export`}>Exporter le bilan anonymisé</Download>}>
      <Feedback error={report.error}/>
      {!report.data && !report.error && <Loading/>}
      {report.data && <><div className="report-metrics">
        <div><span>Effectif inclus</span><strong>{report.data.count} / {report.data.registered}</strong></div>
        <div><span>Moyenne sur 20</span><strong>{formatScore(report.data.average)}</strong></div>
        <div><span>Médiane sur 20</span><strong>{formatScore(report.data.median)}</strong></div>
        <div><span>Dispersion</span><strong>{formatScore(report.data.dispersion)}</strong></div>
      </div><div className="form-stack">
        {Object.keys(report.data.exclusions).length > 0 && <p>Hors bilan · {Object.entries(report.data.exclusions).map(([status, total]) =>
          `${attendance.find(item => item.value === status)?.label ?? reportExclusions[status] ?? status} ${total}`).join(' · ')}</p>}
        <details className="details-block"><summary>Résultats par question</summary>
          <ul className="plain-list">{Object.entries(report.data.questions).map(([key, result]) =>
            <li key={key}>{key} · {formatScore(result.total)} / {formatScore(result.maximum)} · {result.count} décision(s)
              {result.rate !== null && ` · ${formatScore(result.rate)} %`}</li>)}</ul>
        </details>
        <h3>Matrice des compétences</h3>
        {report.data.skill_matrix.length ? <div className="table-wrap"><table><thead><tr>
          <th>Compétence</th><th>Question</th><th>Décisions</th><th>Points</th></tr></thead>
          <tbody>{report.data.skill_matrix.map(item => <tr key={item.skill + '|' + item.question}>
            <td>{item.skill}</td><td>{item.question}</td><td>{item.count}</td>
            <td>{formatScore(item.total)} / {formatScore(item.maximum)}</td>
          </tr>)}</tbody></table></div> : <p className="hint">Les compétences renseignées apparaissent après validation des copies.</p>}
        {report.data.recurring_gaps.length > 0 && <div><h3>Difficultés fréquentes</h3>
          <ul className="plain-list">{report.data.recurring_gaps.map(item =>
            <li key={item.criterion_id}>{item.question} · {item.label} · {item.count} copies avec preuve</li>)}</ul></div>}
        {report.data.differentiating_questions.length > 0 && <details><summary>Questions discriminantes</summary>
          <ul className="plain-list">{report.data.differentiating_questions.map(item =>
            <li key={item.question}>{item.question} · écart de {formatScore(item.spread)} points de pourcentage sur {item.count} copies</li>)}</ul>
        </details>}
        {report.data.class_review_plan.length > 0 && <div><h3>Pistes de reprise collective</h3>
          <ul>{report.data.class_review_plan.map(item => <li key={item.criterion_id}>{item.action}</li>)}</ul></div>}
      </div></>}
    </Section>
    {variants.length > 0 && <Section title="Comparer deux variantes">
      <div className="form-stack">
        <label>Autre variante<select value={otherId ?? ''} onChange={event => setOtherId(Number(event.target.value) || undefined)}>
          <option value="">Choisir une évaluation</option>
          {variants.map(item => <option key={item.id} value={item.id}>{item.title} · {item.variant}</option>)}
        </select></label>
        {otherId && <VariantMapping key={otherId} assessment={data.assessment} otherId={otherId}/>}
      </div>
    </Section>}
  </>;
}

