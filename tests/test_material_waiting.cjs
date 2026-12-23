// 保存待ちの部品（static/material_waiting.js）。通信が切れた時・ほかの人と重なった時に、採用が消えない・人の採用を消さない（2026-12-23）
const {test} = require('node:test');
const assert = require('node:assert/strict');
const W = require('../static/material_waiting.js');

const memory = (initial = {}) => {
  const items = new Map(Object.entries(initial));
  return {items, getItem:key => items.get(key) ?? null, setItem:(key, value) => items.set(key, value), removeItem:key => items.delete(key)};
};
const library = (more = {}) => ({selection_revision:1, selections:{}, additional_selections:{}, display:{}, flags:{}, hidden_candidates:{},
  candidates:{'1':[{id:'a'},{id:'b'},{id:'c'}]}, ...more});
const change = (lib, more) => ({id:'x', no:'1', ...more, before:W.state(lib, '1')});
const error = (status, message = '失敗') => Object.assign(new Error(message), {status});

test('a list survives reopening the page and is shared with another tab', () => {
  const storage = memory(), one = W.list('k', storage), two = W.list('k', storage);
  one.put({id:'1', text:'a'}); two.put({id:'2', text:'b'});
  assert.deepEqual(one.all().map(item => item.id), ['1', '2']);
  two.drop('1');
  assert.equal(one.update('1', {text:'書き戻さない'}), undefined);  // 別のタブが先に片づけた物
  assert.deepEqual(one.all().map(item => item.id), ['2']);
  one.put({id:'2', text:'c'});
  assert.equal(two.get('2').text, 'c');
  one.drop('2');
  assert.equal(storage.items.size, 0);
});

test('a list keeps working in memory when the browser cannot store, and forgets broken or old records', () => {
  const full = W.list('k', {getItem:() => null, setItem() { throw new Error('QuotaExceededError'); }, removeItem() {}});
  full.put({id:'1'}); full.put({id:'2'});
  assert.deepEqual(full.all().map(item => item.id), ['1', '2']);
  const blocked = W.list('k', null); blocked.put({id:'1'});
  assert.equal(blocked.all().length, 1);
  assert.deepEqual(W.list('k', memory({k:'{こわれた'})).all(), []);
  assert.deepEqual(W.list('k', memory({k:'{"id":"1"}'})).all(), []);
  const old = W.list('k', memory({k:JSON.stringify([{id:'old', at:Date.now() - 15 * W.DAY}, {id:'new', at:Date.now() - W.DAY}])}), {days:14});
  assert.deepEqual(old.all().map(item => item.id), ['new']);
  const few = W.list('k', memory(), {max:2}); ['1', '2', '3'].forEach(id => few.put({id}));
  assert.deepEqual(few.all().map(item => item.id), ['2', '3']);
});

test('every kind of change is recognised once it is in place', () => {
  const lib = library({selections:{'1':'a'}, additional_selections:{'1':['b']}, display:{'1':'image'}, flags:{'1':'顔が違う'}, hidden_candidates:{c:true}});
  const placed = (action, more = {}, target = lib) => W.inPlace(target, {no:'1', action, ...more});
  assert.equal(placed('select', {candidate_id:'a'}), true);
  assert.equal(placed('select', {candidate_id:'b'}), false);
  assert.equal(placed('select', {candidate_id:'b', replace_id:'c'}), true);
  assert.equal(placed('select', {candidate_id:'b', replace_id:'a'}), false);
  assert.equal(placed('select', {candidate_id:'a'}, library({selections:{'1':'a'}, display:{'1':'none'}})), false);
  assert.equal(placed('append', {candidate_id:'b'}), true);
  assert.equal(placed('clear', {candidate_id:'c'}), true);
  assert.equal(placed('clear', {candidate_id:'a'}), false);
  assert.equal(placed('hide', {candidate_id:'c'}), true);
  assert.equal(placed('restore', {candidate_id:'c'}), false);
  assert.equal(placed('flag', {note:'顔が違う'}), true);
  assert.equal(placed('flag', {note:'別のメモ'}), false);
  assert.equal(placed('unflag'), false);
  assert.equal(placed('image'), true);
  assert.equal(placed('none'), false);
  assert.equal(placed('none', {}, library({display:{'1':'none'}})), true);
  assert.equal(placed('hold', {}, library({display:{'1':'hold'}, selections:{'1':'a'}})), false);  // 採用も外す操作
  const long = '長'.repeat(600);
  assert.equal(placed('flag', {note:long}, library({flags:{'1':long.slice(0, 500)}})), true);
});

test('moving an image is applied once even when only the answer was lost', async () => {
  const lib = library({selections:{'1':'a'}, additional_selections:{'1':['b','c']}, display:{'1':'image'}});
  const later = change(lib, {action:'later', candidate_id:'a'});
  assert.equal(W.inPlace(lib, later), false);
  const after = library({selections:{'1':'b'}, additional_selections:{'1':['a','c']}, display:{'1':'image'}});
  assert.equal(W.inPlace(after, later), true);
  let sent = 0;
  await W.save(later, {read:async () => ({library:after}), send:async () => { sent += 1; }});
  assert.equal(sent, 0);
  assert.equal(W.inPlace(lib, change(lib, {action:'earlier', candidate_id:'a'})), false);  // 先頭は、これより前に動かない
});

test('a save meets another person on a different scene: read again and send with the new number', async () => {
  const first = library(), other = library({selection_revision:2, selections:{'2':'z'}}), numbers = [];
  const wanted = change(first, {action:'select', candidate_id:'a'});
  const saved = await W.save(wanted, {known:{library:first}, read:async () => ({library:other}), send:async lib => {
    numbers.push(lib.selection_revision);
    if (lib.selection_revision === 1) throw error(409, '別の操作で更新されています');
    return {library:{...lib, selections:{...lib.selections, '1':'a'}}};
  }});
  assert.deepEqual(numbers, [1, 2]);
  assert.deepEqual(saved.library.selections, {'2':'z', '1':'a'});
});

test('a save never replaces what another person chose for the same scene', async () => {
  const first = library(), theirs = library({selection_revision:2, selections:{'1':'b'}, display:{'1':'image'}});
  let sent = 0;
  await assert.rejects(W.save(change(first, {action:'select', candidate_id:'a'}), {read:async () => ({library:theirs}), send:async () => { sent += 1; }}),
    failure => failure.moved && failure.status === 409 && failure.latest.library === theirs);
  assert.equal(sent, 0);
});

test('a refusal that is not about the order of saving is shown as it is, and never loops', async () => {
  const lib = library(); let sent = 0;
  await assert.rejects(W.save(change(lib, {action:'select', candidate_id:'a'}), {read:async () => ({library:lib}), send:async () => { sent += 1; throw error(409, '非表示の候補です'); }}), /非表示の候補です/);
  assert.equal(sent, 1);
  let number = 1; sent = 0;
  await assert.rejects(W.save(change(lib, {action:'select', candidate_id:'a'}), {read:async () => ({library:library({selection_revision:number += 1})}),
    send:async () => { sent += 1; throw error(409, 'ずっと重なる'); }}), /ずっと重なる/);
  assert.ok(sent > 1 && sent <= 7);
});

test('later changes on the same scene follow the saved state, but not over somebody else', () => {
  const start = library(), before = W.state(start, '1'), saved = library({selections:{'1':'a'}, display:{'1':'image'}});
  const queue = [{id:'1', no:'1', before, action:'select', candidate_id:'a'}, {id:'2', no:'1', before, action:'select', candidate_id:'b'},
    {id:'3', no:'1', before:W.state(library({selections:{'1':'c'}}), '1'), action:'none'}, {id:'4', no:'2', before, action:'none'}];
  const moved = W.rebase(queue, queue[0], saved);
  assert.deepEqual(moved.map(item => item.id), ['2']);
  assert.equal(moved[0].before, W.state(saved, '1'));
});

test('when somebody else also changed the scene, later choices are not carried over it, but a memo still is', () => {
  const before = W.state(library(), '1');
  const queue = [{id:'1', no:'1', before, action:'flag', note:'最初'}, {id:'2', no:'1', before, action:'select', candidate_id:'b'}, {id:'3', no:'1', before, action:'flag', note:'次'}];
  const mixed = library({flags:{'1':'最初'}, selections:{'1':'c'}, display:{'1':'image'}});  // 自分のメモと、ほかの人の採用
  assert.deepEqual(W.rebase(queue, queue[0], mixed).map(item => item.id), ['3']);
});

test('the state after a change follows the same rules as the server', () => {
  const from = {selections:{'1':'a'}, additional_selections:{'1':['b']}, display:{'1':'image'}, flags:{'1':'前'}, hidden_candidates:{c:true}};
  const lib = library(from), to = more => W.state(library({...from, ...more}), '1');
  const after = more => W.after(lib, change(lib, more));
  assert.equal(after({action:'select', candidate_id:'c'}), to({selections:{'1':'c'}}));                      // 1枚目と入れ替える
  assert.equal(after({action:'select', candidate_id:'c', replace_id:'b'}), to({additional_selections:{'1':['c']}}));
  assert.equal(after({action:'select', candidate_id:'b'}), to({}));                                          // もう採用中
  assert.equal(after({action:'append', candidate_id:'c'}), to({additional_selections:{'1':['b','c']}}));
  assert.equal(after({action:'clear'}), to({selections:{'1':'b'}, additional_selections:{}}));
  assert.equal(after({action:'clear', candidate_id:'b'}), to({additional_selections:{}}));
  assert.equal(after({action:'later', candidate_id:'a'}), to({selections:{'1':'b'}, additional_selections:{'1':['a']}}));
  assert.equal(after({action:'hide', candidate_id:'a'}), to({hidden_candidates:{a:true, c:true}}));
  assert.equal(after({action:'restore', candidate_id:'c'}), to({hidden_candidates:{}}));
  assert.equal(after({action:'flag', note:'新しい'}), to({flags:{'1':'新しい'}}));
  assert.equal(after({action:'unflag'}), to({flags:{}}));
  assert.equal(after({action:'none'}), to({selections:{}, additional_selections:{}, display:{'1':'none'}}));
  const covered = library({display:{'1':'hold'}});
  assert.equal(W.after(covered, change(covered, {action:'append', candidate_id:'a'})), W.state(library({selections:{'1':'a'}, display:{'1':'image'}}), '1'));
  assert.equal(W.after(covered, change(covered, {action:'image'})), W.state(library({display:{'1':'image'}}), '1'));
});

test('a memo is compared only with the memo, and a broken record does not hide the others', async () => {
  const first = library(), other = library({selection_revision:2, selections:{'1':'b'}, display:{'1':'image'}});
  let sent = 0;
  await W.save(change(first, {action:'flag', note:'直す'}), {read:async () => ({library:other}), send:async () => { sent += 1; return {library:other}; }});
  assert.equal(sent, 1);                                                                     // 採用が変わっただけなら、メモは断らない
  await assert.rejects(W.save(change(first, {action:'flag', note:'直す'}), {read:async () => ({library:library({flags:{'1':'ほかの人'}})}), send:async () => { sent += 1; }}), failure => failure.moved);
  assert.equal(sent, 1);
  const storage = memory({k:JSON.stringify([null, {id:'1', at:Date.now(), before:'{'}, {id:'2', at:Date.now(), before:'[]'}])});
  const kept = W.list('k', storage, {valid:item => Array.isArray(JSON.parse(item.before))});
  assert.deepEqual(kept.all().map(item => item.id), ['2']);
  assert.equal(kept.durable(), true);
});

test('a refusal is told apart from a failure that may have been saved', () => {
  for (const error of [{status:401}, {status:403}, {status:409}, {status:429}, {status:503, code:'deployment_pending'}]) assert.equal(W.turnedAway(error), true);
  for (const error of [{}, {status:408}, {status:500}, {status:502}, {status:503}, {status:504}, {status:522}]) assert.equal(W.turnedAway(error), false);
});

test('a new choice retires only the unsaved change it replaces', () => {
  const done = {no:'1', action:'select', candidate_id:'a'};
  assert.equal(W.replaces(done, {no:'1', action:'select', candidate_id:'b'}), true);
  assert.equal(W.replaces(done, {no:'1', action:'none'}), true);
  assert.equal(W.replaces(done, {no:'2', action:'select', candidate_id:'b'}), false);
  assert.equal(W.replaces(done, {no:'1', action:'append', candidate_id:'b'}), false);
  assert.equal(W.replaces(done, {no:'1', action:'flag'}), false);
  assert.equal(W.replaces({no:'1', action:'append', candidate_id:'b'}, {no:'1', action:'append', candidate_id:'b'}), true);
  assert.equal(W.replaces({no:'1', action:'hide', candidate_id:'b'}, {no:'1', action:'restore', candidate_id:'b'}), true);
  assert.equal(W.replaces({no:'1', action:'unflag'}, {no:'1', action:'flag', note:'x'}), true);
});

test('only failures that pass with time are kept for sending again', () => {
  for (const status of [undefined, 401, 408, 429, 500, 502, 503, 504, 507, 522, 530]) assert.equal(W.waits({status}), true, String(status));
  for (const status of [400, 403, 404, 409, 413]) assert.equal(W.waits({status}), false, String(status));
});
