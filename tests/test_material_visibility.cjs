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

test('flag review shares the list preview queue, retries busy images and drops old pages', async t => {
  const starts = [], images = [], retries = [], elements = new Map();
  const create = tag => ({
    tag, dataset:{}, isConnected:true, children:[],
    append(child) { this.children.push(child); },
    setAttribute() {},
    addEventListener(event, fn) { this[event + 'Listener'] = fn; },
    showModal() { this.open = true; },
    close() { this.open = false; this.closeListener(); },
    set src(value) { starts.push(value); this.requested = true; },
    replaceChildren() {
      for (const child of this.children) { child.isConnected = false; child.replaceChildren(); }
      this.children = [];
    },
    querySelectorAll(selector) {
      assert.equal(selector, 'img[data-card-src]:not([src])');
      return images.filter(img => img.isConnected && img.dataset.cardSrc && !img.requested);
    }
  });
  const get = id => {
    if (!elements.has(id)) elements.set(id, create(id));
    return elements.get(id);
  };
  const items = Array.from({length:11}, (_, i) => ({
    no:String(i+1), mode:'image', concerns:[], instructions:[], images:['preview-' + i]
  }));
  const context = {
    window:{}, MaterialView:view, document:{getElementById:get, createElement(tag) {
      const el = create(tag);
      if (tag === 'img') images.push(el);
      return el;
    }},
    Studio:{api:async () => ({items, history:[], limit:20})}
  };
  require('node:vm').runInNewContext(require('node:fs').readFileSync(
    require.resolve('../static/material_flag_review.js'), 'utf8'), context);
  t.mock.method(global, 'setTimeout', fn => { retries.push(fn); });
  const loadCards = view.previewLoader();
  const listImage = create('img');
  listImage.dataset.cardSrc = 'list';
  loadCards({querySelectorAll:() => [listImage]});
  context.window.MaterialFlagReview.mount({
    base:'/sample', src:id => id, loadCards, busy:() => false, setBusy() {}, async flush() {}
  });
  await get('organize-flags').onclick();
  assert.equal(images.length, 10);
  assert.deepEqual(starts, ['list','preview-0']);
  images[0].onerror({type:'error'});
  assert.equal(retries.length, 1);
  retries.shift()();
  for (const img of images.slice(1, 10)) img.onload({type:'load'});
  assert.deepEqual(starts, ['list', ...items.slice(0, 10).map(row => row.images[0]), 'preview-0']);
  get('fr-next').onclick();
  assert.equal(starts.length, 12);
  images[0].onload({type:'load'});
  assert.equal(starts.at(-1), 'preview-10');
  images[10].onerror({type:'error'});
  get('fr-close').onclick();
  retries.shift()();
  listImage.onload({type:'load'});
  assert.equal(starts.length, 13);

  // An older caller still gets a bounded queue if only this script reloaded.
  context.window.MaterialFlagReview.mount({
    base:'/sample', src:id => id, busy:() => false, setBusy() {}, async flush() {}
  });
  await get('organize-flags').onclick();
  assert.deepEqual(starts.slice(13), ['preview-0','preview-1']);
  get('fr-close').onclick();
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

test('書き出しの番号を決めた回は、表の番号でも場面を開ける', () => {
  const rows = [1, 2, 3].map(no => ({no})), lib = {selections:{2:'a'}, additional_selections:{2:['b']}, candidates:{2:[{id:'a'}, {id:'b'}]}};
  const open = (input, first) => { const {row, id, error} = view.numberedScene(rows, lib, input, first); return error ? null : [row.no, id]; };
  assert.deepEqual(open('24', 23), [2, undefined]);
  assert.deepEqual(open('24b', 23), [2, 'b']);
  assert.deepEqual(open('024Ａ', 23), [2, 'a']);
  assert.deepEqual(open('2-2', 23), [2, 'b']);  // 画面の番号は、今までどおり
  assert.deepEqual(open('2', 2), [2, undefined]);  // どちらにも読める時は、画面の番号
  assert.deepEqual(open('4', 2), [3, undefined]);
  for (const wrong of ['22', '26', '24c', '2b']) assert.equal(open(wrong, 23), null, wrong);
  assert.deepEqual(open('2b'), [2, 'b']);
  assert.equal(open('24'), null);
});

test('出典を読み込めないチャンネルでは、押す所の無い出典の欄を出さない', async () => {
  const elements = new Map(), element = id => {
    if (!elements.has(id)) elements.set(id, {hidden:false, textContent:'', dataset:{}, open:false, addEventListener() {}});
    return elements.get(id);
  };
  const before = [global.document, global.Studio, global.MaterialCitations];
  const at = async (state, notes = []) => {
    elements.clear();
    global.document = {getElementById:element};
    global.Studio = {escape:String, api:async () => ({status:'none', message:'', working:false, sources:{}, suggested:{}, related:{}, plan:[], supported:false, ...state})};
    delete require.cache[require.resolve('../static/material_citations.js')];
    require('../static/material_citations.js');
    await global.MaterialCitations.mount({base:'', rows:() => [{no:1}], notes:() => notes}).start();
    return element('citation-entry').hidden ? null : [!element('citation-load').hidden, !element('citation-copy').hidden];
  };
  assert.equal(await at({}), null);
  assert.deepEqual(await at({}, ['概要欄：財務省の統計']), [false, true]);  // 手で書いた出典は、写せる
  assert.deepEqual(await at({supported:true}), [true, false]);
  [global.document, global.Studio, global.MaterialCitations] = before;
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
