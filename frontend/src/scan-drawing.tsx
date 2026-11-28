import type { KeyboardEvent } from 'react';

export function ScanDrawingForm({ mask, values, error, change, apply, cancel }: {
  mask: boolean; values: string[]; error: string; change: (values: string[]) => void; apply: () => void; cancel: () => void;
}) {
  function handleKey(event: KeyboardEvent<HTMLFormElement>) {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    cancel();
  }
  return <form className="scan-drawing-form" onKeyDown={handleKey} onSubmit={event => { event.preventDefault(); apply(); }} noValidate>
    <p className="hint" id="scan-coordinates-hint">Tracez {mask ? 'le masque' : 'la région'} sur l’image ou indiquez ses coordonnées depuis le coin supérieur gauche de la page affichée.</p>
    <div className="scan-coordinate-fields">
      {['X (%)', 'Y (%)', 'Largeur (%)', 'Hauteur (%)'].map((label, index) => <label key={label}>{label}
        <input type="number" min={0} max={100} step="any" inputMode="decimal" autoFocus={index === 0} required
          value={values[index]} aria-describedby={error ? 'scan-coordinates-error' : 'scan-coordinates-hint'} aria-invalid={Boolean(error)}
          onChange={event => change(values.map((value, offset) => index === offset ? event.target.value : value))}/>
      </label>)}
    </div>
    {error && <p id="scan-coordinates-error" className="scan-coordinates-error" role="alert">{error}</p>}
    <div className="row"><button type="submit" className="small primary">Appliquer la zone</button>
      <button type="button" className="small" onClick={cancel}>Annuler</button></div>
    <p className="hint" id="scan-drawing-hint">Sur l’image, les flèches déplacent la zone. Maj + flèche la redimensionne. Entrée applique la zone.</p>
  </form>;
}
