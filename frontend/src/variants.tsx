import { useEffect, useState, type PointerEvent } from 'react';
import { ScanLine } from 'lucide-react';
import { api, apiRoot } from './api.ts';
import { formatScore, textDate } from './logic.ts';
import { Feedback, Tag, useAction, useResource } from './ui.tsx';
import type { Box, Job, Page, Region } from './types.ts';

type Variant = {
  id: number;
  created_at?: string;
  parameters: { rotation: number; contrast: number; deskew: number; crop?: Box | null };
  geometry: { width: number; height: number };
};

export function PageVariants({ page, region, applySelection }: {
  page: Page; region?: Region; applySelection: (variantId: number, box: Box) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [rotation, setRotation] = useState(0);
  const [contrast, setContrast] = useState(1);
  const [deskew, setDeskew] = useState(0);
  const [crop, setCrop] = useState(false);
  const [selection, setSelection] = useState<{variant: number; region: string}>();
  const [start, setStart] = useState<[number, number]>();
  const [box, setBox] = useState<Box>();
  const relative = (event: PointerEvent<HTMLElement>): [number, number] => {
    const frame = event.currentTarget.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (event.clientX - frame.left) / frame.width)),
      Math.min(1, Math.max(0, (event.clientY - frame.top) / frame.height))];
  };
  const rectangle = (first: [number, number], last: [number, number]): Box => [
    Math.min(first[0], last[0]), Math.min(first[1], last[1]), Math.abs(first[0] - last[0]), Math.abs(first[1] - last[1]),
  ];
  const [jobId, setJobId] = useState<Job['id']>();
  const action = useAction();
  const endpoint = `/pages/${page.id}/variants`;
  const resource = useResource<Variant[]>(open ? endpoint : undefined);
  const status = useResource<Job>(jobId === undefined ? undefined : `/jobs/${jobId}`, 1200);
  const [job, setJob] = useState<Job>();
  const selectedRegion = region?.page_id === page.id ? region : undefined;
  useEffect(() => {
    const result = status.data;
    if (!result || result.id !== jobId) return;
    if (['succeeded', 'failed', 'cancelled'].includes(result.state)) {
      setJob(result);
      setJobId(undefined);
      if (result.state === 'succeeded') resource.refresh();
    }
  // A terminal job refreshes the matching page's derivatives once.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status.data, jobId]);
  return <details className="studio-pane optional-panel" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><ScanLine size={17}/> Aperçus d’image ajustés</summary>
    <form className="form-stack" onSubmit={event => {
      event.preventDefault();
      void action.run(async () => {
        const result = await api<Job>(endpoint, 'POST', { rotation, contrast, deskew, crop: crop ? selectedRegion?.box ?? null : null });
        setJobId(result.id); setJob(result);
      });
    }}>
      <p className="hint">Comparez la page ajustée au scan source. La délimitation sur un aperçu est reportée dans le repère du scan intégral.</p>
      <div className="fields">
        <label>Rotation<select aria-label="Rotation de l’aperçu" value={rotation} onChange={e => setRotation(Number(e.target.value))}>
          {[0, 90, 180, 270].map(angle => <option key={angle} value={angle}>{angle}°</option>)}
        </select></label>
        <label>Contraste<input type="number" aria-label="Contraste de l’aperçu" min=".75" max="1.5" step=".05" value={contrast} required onChange={e => setContrast(Number(e.target.value))}/></label>
        <label>Redressement (°)<input type="number" aria-label="Redressement de l’aperçu" min="-10" max="10" step=".5" value={deskew} required onChange={e => setDeskew(Number(e.target.value))}/></label>
      </div>
      {selectedRegion && <label className="check"><input type="checkbox" checked={crop} onChange={e => setCrop(e.target.checked)}/> Recadrer sur la région sélectionnée</label>}
      <button type="submit" disabled={action.loading || jobId !== undefined}>Préparer l’aperçu ajusté</button>
      {job && <Tag tone={job.state === 'succeeded' ? 'ready' : job.state === 'failed' ? 'warn' : ''}>
        {job.state === 'succeeded' ? 'Aperçu prêt' : job.state === 'failed' ? 'Préparation échouée' : job.state === 'cancelled' ? 'Préparation annulée' : 'Préparation en file'}
      </Tag>}
      <Feedback error={action.error || job?.error || resource.error || status.error}/>
      {resource.data?.map(variant => <div className="row" key={variant.id}>
        <a className="text-link" href={`${apiRoot}${endpoint}/${variant.id}/image`} target="_blank" rel="noreferrer">Ouvrir l’aperçu {variant.id} ↗</a>
        {selectedRegion && <button type="button" onClick={() => {
          setSelection({variant: variant.id, region: selectedRegion.id}); setBox(undefined);
        }}>Délimiter la région dans cet aperçu</button>}
        <span className="hint">{variant.geometry.width} × {variant.geometry.height} px · {variant.parameters.rotation}° · contraste {formatScore(variant.parameters.contrast)}{variant.parameters.crop ? ' · recadré' : ''}{variant.created_at ? ' · ' + textDate(variant.created_at) : ''}</span>
      </div>)}
      {selection && selectedRegion?.id === selection.region && <>
        <p>Tracez la nouvelle limite de la région sur l’aperçu, puis confirmez.</p>
        <div aria-label="Tracer sur l’aperçu" style={{position: 'relative', width: '100%', touchAction: 'none', cursor: 'crosshair'}}
          onPointerDown={event => { event.currentTarget.setPointerCapture(event.pointerId); setStart(relative(event)); setBox(undefined); }}
          onPointerMove={event => { if (start) setBox(rectangle(start, relative(event))); }}
          onPointerUp={event => { if (start) setBox(rectangle(start, relative(event))); setStart(undefined); }}
          onPointerCancel={() => {setStart(undefined); setBox(undefined);}}>
          <img draggable={false} alt="Aperçu pour délimitation" style={{display: 'block', width: '100%'}}
            src={`${apiRoot}${endpoint}/${selection.variant}/image`}/>
          {box && <span className="scan-draft" style={{position:'absolute', pointerEvents:'none',
            left:`${box[0]*100}%`, top:`${box[1]*100}%`, width:`${box[2]*100}%`, height:`${box[3]*100}%`}}/>}
        </div>
        <button type="button" disabled={!box || box[2] < .01 || box[3] < .01 || action.loading} onClick={() => {
          if (!box) return;
          void action.run(async () => { await applySelection(selection.variant, box); setSelection(undefined); setBox(undefined); },
            'Région reportée sur la page intégrale.');
        }}>Confirmer le nouveau cadre</button>
      </>}
    </form>
  </details>;
}
