import { useState } from 'react';
import { ArrowDown, ArrowUp, Download, FileUp, Plus, Trash2 } from 'lucide-react';
import { Feedback, Section } from './ui.tsx';

const modeles = [
  'Accepter les méthodes équivalentes lorsque le raisonnement est justifié.',
  'Indiquer la page et le passage qui justifient chaque crédit proposé.',
  'Signaler les réponses illisibles ou incomplètes pour relecture.',
];

type Instruction = { id: string; texte: string };
const nouvelle = (texte = ''): Instruction => ({ id: crypto.randomUUID(), texte });

export function ConsignesCircuit({ initiales, actif, busy, sauvegarder, erreur, message, modifier }: {
  initiales: string[]; actif: boolean; busy: boolean; sauvegarder: (fichier: File) => void;
  erreur: string; message: string; modifier: (modifie: boolean) => void;
}) {
  const [lignes, setLignes] = useState(() => (initiales.length ? initiales : ['']).map(nouvelle));
  const [modele, setModele] = useState('');
  const instructions = lignes.map(item => item.texte.trim());
  const modifie = JSON.stringify(instructions) !== JSON.stringify(initiales.length ? initiales : ['']);
  const fichier = () => new File([JSON.stringify({ version: 1, instructions }, null, 2) + '\n'], 'consignes.json', { type: 'application/json' });

  function changer(suivantes: Instruction[]) {
    setLignes(suivantes);
    modifier(JSON.stringify(suivantes.map(item => item.texte.trim())) !== JSON.stringify(initiales.length ? initiales : ['']));
  }

  function deplacer(index: number, decalage: number) {
    const suivantes = [...lignes];
    const cible = index + decalage;
    [suivantes[index], suivantes[cible]] = [suivantes[cible], suivantes[index]];
    changer(suivantes);
  }

  function exporter() {
    const url = URL.createObjectURL(fichier());
    const lien = document.createElement('a');
    lien.href = url;
    lien.download = 'consignes.json';
    lien.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const valide = instructions.length > 0 && instructions.every(texte => texte.length > 0);
  return <div id="regler-consignes" tabIndex={-1}>
    <Section title="Consignes de vérification">
      <div className="form-stack">
        {actif ? <ol>{initiales.map((texte, index) => <li key={index}>{texte}</li>)}</ol>
          : <form className="form-stack" onSubmit={event => {
            event.preventDefault();
            if (valide && !busy) sauvegarder(fichier());
          }}>
            <ol className="form-stack circuit-instructions">
              {lignes.map((item, index) => <li key={item.id}>
                <label htmlFor={`consigne-${item.id}`}>Consigne {index + 1}</label>
                <textarea id={`consigne-${item.id}`} value={item.texte} rows={2} maxLength={4000} required disabled={busy}
                  onChange={event => changer(lignes.map(ligne => ligne.id === item.id ? { ...ligne, texte: event.target.value } : ligne))}/>
                <div className="row">
                  <button type="button" aria-label={`Monter la consigne ${index + 1}`} disabled={busy || index === 0} onClick={() => deplacer(index, -1)}><ArrowUp size={16}/></button>
                  <button type="button" aria-label={`Descendre la consigne ${index + 1}`} disabled={busy || index === lignes.length - 1} onClick={() => deplacer(index, 1)}><ArrowDown size={16}/></button>
                  <button type="button" aria-label={`Supprimer la consigne ${index + 1}`} disabled={busy || lignes.length === 1}
                    onClick={() => changer(lignes.filter(ligne => ligne.id !== item.id))}><Trash2 size={16}/></button>
                </div>
              </li>)}
            </ol>
            <div className="row">
              <button type="button" disabled={busy || lignes.length >= 100} onClick={() => changer([...lignes, nouvelle()])}><Plus size={16}/> Ajouter une consigne</button>
              <label>Modèle de consigne<select value={modele} disabled={busy || lignes.length >= 100} onChange={event => setModele(event.target.value)}>
                <option value="">Choisir un modèle</option>{modeles.map(texte => <option key={texte}>{texte}</option>)}
              </select></label>
              <button type="button" disabled={!modele || busy || lignes.length >= 100} onClick={() => {
                changer(lignes.length === 1 && !lignes[0].texte.trim() ? [nouvelle(modele)] : [...lignes, nouvelle(modele)]);
                setModele('');
              }}>Insérer le modèle</button>
            </div>
            <div className="row"><button type="submit" className="primary" disabled={busy || !valide || !modifie}>Enregistrer les consignes</button>
              {modifie && <button type="button" disabled={busy} onClick={() => changer((initiales.length ? initiales : ['']).map(nouvelle))}>Annuler les changements</button>}</div>
          </form>}
        <details className="details-block"><summary>Options avancées · JSON</summary>
          <div className="row">
            {!actif && <label className="file-picker compact"><FileUp size={16}/> Importer un JSON de consignes
              <input type="file" aria-label="Importer un JSON de consignes" accept=".json,application/json" disabled={busy} onChange={event => {
                const source = event.currentTarget.files?.[0];
                event.currentTarget.value = '';
                if (source) sauvegarder(source);
              }}/></label>}
            <button type="button" disabled={busy || !valide} onClick={exporter}><Download size={16}/> Exporter le JSON</button>
          </div>
        </details>
        <Feedback error={erreur} message={message}/>
      </div>
    </Section>
  </div>;
}
