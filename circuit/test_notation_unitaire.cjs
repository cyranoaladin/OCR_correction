const assert = require('node:assert/strict');
const test = require('node:test');
const { validerPoints } = require('./static/notation.js');

test('valeurs de note exactes sur un pas autorisé', () => {
  for (const [brut, unites] of [['1,25', 5], ['.5', 2], ['1/2', 2], ['1e0', 4], ['0', 0], ['2', 8]]) {
    assert.deepEqual(validerPoints(brut, '1/4', 8), { unites, erreur: null });
  }
  assert.deepEqual(validerPoints('1/6', '1/12', 8), { unites: 2, erreur: null });
  assert.deepEqual(validerPoints('', '1/4', 8), { unites: null, erreur: null });
});

test('nombre illisible, dépassement ou crédit incompatible avec le pas sont distingués', () => {
  for (const [brut, erreur] of [['0,3', 'pas'], ['0,249999999999', 'pas'], ['3', 'intervalle'], ['-0,25', 'intervalle'], ['abc', 'nombre'], ['1/0', 'nombre']]) {
    assert.deepEqual(validerPoints(brut, '1/4', 8), { unites: null, erreur });
  }
});
