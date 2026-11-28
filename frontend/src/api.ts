export const apiRoot = '/api/v1';

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}
function readableError(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail.map(issue => typeof issue === 'object' && issue && 'msg' in issue ? String(issue.msg) : String(issue)).join(' · ');
  }
  if (typeof detail === 'object' && detail && 'message' in detail) return String(detail.message);
  return '';
}
const keyedPosts = /^\/(?:backups(?:\/restores)?|students\/import|workspaces|assessments(?:\/\d+\/(?:copies|upload|documents|jobs|exports\/zip|assembly(?:\/draft(?:\/confirm)?)?))?|providers\/qualify|pages\/\d+\/variants|copies\/\d+\/(?:jobs|read-local|exports\/pdf|checks\/(?:python|math)|pages\/\d+\/identity-proposals\/jobs)|jobs\/\d+\/control)$/;
const keyedPap = /^\/pap\/\d+\/(?:documents(?:\/prepare|\/[a-f0-9]{32}\/(?:review|measures(?:\/[a-f0-9]{32})?|reassignment\/confirm|pages\/\d+\/ocr\/prepare))?|tasks\/[a-f0-9]{32}\/control|assessments\/\d+\/(?:students\/\d+|practical-group)\/confirm)$/;
const keyedOral = /^\/copies\/\d+\/oral-evidence\/[^/]+$/;
const keyedReading = /^\/reading-qualifications(?:\/\d+\/policies(?:\/disable)?|\/copies\/\d+\/(?:confirm|regions\/[^/?]+\/confirm-individually))?(?:\?workspace=\d+)?$/;

async function sha256(data: BufferSource): Promise<string> {
  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)), byte => byte.toString(16).padStart(2, '0')).join('');
}

async function pendingOperation(path: string, body: string | FormData | undefined) {
  const encoder = new TextEncoder();
  const fields = body instanceof FormData
    ? await Promise.all(Array.from(body, async ([name, value]) => [name, typeof value === 'string' ? value :
        [value.name, await sha256(await value.arrayBuffer())]]))
    : body;
  const slot = 'atelier-operation-' + await sha256(encoder.encode(JSON.stringify([path, fields])));
  const key = sessionStorage.getItem(slot) ?? crypto.randomUUID();
  sessionStorage.setItem(slot, key);
  return { key, finish: () => {
    if (sessionStorage.getItem(slot) === key) sessionStorage.removeItem(slot);
  }};
}

export async function api<T>(path: string, method = 'GET', data?: unknown, signal?: AbortSignal): Promise<T> {
  const headers = new Headers({ Accept: 'application/json' });
  if (method !== 'GET') headers.set('X-Atelier', '1');
  if (data !== undefined && !(data instanceof FormData)) headers.set('Content-Type', 'application/json');
  const body = data instanceof FormData ? data : data === undefined ? undefined : JSON.stringify(data);
  const keyed = method === 'POST' && keyedPosts.test(path) || ['POST', 'PUT'].includes(method) && keyedPap.test(path)
    || method === 'PUT' && keyedOral.test(path) || method === 'POST' && keyedReading.test(path);
  const operation = keyed ? await pendingOperation(path, body) : undefined;
  if (operation) headers.set('Idempotency-Key', operation.key);
  let response: Response;
  try {
    response = await fetch(apiRoot + path, { method, body, headers, signal });
  } catch {
    throw new ApiError('Le serveur local est inaccessible. Vérifiez que l’Atelier est démarré, puis réessayez.', 0);
  }
  if (!response.ok) {
    if (response.status >= 400 && response.status < 500) operation?.finish();
    let detail = '';
    try {
      const error = await response.json();
      detail = readableError(error.detail ?? error);
    } catch {
      // The HTTP status remains useful if the server sent no JSON.
    }
    throw new ApiError(detail || `Opération impossible (HTTP ${response.status}).`, response.status);
  }
  const result = response.status === 204 ? undefined : await response.json();
  operation?.finish();
  return result as T;
}
export function fileForm(file: File, fields: Record<string, string> = {}): FormData {
  const form = new FormData();
  form.append('file', file);
  for (const [name, value] of Object.entries(fields)) form.append(name, value);
  return form;
}
export function goto(path: string): void {
  location.hash = path.startsWith('/') ? path : '/' + path;
}

export async function ouvrirExemplePoste(selectWorkspace: (id: number) => void) {
  const demo = await api<{ workspace_id: number; assessment_id: number; url: string }>('/demo/circuit', 'POST');
  const destination = `/circuit/${demo.assessment_id}/`;
  if (demo.url !== destination) throw new Error('Le poste de démonstration est indisponible.');
  selectWorkspace(demo.workspace_id);
  location.assign(destination);
}
export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : 'Une erreur est survenue. Réessayez après avoir actualisé la vue.';
}
