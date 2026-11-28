import assert from 'node:assert/strict';
import test from 'node:test';
import { adjustBox, coordinatesBox, scanSourceBox } from '../src/scan-geometry.ts';
import type { Box } from '../src/types.ts';

test('le tracé de la page affichée reste sur la même zone de la source dans les quatre rotations', () => {
  const visible: Box = [.1, .2, .3, .4];
  assert.deepEqual(scanSourceBox(visible, 0), [.1, .2, .3, .4]);
  assert.deepEqual(scanSourceBox(visible, 90), [.2, .6, .4, .3]);
  assert.deepEqual(scanSourceBox(visible, 180), [.6, .4, .3, .4]);
  assert.deepEqual(scanSourceBox(visible, 270), [.4, .1, .4, .3]);
  assert.deepEqual(scanSourceBox([.1, .2, .9, .8], 180), [0, 0, .9, .8]);
});

test('le formulaire valide les bornes et la taille minimale du tracé', () => {
  assert.deepEqual(coordinatesBox(['0', '49,5', '100', '50.5']), [0, .495, 1, .505]);
  for (const invalide of [['', '0', '5', '5'], ['-1', '0', '5', '5'], ['0', '0', 'NaN', '5'], ['99', '0', '2', '5'], ['0', '0', '.6', '5']]) {
    assert.equal(coordinatesBox(invalide), null);
  }
  assert.equal(scanSourceBox([.9, .3, .11, .4], 90), null);
});

test('les flèches déplacent puis redimensionnent le tracé en restant dans la page', () => {
  assert.deepEqual(adjustBox([.1, .2, .3, .4], 'ArrowRight', false), [.11, .2, .3, .4]);
  assert.deepEqual(adjustBox([.1, .2, .3, .4], 'ArrowDown', true), [.1, .2, .3, .41]);
  assert.deepEqual(adjustBox([0, .2, .3, .4], 'ArrowLeft', false), [0, .2, .3, .4]);
  assert.deepEqual(adjustBox([.7, .2, .3, .4], 'ArrowRight', true), [.7, .2, .3, .4]);
  assert.deepEqual(adjustBox([.1, .2, .01, .4], 'ArrowLeft', true), [.1, .2, .01, .4]);
});
