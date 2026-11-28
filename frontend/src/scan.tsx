import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from 'react';
import { Contrast, Focus, Maximize, Minus, Plus, RotateCw } from 'lucide-react';
import { apiRoot } from './api.ts';
import { rotateBox } from './logic.ts';
import { ScanDrawingForm } from './scan-drawing.tsx';
import { adjustBox, coordinatesBox, scanSourceBox } from './scan-geometry.ts';
import { Empty, Tag } from './ui.tsx';
import type { Box, Page, Region } from './types.ts';
import './scan-interaction.css';

function styleBox([x, y, w, h]: Box): CSSProperties {
  return { left: `${100 * x}%`, top: `${100 * y}%`, width: `${100 * w}%`, height: `${100 * h}%` };
}
type Drawing = { key: string; mode: 'region' | 'mask'; initial?: Box; complete: (box: Box) => void; cancel: () => void };
type Point = [number, number];
const arrowKeys = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'];
const zoomAt = (value: number, step: number) => Math.min(400, Math.max(50, value + step * 25));
const rawCoordinates = (box: Box) => box.map(value => String(Math.round(value * 100000) / 1000));

function rectangle(begin: Point, end: Point): Box {
  return [Math.min(begin[0], end[0]), Math.min(begin[1], end[1]), Math.abs(begin[0] - end[0]), Math.abs(begin[1] - end[1])];
}

function position(event: PointerEvent<HTMLElement>): Point {
  const rect = event.currentTarget.getBoundingClientRect();
  return [Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)), Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height))];
}
export function Scan({ pages, page, regions, region, onPage, onRegion, drawing, previewCopy, previewDraft, masks = [], rotating, onRotate }: {
  pages: Page[]; page?: Page; regions: Region[]; region?: Region; onPage: (id: number) => void; onRegion: (region: Region) => void;
  drawing?: Drawing; previewCopy?: number; previewDraft?: boolean; masks?: Box[]; rotating?: boolean; onRotate?: () => void;
}) {
  const [zoom, setZoom] = useState(100);
  const [contrast, setContrast] = useState(false);
  const [gesture, setGesture] = useState<{ key: string; pointer: number; start: Point; current: Point }>();
  const [coordinates, setCoordinates] = useState<{ key: string; values: string[]; error: string }>();
  const [preview, setPreview] = useState(false);
  const viewport = useRef<HTMLDivElement>(null);
  const pan = useRef<{ pointer: number; x: number; y: number; left: number; top: number }>(undefined);
  const hasPage = Boolean(page);
  useEffect(() => {
    const frame = viewport.current;
    if (!frame) return;
    function zoomWheel(event: WheelEvent) {
      if (!event.ctrlKey || !event.deltaY) return;
      event.preventDefault();
      setZoom(value => zoomAt(value, -Math.sign(event.deltaY)));
    }
    frame.addEventListener('wheel', zoomWheel, { passive: false });
    return () => frame.removeEventListener('wheel', zoomWheel);
  }, [hasPage]);
  if (!page) return <Empty title="Aucune page dans cette copie"/>;
  const rotation = page.rotation ?? 0;
  const turned = rotation === 90 || rotation === 270;
  const draft = coordinates && coordinates.key === drawing?.key ? coordinates : undefined;
  const pointer = gesture && gesture.key === drawing?.key ? gesture : undefined;
  const values = draft?.values ?? rawCoordinates(drawing?.initial ? rotateBox(drawing.initial, rotation) : [.1, .1, .3, .2]);
  const box = coordinatesBox(values);
  const indicator = pointer ? rectangle(pointer.start, pointer.current) : box;
  const previewVisible = preview && previewCopy !== undefined && !drawing;
  function choosePage(id: number) {
    setPreview(false);
    onPage(id);
  }
  function finish(zone: Box | null) {
    if (!drawing) return;
    const sourceBox = zone && scanSourceBox(zone, rotation);
    if (!sourceBox) {
      setCoordinates({ key: drawing.key, values, error: 'La zone doit rester dans la page et mesurer plus de 0,6 % dans les deux dimensions.' });
      return;
    }
    drawing.complete(sourceBox);
  }
  function drawKeys(event: KeyboardEvent) {
    if (!drawing || event.altKey || event.ctrlKey || event.metaKey) return;
    if (![...arrowKeys, 'Enter', 'Escape'].includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.key === 'Escape') drawing.cancel();
    else if (event.key === 'Enter') finish(box);
    else if (box) setCoordinates({ key: drawing.key, values: rawCoordinates(adjustBox(box, event.key, event.shiftKey)), error: '' });
  }
  function viewKeys(event: KeyboardEvent<HTMLDivElement>) {
    if (event.target !== event.currentTarget || event.altKey || event.ctrlKey || event.metaKey) return;
    const frame = event.currentTarget;
    if (arrowKeys.includes(event.key)) {
      const offset = 48;
      frame.scrollBy(event.key === 'ArrowLeft' ? -offset : event.key === 'ArrowRight' ? offset : 0,
        event.key === 'ArrowUp' ? -offset : event.key === 'ArrowDown' ? offset : 0);
    } else if (event.key === 'PageUp' || event.key === 'PageDown') {
      const index = pages.findIndex(item => item.id === page?.id);
      const next = pages[index + (event.key === 'PageUp' ? -1 : 1)];
      if (next) choosePage(next.id);
    } else if (['+', '=', '-', '0'].includes(event.key)) {
      setZoom(value => event.key === '0' ? 100 : zoomAt(value, event.key === '-' ? -1 : 1));
    } else return;
    event.preventDefault();
    event.stopPropagation();
  }
  return <div className="scan-panel">
    <div className="scan-tools">
      <label className="screen-reader" htmlFor="scan-page">Page affichée</label>
      <select id="scan-page" value={page.id} onChange={e => choosePage(Number(e.target.value))}>
        {pages.map((p, index) => <option key={p.id} value={p.id}>Page {index + 1} / {pages.length}</option>)}
      </select>
      <button type="button" className="icon-button" aria-label="Réduire le zoom" title="Réduire le zoom" onClick={() => setZoom(value => zoomAt(value, -1))}><Minus size={17}/></button>
      <button type="button" className="small" aria-label={`Zoom ${zoom}%, revenir à 100 %`} title="Revenir à 100 %" onClick={() => setZoom(100)}>{zoom}%</button>
      <button type="button" className="icon-button" aria-label="Agrandir" title="Agrandir" onClick={() => setZoom(value => zoomAt(value, 1))}><Plus size={17}/></button>
      {onRotate && <button type="button" className="icon-button" aria-label="Tourner la page" title="Tourner la page" disabled={rotating || !!drawing || previewVisible} onClick={onRotate}><RotateCw size={17}/></button>}
      <button type="button" className="icon-button" aria-pressed={contrast} aria-label="Contraste renforcé" title="Contraste renforcé" onClick={() => setContrast(value => !value)}><Contrast size={17}/></button>
      {previewCopy !== undefined && <button type="button" className="small" disabled={!!drawing} aria-pressed={previewVisible} onClick={() => setPreview(value => !value)}><Focus size={16}/>{previewVisible ? 'Vue de travail' : previewDraft ? 'Aperçu du brouillon de masque' : 'Aperçu transmis'}</button>}
      <a className="button icon-button" aria-label="Ouvrir la page source" title="Ouvrir la page source" href={`${apiRoot}/pages/${page.id}/image`} target="_blank" rel="noreferrer"><Maximize size={16}/></a>
    </div>
    {drawing && <ScanDrawingForm key={drawing.key} mask={drawing.mode === 'mask'} values={values} error={draft?.error ?? ''}
      change={next => setCoordinates({ key: drawing.key, values: next, error: '' })} apply={() => finish(box)} cancel={drawing.cancel}/>}
    {previewVisible && previewDraft && <div className="scan-hint" role="status">Brouillon de masque à vérifier avant envoi.</div>}
    <div className="screen-reader" id="scan-view-keys">Flèches pour défiler. Page précédente et Page suivante pour changer de page. Plus, moins ou zéro pour régler le zoom.</div>
    <div className="scan-viewport" ref={viewport} role="region" aria-label="Visionneuse du scan" aria-describedby="scan-view-keys" tabIndex={0}
      onKeyDown={viewKeys} onPointerDown={event => {
        if (drawing || event.pointerType !== 'mouse' || event.button !== 0 || (event.target instanceof Element && event.target.closest('button, a'))) return;
        const frame = event.currentTarget;
        pan.current = { pointer: event.pointerId, x: event.clientX, y: event.clientY, left: frame.scrollLeft, top: frame.scrollTop };
        frame.setPointerCapture(event.pointerId);
      }} onPointerMove={event => {
        const anchor = pan.current;
        if (!anchor || anchor.pointer !== event.pointerId) return;
        event.currentTarget.scrollTo(anchor.left + anchor.x - event.clientX, anchor.top + anchor.y - event.clientY);
      }} onLostPointerCapture={() => { pan.current = undefined; }}>
      <div className="scan-paper" style={{ width: `${zoom}%`, aspectRatio: (turned ? page.height / page.width : page.width / page.height) || 0.707 }}>
        <img key={`${page.id}-${previewVisible}`} draggable={false} className={contrast && !previewVisible ? 'contrast' : ''} alt={`Scan de la page ${page.number}`}
          src={previewVisible ? `${apiRoot}/copies/${previewCopy}/masked/${page.id}` : `${apiRoot}/pages/${page.id}/image?w=1600`}
          style={{
            width: turned ? `${(page.width / page.height) * 100}%` : '100%',
            height: turned ? `${(page.height / page.width) * 100}%` : '100%',
            transform: `translate(-50%, -50%) rotate(${rotation}deg)`,
          }}/>
        {!previewVisible && <>
          {masks.map((box, index) => <div key={index} className="scan-mask" style={styleBox(rotateBox(box, rotation))}/>)}
          {regions.filter(item => item.page_id === page.id).map(item => <button type="button" key={item.id} style={styleBox(rotateBox(item.box, rotation))}
            className={'scan-region' + (item.id === region?.id ? ' active' : '') + ((item.contradiction || item.issue && !item.validated) ? ' uncertain' : '')}
            aria-label={`Sélectionner la région ${item.question || item.id}`} aria-pressed={item.id === region?.id}
            disabled={!!drawing} onClick={() => onRegion(item)}/>)}
          {drawing && <div className="scan-drawing" role="group" aria-label="Tracer au clavier sur la page" aria-describedby="scan-drawing-hint"
          tabIndex={0} onKeyDown={drawKeys} onPointerDown={event => {
            if (!event.isPrimary || event.button !== 0) return;
            event.currentTarget.setPointerCapture(event.pointerId);
            const point = position(event);
            setGesture({ key: drawing.key, pointer: event.pointerId, start: point, current: point });
          }} onPointerMove={event => { if (pointer?.pointer === event.pointerId) setGesture({ ...pointer, current: position(event) }); }}
          onPointerCancel={() => setGesture(undefined)}
          onPointerUp={event => {
            if (pointer?.pointer !== event.pointerId) return;
            setGesture(undefined);
            finish(rectangle(pointer.start, position(event)));
          }}>{indicator && <div className="scan-draft" style={styleBox(indicator)}/>}</div>}
        </>}
      </div>
    </div>
    <div className="scan-caption"><span>{page.name} · p. {page.number}</span>{Boolean(page.blank) && <Tag tone="warn">Présumée blanche</Tag>}</div>
  </div>;
}
