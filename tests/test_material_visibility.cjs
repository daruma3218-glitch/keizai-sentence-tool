const {test} = require('node:test');
const assert = require('node:assert/strict');
const view = require('../static/material_view.js');

test('only two nearby cards load at once, across redraws, skips and retries', t => {
  let notify, retry;
  const watched = new Set(), starts = [];
  const previous = global.IntersectionObserver;
  global.IntersectionObserver = class {
    constructor(callback) { notify = callback; }
    observe(img) { watched.add(img); }
    unobserve(img) { watched.delete(img); }
  };
  t.after(() => { global.IntersectionObserver = previous; });
  t.mock.method(global, 'setTimeout', fn => { retry = fn; });
  const cards = Array.from({length:100}, (_, id) => ({
    dataset:{cardSrc:String(id)}, isConnected:true, set src(url) { starts.push(url); }
  }));
  const show = (images, isIntersecting = true) => notify(images.map(target => ({target, isIntersecting})));
  const load = view.previewLoader();
  load({querySelectorAll:() => cards});
  assert.deepEqual(starts, []);
  show(cards.slice(0, 8));
  assert.deepEqual(starts, ['0','1']);
  show(cards.slice(2, 7), false);
  cards[1].onerror({type:'error'});
  assert.deepEqual(starts, ['0','1','7']);
  for (const card of cards.slice(2, 90)) card.isConnected = false;
  load({querySelectorAll:() => []});
  retry();
  show([cards[1], cards[99]]);
  cards[7].onload({type:'load'});
  cards[0].onload({type:'load'});
  assert.deepEqual(starts, ['0','1','7','1','99']);
  assert.equal(watched.size, 9);
});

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


test('場面の番号と採用の順を区別する。ない番号で別の画像を表示しない', () => {
  const rows = [{no:7, sentence:'令和５年の物価と 価格'}, {no:19}];
  const lib = {selections:{19:'z'}, additional_selections:{19:['a']}, candidates:{19:[{id:'a'},{id:'z'}]}};
  assert.deepEqual(view.numberedScene(rows,lib,' Ｎｏ．０１９－２ '), {row:rows[1], id:'a'});
  assert.deepEqual(view.numberedScene(rows,lib,'場面 19-1'), {row:rows[1], id:'z'});
  assert.deepEqual(view.numberedScene(rows,lib,'第７場面'), {row:rows[0]});
  assert.equal(view.matches(rows[0], lib, {filter:'all',query:'価格　令和5'}), true);
  for (const invalid of ['19-0','19-3','7-1','20','-1','0','19.2','1 9','19--2','']) {
    assert.ok(view.numberedScene(rows,lib,invalid).error, invalid);
  }
  lib.hidden_candidates = {a:true};
  assert.ok(view.numberedScene(rows,lib,'19-2').error);
});

test('自動の見直しの結果を、候補の札の言葉にする', () => {
  const of = (review, row = {}, label = '手直し案') => view.reviewOf({id:'a', label}, row, review ? {a:review} : {});
  assert.equal(of(null), null);  // 取り込み・左右反転など、見直していない候補
  assert.equal(of({status:'checking', problems:[]}).tone, 'working');
  assert.deepEqual(of({status:'redrawing', problems:['x']}).problems, ['x']);
  assert.equal(of({status:'ok', problems:[]}).text, '自動の見直し済み');
  assert.equal(of({status:'ok', problems:[], redraw_of:'b'}).text, '自動で直して、見直し済み');
  assert.match(of({status:'ng', problems:['x'], redraw_id:'b'}).text, /自動で直した案を追加/);
  assert.equal(of({status:'ng', problems:['x'], redraw_of:'b'}).text, '1回直しても残った点');
  assert.equal(of({status:'unknown', problems:[]}).tone, 'neutral');
  // 最初に一括で作った絵は、場面の記録の見直しの結果を使う。作り直した後の古い結果は出さない。
  const first = row => of(null, row, '生成した素材');
  assert.equal(first({}), null);
  assert.equal(first({verify_status:'pass'}).tone, 'done');
  assert.deepEqual(first({verify_status:'needs_fix', verify_reason:'数字が違う'}).problems, ['数字が違う']);
  assert.equal(first({verify_status:'unverified'}).tone, 'neutral');
  assert.equal(first({verify_status:'needs_fix', regen_finished_at:'2026-12-22'}), null);
});
