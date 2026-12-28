'use strict';
// Run this suite when reviewing a new display option. No network or dynamic code.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const view = require('../static/material_view.js');
const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'material_view_catalog.json'),'utf8'));
const conditions = {
  has_hidden: s => s.h > 0,
  many_candidates: s => s.v > 1,
  open_selected: s => s.p > 0 && s.o > 0,
  many_open: s => s.o > 1,
  flagged_selected: s => s.f && s.p > 0,
  many_selected: s => s.p > 1,
  hold_rows: s => s.mode === 'hold',
  none_rows: s => s.mode === 'none',
  many_hidden: s => s.h > 1,
  open_flagged: s => s.f && s.o > 0,
  open_hidden: s => s.h > 0 && s.o > 0,
  selected_hidden: s => s.p > 0 && s.h > 0,
};
assert.deepEqual(Object.keys(conditions).sort(), Object.keys(catalog).sort());
let tested = 0;
for (const mode of ['image','hold','none']) for (const p of mode === 'image' ? [0,1,2,3] : [0])
for (const h of [0,1,2,3]) for (const v of [0,1,2,3]) for (const o of [0,1,2,3,999]) for (const f of [false,true]) {
  if (p > v) continue;
  const input = {h,v,p,o,f,mode};
  const row = Object.freeze({no:1, chapter_index:2, sentence:'hello', display:mode});
  const ids = Array.from({length:v+h},(_,i)=>'c'+i);
  const lib = {display:{}, candidates:{1:ids.map(id=>({id}))},
    hidden_candidates:Object.fromEntries(ids.slice(v).map(id=>[id,true])),
    selections:p ? {1:ids[0]} : {}, additional_selections:{1:ids.slice(1,p)}, flags:f ? {1:'note'} : {}};
  const before = JSON.stringify(lib);
  const normal = {filter:'all', openScenes:new Map([['1',o]])};
  assert.equal(view.matches(row,lib,normal),true);
  for (const [id,[label,terms]] of Object.entries(catalog)) {
    const option = {...normal, extra:{id, label, terms}};
    const expected = conditions[id](input);
    assert.equal(view.matches(row,lib,option),expected, id);
    assert.equal(view.matches(row,lib,{...option,chapter:'i:1'}),false);
    assert.equal(view.matches(row,lib,{...option,query:'nope'}),false);
    assert.equal(view.matches(row,lib,{...option,filter:'flagged'}),expected && f);
    assert.equal(view.matches(row,lib,{...option,filter:'selected'}),expected && p > 0);
    assert.equal(!!view.reviewStart([row],lib,option),expected);
    assert.equal(view.saved(option).extra,undefined);
    tested++;
  }
  assert.equal(JSON.stringify(lib),before);
}
console.log('options-ok',Object.keys(catalog).length,tested);
