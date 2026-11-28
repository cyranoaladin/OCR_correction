import { useCallback, useEffect, useRef, useState } from 'react';
import { sortedIssues } from './logic.ts';
import type { Box, Copy, CopyData, Page, Region } from './types.ts';

type ZoneEdition = Partial<Pick<Copy, 'regions' | 'annotations' | 'masks'>>;
type OptionsRegions = {
  initial: CopyData;
  server: CopyData;
  copy: Copy;
  edit: (edition: ZoneEdition) => void;
  cible: string | null;
  currentMode: string;
  persist: () => Promise<boolean>;
};

export function useCopyRegions({ initial, server, copy, edit, cible, currentMode, persist }: OptionsRegions) {
  const [pageId, setPageId] = useState(() => {
    const ciblePage = Number(new URLSearchParams(location.hash.split('?')[1]).get('page'));
    return initial.pages.find(page => page.id === ciblePage)?.id ?? initial.pages[0]?.id;
  });
  const [selectedId, setSelectedId] = useState<string | undefined>(initial.copy.regions[0]?.id);
  const [question, setQuestion] = useState(() => new URLSearchParams(location.hash.split('?')[1]).get('question') ?? '');
  const [drawing, setDrawing] = useState<{ key: string; kind: 'add' | 'move' | 'mask'; page: number; rotation: number;
    region?: string; origin?: HTMLElement }>();
  const drawingCount = useRef(0);
  const [privacy, setPrivacy] = useState(cible === 'masquage');
  const [undo, setUndo] = useState<{ regions: Region[]; reanchor?: { ids: string[]; source: string; target: string } }[]>([]);
  const selected = copy.regions.find(region => region.id === selectedId);
  const page = server.pages.find(page => page.id === pageId) ?? server.pages[0];
  const masks = copy.masks ?? [];
  const repairPage = Number(new URLSearchParams(location.hash.split('?')[1]).get('page'));
  const repairRoute = useRef<{ cible: string | null; page: number; mode: string }>(undefined);
  useEffect(() => {
    const previous = repairRoute.current;
    if (previous?.cible === cible && previous.page === repairPage && previous.mode === currentMode) return;
    repairRoute.current = { cible, page: repairPage, mode: currentMode };
    if (cible === 'masquage') setPrivacy(true);
    if (repairPage && server.pages.some(item => item.id === repairPage)) {
      setPageId(repairPage);
      setSelectedId(copy.regions.find(item => item.page_id === repairPage)?.id);
    }
    setDrawing(undefined);
  }, [cible, repairPage, currentMode, copy.regions, server.pages]);
  const openPage = useCallback((id: number) => {
    setDrawing(undefined);
    setPageId(id);
    setSelectedId(copy.regions.find(item => item.page_id === id)?.id);
  }, [copy.regions]);
  const choose = useCallback((region: Region) => { setDrawing(undefined); setPageId(region.page_id); setSelectedId(region.id); }, []);
  function regions(items: Region[]) {
    setUndo(stack => [...stack.slice(-24), { regions: copy.regions }]);
    edit({ regions: items });
  }
  function mergeRegions(items: Region[], source: string, target: string) {
    const ids = copy.annotations.filter(item => item.region_id === source).map(item => item.id);
    setUndo(stack => [...stack.slice(-24), { regions: copy.regions, reanchor: { ids, source, target } }]);
    edit({ regions: items, annotations: copy.annotations.map(item =>
      ids.includes(item.id) ? { ...item, region_id: target } : item) });
  }
  function changeRegion(region: Region) { regions(copy.regions.map(item => item.id === region.id ? region : item)); }
  const cancelDrawing = useCallback(() => {
    const origin = drawing?.origin;
    setDrawing(undefined);
    if (origin?.isConnected) origin.focus({ preventScroll: true });
  }, [drawing]);
  function startDrawing(kind: NonNullable<typeof drawing>['kind']) {
    if (drawing?.kind === kind) { cancelDrawing(); return; }
    if (!page || (kind === 'move' && selected?.page_id !== page.id)) return;
    const origin = document.activeElement;
    setDrawing({ key: String(++drawingCount.current), kind, page: page.id, rotation: page.rotation ?? 0,
      region: kind === 'move' ? selected?.id : undefined, origin: origin instanceof HTMLElement ? origin : undefined });
  }
  function draw(box: Box) {
    if (!drawing || !page || drawing.page !== page.id || drawing.rotation !== (page.rotation ?? 0)) return;
    if (drawing.kind === 'mask') {
      const previous = masks.find(mask => mask.page_id === page.id);
      edit({ masks: [...masks.filter(mask => mask.page_id !== page.id), { page_id: page.id, boxes: [...previous?.boxes ?? [], box], approved: false }] });
    } else if (drawing.kind === 'move') {
      if (selected && drawing.region === selected.id && selected.page_id === page.id) {
        changeRegion({ ...selected, box, validated: false, variant_id: null });
      }
    } else {
      const region: Region = { id: crypto.randomUUID(), page_id: page.id, text: '', kind: 'text', question, box, validated: false };
      regions([...copy.regions, region]); choose(region);
    }
    cancelDrawing();
  }
  function annulerRegions() {
    const previous = undo.at(-1);
    if (!previous) return;
    const anchors = previous.reanchor;
    edit({ regions: previous.regions, ...(anchors ? { annotations: copy.annotations.map(item =>
      anchors.ids.includes(item.id) && item.region_id === anchors.target ? { ...item, region_id: anchors.source } : item) } : {}) });
    setUndo(stack => stack.slice(0, -1));
  }

  function remplacerPage(id: number) {
    setDrawing(undefined);
    setPageId(id);
    setSelectedId(undefined);
    setUndo([]);
  }

  function basculerMasquage() {
    setPrivacy(value => !value);
    setDrawing(undefined);
  }

  useCopyKeyboard({ pages: server.pages, page, regions: copy.regions, persist, selectedId,
    enTrainDeTracer: Boolean(drawing), cancelDrawing, choose, openPage });
  return {
    page, selected, question, setQuestion, drawing, privacy, setPrivacy, masks,
    openPage, choose, regions, mergeRegions, changeRegion, cancelDrawing, startDrawing, draw,
    basculerMasquage, annulerRegions, canUndo: undo.length > 0, remplacerPage, viderHistorique: () => setUndo([]),
  };
}

type OptionsClavier = {
  pages: Page[];
  page?: Page;
  regions: Region[];
  persist: () => Promise<boolean>;
  selectedId?: string;
  enTrainDeTracer: boolean;
  cancelDrawing: () => void;
  choose: (region: Region) => void;
  openPage: (id: number) => void;
};

function useCopyKeyboard({ pages, page, regions, persist, selectedId, enTrainDeTracer, cancelDrawing, choose, openPage }: OptionsClavier) {
  useEffect(() => {
    const listen = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') { event.preventDefault(); void persist(); return; }
      if (event.target instanceof HTMLElement && (event.target.matches('input, textarea, select') || event.target.isContentEditable)) return;
      if (event.key === 'Escape' && enTrainDeTracer) cancelDrawing();
      if (event.altKey && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
        const pending = sortedIssues(regions);
        if (!pending.length) return;
        const index = pending.findIndex(item => item.id === selectedId);
        const direction = event.key === 'ArrowDown' ? 1 : -1;
        const next = index < 0 ? (direction === 1 ? 0 : pending.length - 1) : (index + direction + pending.length) % pending.length;
        event.preventDefault();
        choose(pending[next]);
      }
      if (['ArrowLeft', 'ArrowRight'].includes(event.key) && page) {
        const index = pages.findIndex(item => item.id === page.id);
        const target = pages[index + (event.key === 'ArrowLeft' ? -1 : 1)];
        if (target) { event.preventDefault(); openPage(target.id); }
      }
    };
    window.addEventListener('keydown', listen);
    return () => window.removeEventListener('keydown', listen);
  }, [pages, page, persist, regions, selectedId, enTrainDeTracer, cancelDrawing, choose, openPage]);
}
