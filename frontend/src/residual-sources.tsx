import { useState } from 'react';
import { api, apiRoot } from './api.ts';
import { textDate } from './logic.ts';
import { Feedback, Section, useAction } from './ui.tsx';

type ResidualSource = {
  id: number;
  assessment_id: number | null;
  date: string;
  retired_sources: string[];
  retained_page_ids: number[];
  rasterized_page_ids: number[];
  blockers: string[];
  preview_token: string | null;
};

const path = '/privacy/residual-sources';

export function ResidualSources() {
  const action = useAction();
  const [entries, setEntries] = useState<ResidualSource[]>();
  const [selected, setSelected] = useState<number>();
  const [external, setExternal] = useState(false);
  const [replacement, setReplacement] = useState(false);
  const [receipt, setReceipt] = useState<{ cleanup_pending: boolean }>();

  function select(id?: number) {
    setSelected(id);
    setExternal(false);
    setReplacement(false);
  }

  return <Section title="Sources de dossiers dissociés">
    <div className="form-stack">
      <p>Retrouvez les sources partagées conservées après une dissociation et vérifiez si les pages voisines peuvent être conservées séparément.</p>
      <button type="button" disabled={action.loading} onClick={() => void action.run(async () => {
        select();
        setEntries(await api<ResidualSource[]>(path));
      })}>Inventorier les sources conservées</button>
      {entries?.length === 0 && <p>Aucune source active retrouvée dans les reçus de dissociation.</p>}
      {entries?.map(entry => <div key={entry.id} className="form-stack">
        <h3>Dissociation du {textDate(entry.date)}{entry.assessment_id !== null && <> · <a href={`#/evaluations/${entry.assessment_id}`}>Évaluation {entry.assessment_id}</a></>}</h3>
        <ul>{entry.retired_sources.map(digest => <li key={digest}><code className="reference-text">{digest}</code></li>)}</ul>
        {!!entry.blockers.length && <ul>{entry.blockers.map(reason => <li key={reason}>{reason}</li>)}</ul>}
        {entry.preview_token && selected !== entry.id && <button type="button" disabled={action.loading} onClick={() => select(entry.id)}>Examiner la séparation</button>}
        {entry.preview_token && selected === entry.id && <>
          <p>Pages voisines à conserver. Vérifiez leur contenu et leur attribution avant de continuer.</p>
          <ul>{entry.retained_page_ids.map(id => <li key={id}>
            <a href={`${apiRoot}/pages/${id}/image`} target="_blank" rel="noreferrer">Voir la page {id}</a>
            {entry.rasterized_page_ids.includes(id) && ' · image intégrale conservée'}
          </li>)}</ul>
          {entry.rasterized_page_ids.length > 0 && <p>Les PDF sont remplacés par les JPEG intégraux déjà préparés. Leurs couches texte, objets vectoriels et métadonnées seront perdus. Vérifiez que la résolution de préparation suffit pour les dossiers voisins.</p>}
          <label className="check"><input type="checkbox" checked={external} disabled={action.loading} onChange={event => setExternal(event.target.checked)}/>J’ai pris en compte les archives, téléchargements et impressions conservés hors de l’Atelier.</label>
          <label className="check"><input type="checkbox" checked={replacement} disabled={action.loading} onChange={event => setReplacement(event.target.checked)}/>J’ai vérifié les pages voisines et j’autorise le retrait définitif des sources listées.</label>
          <button type="button" className="danger-text" disabled={!external || !replacement || action.loading} onClick={() => {
            if (!window.confirm('Confirmer la séparation du lot et le retrait définitif des sources listées ?')) return;
            setReceipt(undefined);
            void action.run(async () => {
              const result = await api<{ cleanup_pending: boolean }>(`${path}/${entry.id}/purge`, 'POST', {
                preview_token: entry.preview_token, acknowledge_external: true, acknowledge_source_changes: true,
              });
              setReceipt(result);
              select();
              setEntries(await api<ResidualSource[]>(path));
            });
          }}>Retirer définitivement ces sources</button>
        </>}
      </div>)}
      {receipt && <p role="status">{receipt.cleanup_pending ? 'Séparation enregistrée. Le nettoyage des fichiers reste en attente. Redémarrez l’Atelier pour réessayer.' : 'Sources actives retirées.'} Les archives antérieures sont bloquées à la restauration.</p>}
      <Feedback {...action}/>
    </div>
  </Section>;
}
