import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { AlertCircle, ArrowDownToLine, ChevronRight, CircleCheck, LoaderCircle } from 'lucide-react';
import { ApiError, api, errorText } from './api.ts';

export function useCibleReparation(active = true) {
  const cible = new URLSearchParams(location.hash.split('?')[1]).get('cible');
  useEffect(() => {
    if (active && cible) document.getElementById(`regler-${cible}`)?.focus();
  }, [active, cible]);
  return cible;
}

type ResourceKey = { path: string };

type ResourceSnapshot<T> = {
  key: ResourceKey;
  data?: T;
  json?: string;
  error: string;
  stale: number;
  disconnectedSince?: number;
};

export function useResource<T>(path: string | undefined, interval?: number, refreshOnVisible = Boolean(interval)) {
  const key = useMemo(() => path ? { path } : undefined, [path]);
  const [snapshot, setSnapshot] = useState<ResourceSnapshot<T>>();
  const dernierResultat = useRef<ResourceSnapshot<T>>(undefined);
  const relire = useRef<() => void>(undefined);
  const refresh = useCallback(() => relire.current?.(), []);
  useEffect(() => {
    if (!key) return;
    const ressource = key;
    const controller = new AbortController();
    let timer: number | undefined;
    let charge = false;
    let relance = false;
    const visible = () => document.visibilityState === 'visible';

    function publier(evoluer: (previous?: ResourceSnapshot<T>) => ResourceSnapshot<T>) {
      const previous = dernierResultat.current?.key === ressource ? dernierResultat.current : undefined;
      const nouveau = evoluer(previous);
      if (nouveau !== previous) {
        dernierResultat.current = nouveau;
        setSnapshot(nouveau);
      }
    }

    async function load() {
      clearTimeout(timer);
      if (controller.signal.aborted || (refreshOnVisible && !visible())) return;
      if (charge) { relance = true; return; }
      charge = true;
      relance = false;
      try {
        const data = await api<T>(ressource.path, 'GET', undefined, controller.signal);
        if (controller.signal.aborted) return;
        const json = JSON.stringify(data);
        publier(previous => {
          const same = previous && previous.json === json;
          if (same && !previous.error) return previous;
          return { key: ressource, data: same ? previous.data : data, json, error: '', stale: 0 };
        });
      } catch (problem) {
        if (controller.signal.aborted) return;
        const error = errorText(problem);
        const inaccessible = problem instanceof ApiError && (problem.status === 0 || problem.status >= 500);
        const heure = Date.now();
        publier(courant => {
          const stale = inaccessible ? Math.min(2, (courant?.stale ?? 0) + 1) : 0;
          if (courant && courant.error === error && courant.stale === stale) return courant;
          return { ...courant, key: ressource, error, stale, disconnectedSince: inaccessible ? courant?.disconnectedSince ?? heure : undefined };
        });
      } finally {
        charge = false;
        if (!controller.signal.aborted && (!refreshOnVisible || visible())) {
          if (relance) void load();
          else if (interval) timer = window.setTimeout(() => void load(), interval);
        }
      }
    }

    const reveil = () => {
      if (visible()) void load();
      else clearTimeout(timer);
    };
    relire.current = () => void load();
    if (refreshOnVisible) document.addEventListener('visibilitychange', reveil);
    void load();
    return () => {
      relire.current = undefined;
      controller.abort();
      clearTimeout(timer);
      if (refreshOnVisible) document.removeEventListener('visibilitychange', reveil);
    };
  }, [key, interval, refreshOnVisible]);
  const courant = snapshot?.key === key ? snapshot : undefined;
  return { data: courant?.data, error: courant?.error ?? '', stale: courant?.stale ?? 0,
    disconnectedSince: courant?.disconnectedSince, refresh };
}
export function useAction() {
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const run = useCallback(async (action: () => Promise<void>, success = '') => {
    setLoading(true); setError(''); setMessage('');
    try { await action(); setMessage(success); }
    catch (problem) { setError(errorText(problem)); }
    finally { setLoading(false); }
  }, []);
  return { loading, message, error, run, setError };
}
export function Feedback({ error, message }: { error?: string; message?: string }) {
  return error ? <div className="notice danger" role="alert"><AlertCircle size={17}/><span>{error}</span></div>
    : message ? <div className="notice success" role="status"><CircleCheck size={17}/><span>{message}</span></div> : null;
}
export function Loading() {
  return <div className="empty inline" role="status"><LoaderCircle className="spin" size={19}/> Chargement de l’atelier…</div>;
}
export function Empty({ title, description, children }: { title: string; description?: string; children?: ReactNode }) {
  return <div className="empty"><strong>{title}</strong>{description && <p>{description}</p>}{children}</div>;
}
export function ButtonLink({ to, children, primary = false }: { to: string; children: ReactNode; primary?: boolean }) {
  return <a className={primary ? 'button primary' : 'button'} href={'#' + to}>{children}</a>;
}
export function Download({ url, children }: { url: string; children: ReactNode }) {
  return <a className="button" href={url} download><ArrowDownToLine size={17}/>{children}</a>;
}
export function Heading({ title, subtitle, actions, eyebrow }: { title: string; subtitle?: string; actions?: ReactNode; eyebrow?: ReactNode }) {
  return <header className="heading">
    <div>{eyebrow && <div className="breadcrumb">{eyebrow}</div>}<h1>{title}</h1>{subtitle && <p>{subtitle}</p>}</div>
    {actions && <div className="row heading-actions">{actions}</div>}
  </header>;
}
export function Section({ title, children, actions, className = '' }: { title: string; children: ReactNode; actions?: ReactNode; className?: string }) {
  return <section className={'card ' + className}><div className="card-heading"><h2>{title}</h2>{actions}</div>{children}</section>;
}
export function ListLink({ to, children, details }: { to: string; children: ReactNode; details?: ReactNode }) {
  return <a className="list-link" href={'#' + to}><span>{children}</span>{details && <span className="details">{details}</span>}<ChevronRight size={18}/></a>;
}
export function Tag({ children, tone = '' }: { children: ReactNode; tone?: string }) {
  return <span className={'tag ' + tone}>{children}</span>;
}
