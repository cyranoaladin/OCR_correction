import { rotateBox } from './logic.ts';
import type { Box } from './types.ts';

const minimum = .006;
const epsilon = 1e-8;
const round = (value: number) => Math.round(value * 100000) / 100000;
const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

function inPage([x, y, width, height]: Box) {
  return [x, y, width, height].every(Number.isFinite) && x >= 0 && y >= 0
    && width > minimum && height > minimum && x + width <= 1 + epsilon && y + height <= 1 + epsilon;
}

export function coordinatesBox(values: string[]): Box | null {
  if (values.length !== 4 || values.some(value => !value.trim())) return null;
  const box = values.map(value => Number(value.replace(',', '.')) / 100) as Box;
  return inPage(box) ? box : null;
}

export function scanSourceBox(visible: Box, rotation: number): Box | null {
  if (!inPage(visible)) return null;
  const [x, y, width, height] = rotateBox(visible, -rotation);
  const left = round(clamp(x, 0, 1));
  const top = round(clamp(y, 0, 1));
  return [left, top, round(clamp(x + width, 0, 1) - left), round(clamp(y + height, 0, 1) - top)];
}

export function adjustBox(box: Box, arrow: string, resize: boolean): Box {
  const [x, y, width, height] = box;
  const dx = arrow === 'ArrowLeft' ? -.01 : arrow === 'ArrowRight' ? .01 : 0;
  const dy = arrow === 'ArrowUp' ? -.01 : arrow === 'ArrowDown' ? .01 : 0;
  if (resize) return [x, y, round(clamp(width + dx, Math.min(width, .01), 1 - x)), round(clamp(height + dy, Math.min(height, .01), 1 - y))];
  return [round(clamp(x + dx, 0, 1 - width)), round(clamp(y + dy, 0, 1 - height)), width, height];
}
