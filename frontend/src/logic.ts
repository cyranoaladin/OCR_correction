import Papa from 'papaparse';
import type { Box, Criterion, Copy, ErrorKind, Score } from './types.ts';

export function sortedIssues<T extends { issue?: string | null; impact?: number; validated?: boolean; contradiction?: boolean }>(regions: T[]): T[] {
  return regions.filter(region => region.contradiction || region.issue && !region.validated).sort((a, b) => (b.impact ?? 0) - (a.impact ?? 0));
}
export function rotateBox([x, y, w, h]: Box, angle: number): Box {
  switch ((angle % 360 + 360) % 360) {
    case 90: return [1 - y - h, x, h, w];
    case 180: return [1 - x - w, 1 - y - h, w, h];
    case 270: return [y, 1 - x - w, h, w];
    default: return [x, y, w, h];
  }
}
export function pointsInput(value: string): string | null {
  return value.trim().replace(',', '.') || null;
}
export function parseRubricCsv(text: string): Criterion[] {
  const parsed = Papa.parse<Record<string, string>>(text, { header: true, skipEmptyLines: 'greedy', transformHeader: h => h.trim().toLowerCase() });
  if (parsed.errors.length) throw new Error(`Barème CSV, ligne ${(parsed.errors[0].row ?? 0) + 2} : ${parsed.errors[0].message}`);
  const columns = ['id', 'question', 'label', 'max'];
  if (columns.some(c => !parsed.meta.fields?.includes(c))) throw new Error('Le barème CSV doit contenir id, question, label et max.');
  return parsed.data.map((row, index) => {
    if (columns.some(c => !row[c]?.trim())) throw new Error(`Barème CSV, ligne ${index + 2} : critère incomplet.`);
    const criterion: Criterion = { id: row.id.trim(), question: row.question.trim(), label: row.label.trim(), max: pointsInput(row.max)! };
    if (row.step?.trim()) criterion.step = pointsInput(row.step)!;
    if (row.skill?.trim()) criterion.skill = row.skill.trim();
    if (row.rules?.trim()) criterion.rules = row.rules.trim();
    return criterion;
  });
}
export function textDate(value?: string): string {
  if (!value) return '';
  const date = new Date(value.length === 10 ? value + 'T12:00:00Z' : value);
  return Number.isNaN(date.valueOf()) ? value : new Intl.DateTimeFormat('fr-FR', { dateStyle: 'medium', timeZone: 'Africa/Tunis' }).format(date);
}
export function formatScore(value: unknown): string {
  return value === null || value === undefined || value === '' ? '—' : String(value).replace('.', ',');
}
export function formatPoints(value: string | number): string {
  const points = formatScore(value);
  if (points === '—') return points;
  return `${points} ${Number(points.replace(',', '.')) < 2 ? 'point' : 'points'}`;
}
export function grade(score?: Score): string | null {
  const value = score?.grade ?? score?.grade20;
  return value === undefined || value === null ? null : formatScore(value);
}
export const profiles = [
  'Première EDS mathématiques', 'Terminale EDS mathématiques', 'Terminale mathématiques expertes',
  'Première EDS NSI', 'Seconde SNT',
];
export const regionKinds = [
  { value: 'text', label: 'Texte' }, { value: 'formula', label: 'Formule' }, { value: 'code', label: 'Code' },
  { value: 'table', label: 'Tableau' }, { value: 'graph', label: 'Graphique' }, { value: 'figure', label: 'Figure' },
  { value: 'mixed', label: 'Mixte' },
];
export const attendance = [
  { value: 'present', label: 'Présent' }, { value: 'absent', label: 'Absent' }, { value: 'exempt', label: 'Dispensé' },
  { value: 'not_submitted', label: 'Copie non remise' }, { value: 'not_imported', label: 'Copie à importer' },
];
export function copyStatus(copy: Copy): string {
  if (copy.state === 'archived') return 'Archivée';
  if (copy.finalized) return 'Validée';
  if (copy.state === 'stale' || copy.state === 'to_revalidate') return 'À revalider';
  if (copy.attendance && copy.attendance !== 'present') return attendance.find(status => status.value === copy.attendance)?.label ?? copy.attendance;
  if (copy.pedagogical_state === 'à revalider') return 'À revalider';
  if (!copy.student_id) return 'À attribuer';
  if (!copy.complete) return 'Pages à vérifier';
  if (copy.regions?.some(region => !region.validated)) return 'Lecture à revoir';
  if (Object.keys(copy.decisions ?? {}).length) return 'En correction';
  return copy.regions?.length ? 'Prête à corriger' : 'À transcrire';
}

export function batchValidationVersions(
  copies: Array<Pick<Copy, 'id' | 'version' | 'finalized' | 'attendance' | 'score'>>,
  selected?: ReadonlySet<number>,
): Record<number, number> {
  return Object.fromEntries(copies
    .filter(copy => !copy.finalized && copy.attendance === 'present' && grade(copy.score) !== null && (!selected || selected.has(copy.id)))
    .map(copy => [copy.id, copy.version]));
}
export const errorKinds: Record<ErrorKind, string> = {
  concept: 'Concept', calculation: 'Calcul', strategy: 'Stratégie', justification: 'Justification',
  interpretation: 'Interprétation', instructions: 'Respect des consignes',
};

