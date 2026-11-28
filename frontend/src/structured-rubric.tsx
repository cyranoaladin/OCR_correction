import { useState } from 'react';
import { FileUp } from 'lucide-react';
import { api, apiRoot, fileForm } from './api.ts';
import { formatPoints, formatScore, textDate } from './logic.ts';
import type { Assessment, Criterion, Document, DocumentFinding, ReferenceArbitration, ReferenceRole, RubricDocumentRole,
  StructuredRubricDraft, StructuredRubricPreview } from './types.ts';
import { Feedback, Section, Tag, useAction } from './ui.tsx';

export const referenceRoles: { id: ReferenceRole; label: string }[] = [
  { id: 'subject', label: 'Sujet' }, { id: 'reference', label: 'Corrigé' }, { id: 'rubric', label: 'Barème détaillé lisible' },
];

const originalLink = (id: number) => `${apiRoot}/documents/${id}/original`;
const evaluatorScope = '__evaluation__';
const scopeLabel = (scope: string) => scope === evaluatorScope ? 'l’ensemble de l’évaluation' : scope;

export function draftFromActive(current: Assessment['structured_rubric']): StructuredRubricDraft | undefined {
  if (!current) return undefined;
  return { source_id: current.source_id, confirmed: current.confirmed === true,
    document_roles: current.document_roles.map(({ file_id, role, pages, section, questions }) =>
      ({ file_id, role, pages, section, ...(questions?.length ? { questions } : {}) })),
    arbitrations: current.arbitrations, allow_cross_question_evidence: !!current.allow_cross_question_evidence };
}

function CriterionDiff({ before, after }: { before: Criterion[]; after: Criterion[] }) {
  const previous = new Map(before.map(item => [item.id, item]));
  const proposed = new Map(after.map(item => [item.id, item]));
  const meaning = (item: Criterion | undefined) => item && JSON.stringify([item.question, item.label, item.max,
    item.step ?? '0.25', item.values ?? [], item.rules ?? '']);
  const changes = [...new Set([...previous.keys(), ...proposed.keys()])].filter(id => meaning(previous.get(id)) !== meaning(proposed.get(id)));
  if (!changes.length) return <p className="hint">Les identifiants, règles et crédits des critères correspondent au barème en service.</p>;
  const show = (criterion?: Criterion) => criterion ? <>{criterion.question} · {formatScore(criterion.max)} pt · {criterion.label}
    {criterion.values?.length ? <small>Crédits · {criterion.values.map(formatScore).join(' / ')}</small> : null}
    {criterion.rules && <small>{criterion.rules}</small>}</> : '—';
  return <details className="details-block"><summary>{changes.length} critère(s) différent(s) du barème en service</summary>
    <div className="table-wrap"><table><thead><tr><th>Critère</th><th>En service</th><th>Dans le fichier</th></tr></thead>
      <tbody>{changes.map(id => <tr key={id}><th scope="row">{id}</th><td>{show(previous.get(id))}</td><td>{show(proposed.get(id))}</td></tr>)}</tbody>
    </table></div>
  </details>;
}

function Preview({ preview, active, onPrepare }: { preview: StructuredRubricPreview; active: Assessment;
  onPrepare: (preview: StructuredRubricPreview) => void }) {
  return <div className="form-stack tight" aria-label="Aperçu du barème JSON">
    <div className="row"><strong>{preview.title}</strong><Tag>{preview.name}</Tag><a className="text-link" href={originalLink(preview.source_id)} download>Télécharger l’original</a></div>
    <p>{preview.questions.length} questions · {preview.criteria.length} critères · {preview.max_units} unités · {formatPoints(preview.total_points)}</p>
    <p className="hint">Une unité vaut {formatPoints(preview.unit)}. Version déclarée {preview.declared_version} · format reconnu {preview.format_version}.</p>
    <details className="details-block"><summary>Empreinte SHA-256 du fichier</summary><code>{preview.digest}</code></details>
    {preview.source && <div className={`notice ${preview.source_matches?.length ? '' : 'caution'}`}><span>Source citée · {preview.source}.
      {preview.source_matches?.length ? <> Pièce(s) de même nom dans cette évaluation · {preview.source_matches.map(doc =>
        <a key={doc.id} className="text-link" href={originalLink(doc.id)} download>{doc.name} · local {doc.id} </a>)}. À rapprocher pendant la revue.</>
        : ' Importez la pièce correspondante pour la rapprocher de la source citée.'}</span></div>}
    {!!preview.warnings.length && <details className="details-block" open><summary>Informations et champs à relire ({preview.warnings.length})</summary>
      <ul className="plain-list">{preview.warnings.map((warning, index) => <li key={index}>{typeof warning === 'string' ? warning : [warning.path, warning.message].filter(Boolean).join(' · ')}</li>)}</ul>
    </details>}
    <details className="details-block"><summary>Barème lisible dérivé du JSON</summary>
      {preview.exercises.map(exercise => <div key={exercise.id} className="form-stack tight">
        <strong>Exercice {exercise.id}{exercise.title && ` · ${exercise.title}`} · {exercise.max_units} unités
          {exercise.total_points && ` · ${formatScore(exercise.total_points)} pt`}</strong>
        <div className="table-wrap"><table><thead><tr><th>Question</th><th>Critère</th><th>Attendu et règle</th><th>Maximum</th><th>Crédits proposés</th></tr></thead>
          <tbody>{preview.questions.filter(question => question.exercise === exercise.id).flatMap(question =>
            preview.criteria.filter(item => item.question === question.id).map(item => <tr key={item.id}>
              <th scope="row">{item.question} · {question.max_units} u.</th><td>{item.id}</td><td>{item.label}
                {item.rules && <small>{item.rules}</small>}</td><td>{formatScore(item.max)} pt</td>
              <td>{item.values?.map(formatScore).join(' / ') || 'À confirmer'}</td>
            </tr>))}</tbody>
        </table></div>
      </div>)}
    </details>
    {!!preview.credit_reviews?.length && <details className="details-block" open><summary>Crédits et voies alternatives à confirmer</summary>
      <ul className="plain-list">{preview.credit_reviews.map((item, index) => <li key={index}><strong>{item.criterion_id}</strong> · {item.reason}
        {item.allowed_units?.length ? ` · ${item.allowed_units.join(' / ')} unités proposées` : ''}{item.source && <small>{item.source}</small>}</li>)}</ul>
    </details>}
    <details className="details-block"><summary>Données et consignes générales du fichier</summary>
      {preview.data != null && <pre>{JSON.stringify(preview.data, null, 2)}</pre>}
      <ul className="plain-list">{preview.rules.map((rule, index) => <li key={index}>{rule}</li>)}</ul>
    </details>
    {preview.output_contract != null && <details className="details-block"><summary>Description de sortie fournie dans le fichier</summary>
      <pre>{JSON.stringify(preview.output_contract, null, 2)}</pre>
    </details>}
    {!!preview.adaptations?.length && <details className="details-block"><summary>États et contrôles de correction dans l’Atelier</summary>
      <ul className="plain-list">{preview.adaptations.map((adaptation, index) => <li key={index}>{adaptation}</li>)}</ul>
    </details>}
    {!!active.rubric.length && <CriterionDiff before={active.rubric} after={preview.criteria}/>}
    <div className="row"><button type="button" className="primary" onClick={() => onPrepare(preview)}>Préparer cette version</button></div>
  </div>;
}

function DocumentRoles({ documents, draft, questions, onChange }: { documents: Document[]; draft: StructuredRubricDraft;
  questions: string[]; onChange: (value: RubricDocumentRole[]) => void }) {
  return <div className="form-stack tight">
    <h3>Rôles des documents retenus</h3>
    <p className="hint">Un fichier combiné peut figurer dans plusieurs rôles. Choisissez les pages ou indiquez la section pertinente. Sans sélection, le document entier est associé.</p>
    {referenceRoles.map(role => {
      const selected = draft.document_roles.filter(link => link.role === role.id);
      const available = documents.filter(doc => selected.every(link => link.file_id !== doc.id));
      return <fieldset className="criterion-edit" key={role.id}><legend>{role.label}</legend>
        {selected.length === 0 && <p className="hint">{role.id === 'rubric' ? 'Vue lisible dérivée du JSON disponible dans l’aperçu. Pièce indépendante à relier si vous en disposez.' : 'Aucun fichier relié à ce rôle.'}</p>}
        {selected.map(link => {
          const file = documents.find(doc => doc.id === link.file_id);
          const matches = (item: RubricDocumentRole) => item.role === link.role && item.file_id === link.file_id;
          const modify = (change: Partial<RubricDocumentRole>) => onChange(draft.document_roles.map(item => matches(item) ? { ...item, ...change } : item));
          return <div key={link.file_id} className="form-stack tight">
            <div className="row"><a className="text-link" href={originalLink(link.file_id)} download>{file?.name ?? 'Fichier'} · local {link.file_id}</a>
              <button type="button" className="small" aria-label={`Retirer ${file?.name ?? link.file_id} du rôle ${role.label}`}
                onClick={() => onChange(draft.document_roles.filter(item => !matches(item)))}>Retirer le rôle</button></div>
            {!!file?.page_ids?.length && <div className="row">{file.page_ids.map((pageId, index) => <label className="check" key={pageId}>
              <input type="checkbox" aria-label={`${role.label} · page ${index + 1}`} checked={link.pages.includes(pageId)} onChange={event => {
                const chosen = event.target.checked ? [...link.pages, pageId] : link.pages.filter(id => id !== pageId);
                modify({ pages: file.page_ids!.filter(id => chosen.includes(id)) });
              }}/>Page {index + 1}
              <a className="text-link" href={`${apiRoot}/pages/${pageId}/image`} target="_blank" rel="noreferrer" aria-label={`Voir ${file.name}, page ${index + 1}`}>↗</a>
            </label>)}</div>}
            {file?.text_draft && <details><summary>Brouillon de texte · {file.name}</summary><pre>{file.text_draft}</pre></details>}
            <label>Section pour {role.label}<input aria-label={`Section pour ${role.label}`} value={link.section} maxLength={240}
              onChange={event => modify({ section: event.target.value })} placeholder="Par exemple exercice 2, correction"/></label>
            {!!questions.length && <details><summary>Questions concernées{link.questions?.length ? ` · ${link.questions.join(', ')}` : ' · toutes'}</summary>
              <div className="row">{questions.map(question => <label className="check" key={question}>
                <input type="checkbox" aria-label={`${role.label} · question ${question}`} checked={link.questions?.includes(question) ?? false}
                  onChange={event => {
                    const selected = new Set(link.questions ?? []);
                    if (event.target.checked) selected.add(question); else selected.delete(question);
                    modify({ questions: selected.size ? questions.filter(id => selected.has(id)) : undefined });
                  }}/>{question}
              </label>)}</div>
            </details>}
          </div>;
        })}
        <label>Fichier pour le rôle {role.label}<select aria-label={`Fichier pour le rôle ${role.label}`} value="" disabled={!available.length} onChange={event => {
          if (event.target.value) onChange([...draft.document_roles, { file_id: Number(event.target.value), role: role.id, pages: [], section: '' }]);
        }}><option value="">{available.length ? 'Choisir un fichier importé' : 'Aucun fichier disponible'}</option>
          {available.map(doc => <option value={doc.id} key={doc.id}>{doc.name} · local {doc.id}</option>)}
        </select></label>
      </fieldset>;
    })}
  </div>;
}

function Arbitrations({ documents, questions, draft, findings, stale, onChange }: { documents: Document[];
  questions: string[]; draft: StructuredRubricDraft; findings: DocumentFinding[]; stale: boolean;
  onChange: (value: Record<string, ReferenceArbitration>) => void }) {
  const [extraScopes, setExtraScopes] = useState<string[]>([]);
  const scopes = [...new Set([...findings.filter(item => item.blocking).map(item => item.question ?? evaluatorScope), ...Object.keys(draft.arbitrations), ...extraScopes])];
  const availableScopes = [evaluatorScope, ...questions].filter(scope => !scopes.includes(scope));
  const files = documents.filter(doc => draft.document_roles.some(link => link.file_id === doc.id));
  return <div className="form-stack tight">
    <h3>Arbitrages documentaires</h3>
    {findings.length > 0 && <><p className="hint">{stale ? 'Le dernier contrôle est à actualiser avec le brouillon courant.' : 'Constats du contrôle de cohérence.'}</p>
      <ul className="plain-list">{findings.map((item, index) => <li key={index}>
        <strong>{item.question || 'Évaluation entière'} · {item.source}</strong> · {item.message}
        {item.localization && <small>{item.localization}</small>}
        {item.file_id && <small><a className="text-link" href={originalLink(item.file_id)} download>Voir le fichier local {item.file_id}</a></small>}
      </li>)}</ul></>}
    {scopes.map(scope => {
      const decision = draft.arbitrations[scope];
      const change = (values: Partial<ReferenceArbitration>) => onChange({ ...draft.arbitrations,
        [scope]: { ...(decision ?? { resolution: 'confirmed', reason: '' }), ...values } });
      return <fieldset className="criterion-edit" key={scope}><legend>{scopeLabel(scope)}</legend>
        <div className="fields">
          <label>Arbitrage pour {scopeLabel(scope)}<select aria-label={`Arbitrage pour ${scopeLabel(scope)}`} value={decision?.resolution ?? ''} onChange={event => {
            if (event.target.value) change({ resolution: event.target.value as ReferenceArbitration['resolution'] });
            else onChange(Object.fromEntries(Object.entries(draft.arbitrations).filter(([key]) => key !== scope)));
          }}><option value="">À examiner</option><option value="confirmed">Retenir les références du brouillon</option>
            <option value="blocked">Suspendre la correction de ce périmètre</option></select></label>
          {decision && <><label>Motif pour {scopeLabel(scope)}<textarea rows={2} value={decision.reason} maxLength={2000}
            onChange={event => change({ reason: event.target.value })} placeholder="Indiquez la règle retenue et sa localisation, ou la référence à compléter."/></label>
            <label>Document retenu pour {scopeLabel(scope)}<select aria-label={`Document retenu pour ${scopeLabel(scope)}`} value={decision.file_id ?? ''} onChange={event =>
              change({ file_id: Number(event.target.value) || undefined })}>
              <option value="">Aucune pièce désignée</option>
              {files.map(file => <option key={file.id} value={file.id}>{file.name} · local {file.id}</option>)}
            </select></label></>}
        </div>
      </fieldset>;
    })}
    {availableScopes.length > 0 && <label>Ajouter un arbitrage ciblé<select value="" onChange={event => {
      if (event.target.value) setExtraScopes(items => [...items, event.target.value]);
    }}><option value="">Choisir le périmètre</option>{availableScopes.map(scope => <option key={scope} value={scope}>{scopeLabel(scope)}</option>)}</select></label>}
  </div>;
}

export function StructuredRubric({ assessment, documents, draft, rubric, findings, findingsStale, onChange, onPrepare, refresh }: {
  assessment: Assessment; documents: Document[]; draft?: StructuredRubricDraft; rubric: Criterion[];
  findings: DocumentFinding[]; findingsStale: boolean; onChange: (value: StructuredRubricDraft) => void;
  onPrepare: (preview: StructuredRubricPreview) => void; refresh: () => void;
}) {
  const [preview, setPreview] = useState<StructuredRubricPreview>();
  const action = useAction();
  const path = `/assessments/${assessment.id}/structured-rubrics`;
  const stored = documents.filter(doc => doc.kind === 'rubric_json');
  const active = assessment.structured_rubric;
  const pedagogicalDocs = documents.filter(doc => doc.kind !== 'rubric_json');
  const questions = [...new Set(rubric.map(item => item.question).filter(Boolean))];
  function prepare(source: StructuredRubricPreview) {
    if (draft?.source_id === source.source_id && !window.confirm('Remplacer les adaptations du brouillon par les valeurs du fichier source ?')) return;
    onPrepare(source);
  }
  return <Section title="Barème JSON structuré" actions={active && <Tag tone="success">Version confirmée {assessment.version}</Tag>}>
    <div className="form-stack">
      {active && <p>Version des références {assessment.version} · {active.name ?? `Fichier local ${active.source_id}`}
        {active.declared_version && ` · version déclarée ${active.declared_version}`}{active.confirmed_at && ` · confirmée le ${textDate(active.confirmed_at)}`}.</p>}
      {!!active?.blocked_questions?.length && <p className="hint">Correction suspendue dans la version confirmée · {active.blocked_questions.join(', ')}.</p>}
      {!!active?.document_roles.length && <details><summary>Pièces associées à la version confirmée</summary><ul className="plain-list">
        {active.document_roles.map((link, index) => {
          const file = documents.find(doc => doc.id === link.file_id);
          const pages = link.pages.map(id => (file?.page_ids?.indexOf(id) ?? -1) + 1).filter(Boolean);
          return <li key={index}>{referenceRoles.find(role => role.id === link.role)?.label} · <a className="text-link" href={originalLink(link.file_id)} download>
            {link.name ?? file?.name ?? `Fichier local ${link.file_id}`}</a>{pages.length > 0 && ` · pages ${pages.join(', ')}`}
            {link.section && ` · ${link.section}`}{!!link.questions?.length && ` · questions ${link.questions.join(', ')}`}</li>;
        })}
      </ul></details>}
      <div className="row"><label className="file-picker compact"><FileUp size={17}/> Déposer un barème JSON
        <input type="file" aria-label="Fichier de barème JSON structuré" accept="application/json,.json" disabled={action.loading}
          onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = '';
            if (file) void action.run(async () => {
              setPreview(await api<StructuredRubricPreview>(path, 'POST', fileForm(file))); refresh();
            }, 'Fichier contrôlé localement. Relisez l’aperçu.');
          }}/></label>
        {!!stored.length && <label>Barèmes JSON déposés<select aria-label="Barèmes JSON déposés" value={preview?.source_id ?? ''} disabled={action.loading} onChange={event => {
          const sourceId = Number(event.target.value);
          if (sourceId) void action.run(async () => setPreview(await api<StructuredRubricPreview>(`${path}/${sourceId}`)));
          else setPreview(undefined);
        }}><option value="">Sélectionner un original</option>{stored.map(doc => <option key={doc.id} value={doc.id}>
          {doc.name} · local {doc.id}{doc.id === active?.source_id ? ' · actif' : ''}
        </option>)}</select></label>}
        {preview && <button type="button" className="small" disabled={action.loading} onClick={() =>
          void action.run(async () => setPreview(await api<StructuredRubricPreview>(`${path}/${preview.source_id}`)))}>Actualiser l’aperçu</button>}
      </div>
      <Feedback {...action}/>
      {preview && <Preview preview={preview} active={assessment} onPrepare={prepare}/>}
      {draft && <>
        <p>Barème du brouillon · {stored.find(doc => doc.id === draft.source_id)?.name ?? `Fichier local ${draft.source_id}`}.
          Vérifiez les textes et les crédits dans le barème et les références par question ci-dessous.</p>
        <DocumentRoles documents={pedagogicalDocs} draft={draft} questions={questions} onChange={document_roles => {
          const arbitrations = Object.fromEntries(Object.entries(draft.arbitrations).map(([scope, decision]) => [scope,
            decision.file_id && !document_roles.some(link => link.file_id === decision.file_id) ? { ...decision, file_id: undefined } : decision]));
          onChange({ ...draft, confirmed: false, document_roles, arbitrations });
        }}/>
        <Arbitrations key={draft.source_id} documents={pedagogicalDocs} questions={questions}
          draft={draft} findings={findings} stale={findingsStale} onChange={arbitrations => onChange({ ...draft, confirmed: false, arbitrations })}/>
        <label className="check"><input type="checkbox" checked={draft.allow_cross_question_evidence ?? false}
          onChange={event => onChange({ ...draft, confirmed: false, allow_cross_question_evidence: event.target.checked })}/>
          Autoriser les renvois vérifiés entre questions pour ce barème</label>
        <label className="check"><input type="checkbox" checked={draft.confirmed}
          onChange={event => onChange({ ...draft, confirmed: event.target.checked })}/>
          Je confirme avoir relu le barème, les règles et les références retenues</label>
      </>}
    </div>
  </Section>;
}
