import assert from 'node:assert/strict';
import { test } from 'node:test';
import { sortedIssues, rotateBox, pointsInput, formatPoints, parseRubricCsv, batchValidationVersions } from '../src/logic.ts';

test('incertitudes triées par impact et retouches déjà validées exclues', () => {
  assert.deepEqual(sortedIssues([
    { id: 'faible', issue: 'trace', impact: 1 },
    { id: 'validée', issue: 'identité', impact: 5, validated: true },
    { id: 'prioritaire', issue: 'signe', impact: 4 },
    { id: 'sans-alerte' }
  ]).map(region => region.id), ['prioritaire', 'faible']);
});
test('rotation conserve le rectangle dans les coordonnées de la page', () => {
  assert.deepEqual(rotateBox([.125, .25, .375, .125], 90), [.625, .125, .125, .375]);
  assert.deepEqual(rotateBox([.125, .25, .375, .125], -90), [.25, .5, .125, .375]);
});
test('un champ de points vide reste nul, même en saisie décimale française', () => {
  assert.equal(pointsInput(''), null);
  assert.equal(pointsInput(' 0 '), '0');
  assert.equal(pointsInput(' 1,25 '), '1.25');
});
test('les points affichés prennent le singulier sous deux', () => {
  assert.deepEqual([0, '0.75', 1, '1.5', '1,5', 2].map(formatPoints), [
    '0 point', '0,75 point', '1 point', '1,5 point', '1,5 point', '2 points',
  ]);
});
test('CSV de barème accepte des libellés cités et des maxima décimaux', () => {
  assert.deepEqual(parseRubricCsv('id;question;label;max\nC1;Q1;"Méthode ; détail";1,5'), [
    { id: 'C1', question: 'Q1', label: 'Méthode ; détail', max: '1.5' }
  ]);
});
test('une contradiction déclenche la revue même après validation de la transcription', () => {
  const region = { issue: 'contradiction avec une analyse', impact: 5, validated: true, contradiction: true };
  assert.deepEqual(sortedIssues([region]), [region]);
});

test('versions de lot figées pour les copies sélectionnées, présentes et prêtes', () => {
  assert.deepEqual(batchValidationVersions([
    { id: 2, version: 3, attendance: 'present', score: { grade: '0' } },
    { id: 3, version: 4, attendance: 'present', score: { grade: null } },
    { id: 4, version: 5, attendance: 'present', score: { grade: '18' }, finalized: true },
    { id: 5, version: 6, attendance: 'absent', score: { grade: '9' } },
    { id: 6, version: 7, attendance: 'present', score: { grade: '11' } },
  ], new Set([2, 3, 4, 5])), { 2: 3 });
});
