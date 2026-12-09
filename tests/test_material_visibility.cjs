const {test} = require('node:test');
const assert = require('node:assert/strict');
const view = require('../static/material_view.js');

test('hidden candidates leave the default review route and can be explicitly shown', () => {
  const lib = {candidates:{'1':[{id:'original'},{id:'alternate'}]}, hidden_candidates:{original:true}};
  assert.deepEqual(view.candidates(lib, 1).map(c => c.id), ['alternate']);
  assert.deepEqual(view.candidates(lib, 1, true).map(c => c.id), ['original','alternate']);
  assert.equal(lib.candidates['1'].length, 2);
  lib.hidden_candidates.alternate = true;
  assert.deepEqual(view.candidates(lib, '1'), []);
  delete lib.hidden_candidates.original;
  assert.deepEqual(view.candidates(lib, 1).map(c => c.id), ['original']);
});

test('older saved libraries and scenes without candidates stay readable', () => {
  assert.deepEqual(view.candidates({candidates:{'1':[{id:'original'}]}}, 1), [{id:'original'}]);
  assert.deepEqual(view.candidates({candidates:{}}, 2), []);
});

test('the list shows adopted images first, then the rest newest first (2026-12-09)', () => {
  const list = [{id:'a'}, {id:'b'}, {id:'c'}, {id:'d'}, {id:'e'}];
  assert.deepEqual(view.displayOrder(list, []).map(c => c.id), ['e','d','c','b','a']);
  assert.deepEqual(view.displayOrder(list, ['b']).map(c => c.id), ['b','e','d','c','a']);
  // 複数枚の採用は採用の順（1枚目・2枚目…）のまま左へ。
  assert.deepEqual(view.displayOrder(list, ['d','a']).map(c => c.id), ['d','a','e','c','b']);
  // 保存の順（古い順）は変えない。
  assert.deepEqual(list.map(c => c.id), ['a','b','c','d','e']);
  assert.deepEqual(view.displayOrder(undefined, ['x']), []);
});
