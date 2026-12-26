// 開始の画面2つ：ログイン切れと通信切れの見分け、部品が届かない時、「戻る」で帰ってきた時（2026-12-24）
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const StartKey = require('../static/start_key.js');
const read = name => fs.readFileSync(path.join(__dirname, '..', name), 'utf8').replaceAll('\r\n', '\n');

const accepted = () => ({ok: true, status: 200, type: 'basic', json: async () => ({ok: true, redirect: '/progress/j'})});
const signedOut = () => ({ok: false, status: 0, type: 'opaqueredirect', json: async () => { throw new Error('読めない'); }});
const offline = () => { throw new TypeError('Failed to fetch'); };
const shared = read('templates/_ask.html').replace(/<\/?script>/g, '');
const box = () => ({textContent: '', value: '2', disabled: false, hidden: true, classList: {add() {}, remove() {}}});

// 素材をまとめて作る画面：送る部品と、開始のボタンから後ろを、本物のまま動かす
function upload({answers, keys = StartKey}) {
  const html = read('templates/upload.html');
  assert.ok(html.indexOf("{% include '_ask.html' %}") < html.indexOf('await ask('));
  const label = html.match(/ {4}const START_LABEL = .*\n/)[0];
  const start = html.slice(html.indexOf('    // 同じ内容のまま押し直しても'), html.lastIndexOf('  </script>'));
  const posts = [], handlers = {}, refreshed = [], names = ['syncCountFromSlider', 'updateWebPhotos', 'updateManuscriptSource', 'updateRestoreInstructions', 'renderSummary'];
  const context = vm.createContext({
    console, StartKey: keys, window: {StartKey: keys, location: {href: '/'}, addEventListener: (name, run) => { handlers[name] = run; }},
    form: {addEventListener: (name, run) => { handlers[name] = run; }},
    FormData: class extends FormData { constructor() { super(); this.set('manuscript_text', '原稿A'); } },
    fetch: async (url, options) => { posts.push({url, key: options.body.get('start_key'), redirect: options.redirect}); return answers.shift()(); },
    submitBtn: box(), submitText: box(), errorBox: box(), charCount: box(), concurrencyLabel: box(), webImageCountLabel: box(), concurrency: box(), webImageCount: box(),
    manuscriptText: {value: '原稿'.repeat(600)}, extraInstructions: {value: ''}, maxDiagramsInput: {disabled: true},
    ...Object.fromEntries(names.map(name => [name, () => refreshed.push(name)])),
  });
  vm.runInContext(shared + label + start, context);
  return {context, posts, refreshed, names, press: () => handlers.submit({preventDefault() {}}), show: persisted => handlers.pageshow({persisted})};
}

test('ログイン切れは押し直しを勧めず、通信切れだけ押し直しを勧める。どちらも同じ番号で押し直せる', async () => {
  const page = upload({answers: [signedOut, offline, accepted]}), shown = page.context.errorBox;
  await page.press();
  assert.match(shown.textContent, /ログインが切れています。別のタブで.*この画面に残っています/);
  assert.equal(page.context.submitBtn.disabled, false);
  await page.press();
  assert.match(shown.textContent, /始まったかを確かめられませんでした。このままもう一度押してください/);
  await page.press();
  assert.equal(page.context.window.location.href, '/progress/j');
  assert.equal(new Set(page.posts.map(post => post.key)).size, 1);
  assert.ok(page.posts[0].key && page.posts.every(post => post.redirect === 'manual'));
});

test('番号の部品が届かなくても始められ、原稿がアドレスに付いて送られることは無い', async () => {
  const page = upload({answers: [accepted], keys: null});
  await page.press();
  assert.deepEqual(page.posts.map(post => post.key), ['']);
  assert.equal(page.context.window.location.href, '/progress/j');
  assert.match(read('templates/upload.html'), /<form id="uploadForm"[^>]* onsubmit="return false">/);
  assert.match(read('templates/channel_diagram.html'), /<form id="diagram-form"[^>]* onsubmit="return false">/);
});

test('生成の画面から戻った時は、欄に残っている内容に合わせて表示を直す', async () => {
  const page = upload({answers: [accepted, accepted]});
  await page.press();
  page.show(false);  // 読み直して戻った時（ブラウザーが欄だけを戻す）
  assert.deepEqual(page.refreshed, page.names);
  assert.equal(page.context.charCount.textContent, '1,200');
  page.show(true);   // 画面がそのまま戻ってきた時は、次は新しい回なので番号も付け直す
  assert.equal(page.context.submitBtn.disabled, false);
  await page.press();
  assert.notEqual(page.posts[0].key, page.posts[1].key);
});

test('回の削除と再開も、ログイン切れを日本語で知らせる', () => {
  const html = read('templates/upload.html');
  assert.match(html, /await ask\(`\/api\/jobs\/\$\{encodeURIComponent\(jobId\)\}/);
  assert.match(html, /await ask\(`\/api\/resume\/\$\{encodeURIComponent\(jobId\)\}`/);
});

// 図解だけを作る画面：ファイル全体を、本物の通信の部品（material_common.js）と一緒に動かす
function diagram({answers, keys = StartKey, mode = 'pair', mixed = 2, remembered = {}}) {
  const posts = [], handlers = {}, went = [], restore = {addEventListener: (name, run) => { restore[name] = run; }}, lastHint = box();
  const modes = [['single', 1], ['pair', 2], ['mixed', mixed]].map(([value, images]) => ({value, checked: value === mode, dataset: {images: String(images)}}));
  const hint = {value: '', focus() {}}, storage = {getItem: key => remembered[key] ?? null, setItem: (key, value) => { remembered[key] = value; }};
  const count = {value: '40', max: '', validity: {valid: true}};
  const text = {value: '原稿'.repeat(80), setCustomValidity(msg) { this.error = msg; }, focus() { this.focused = true; }};
  const file = {files: [], set value(v) { if (!v) this.files = []; }};
  const button = box(), errorBox = box(), estimate = box();
  const form = {elements: {target_count: count, manuscript_text: text, manuscript_file: file, candidate_mode: modes,
    extra_instructions: hint, channel_id: {value: 'roshia'}}, dataset: {limit: '200'},
    querySelector: () => button, reportValidity: () => true, addEventListener: (name, run) => { handlers[name] = run; }};
  const nodes = {'diagram-form': form, estimate, 'diagram-error': errorBox, 'last-hint': lastHint, 'restore-hint': restore};
  for (const id of ['diagram-clear','diagram-source','choose-text','choose-file','diagram-step','diagram-remaining','checkOptions']) {
    nodes[id] = {...box(), addEventListener(name, run) { this[name] = run; }, setAttribute(name, value) { this[name] = value; }};
  }
  const root = {StartKey: keys, addEventListener: (name, run) => { handlers[name] = run; }};
  const context = vm.createContext({
    console, StartKey: keys, window: root, location: {assign: url => went.push(url)}, TypeError, Error, localStorage: storage,
    document: {activeElement: null, addEventListener: (name, run) => { handlers['document ' + name] = run; }, getElementById: id => nodes[id] || null, querySelector: q => q.includes('csrf') ? {content: 't'} : null, querySelectorAll: () => []},
    FormData: class extends FormData { constructor() { super(); this.set('manuscript_text', text.value); } },
    fetch: async (url, options) => { posts.push(options.body.get('start_key')); return answers.shift()(); },
  });
  vm.runInContext(read('static/material_common.js'), context);
  context.Studio = root.Studio;
  vm.runInContext(read('static/channel_diagram.js'), context);
  const choose = value => { modes.forEach(mode => { mode.checked = mode.value === value; }); handlers.change({target: {name: 'candidate_mode'}}); };
  return {posts, went, count, choose, nodes, text, file, update: () => handlers.input({target: text}),
    type: value => { count.value = value; handlers.input({target: count}); }, estimate, errorBox, hint, lastHint, remembered, restore: () => restore.click(), document: context.document, wheel: target => handlers['document wheel']({target}), press: () => handlers.submit({preventDefault() {}}), show: persisted => handlers.pageshow({persisted})};
}

test('図解モードでは100文字を正しく数え、本文とファイルが重なった時だけ使う方を選べる', () => {
  const {nodes, text, file, update, posts} = diagram({answers: []});
  const step = nodes.checkOptions, source = nodes['diagram-source'];
  text.value = ''; update();
  assert.equal(nodes['diagram-step'].hidden, true);
  text.value = '  ' + '𠮷'.repeat(99); update();
  assert.equal(nodes['diagram-remaining'].textContent, 'あと1文字');
  assert.ok(step.hidden && text.error);
  text.value += '。'; update();
  assert.ok(!step.hidden && !text.error && source.hidden);
  file.files = [{name:'draft.md'}]; update();
  assert.ok(step.hidden && text.error && !source.hidden);
  nodes['choose-file'].click();
  assert.ok(!step.hidden && !text.error && text.disabled && !file.disabled);
  assert.equal(nodes['choose-file']['aria-pressed'], 'true');
  nodes['choose-text'].click();
  assert.ok(!step.hidden && !text.error && !text.disabled && file.disabled);
  assert.equal(file.files.length, 1);
  nodes['choose-file'].click();
  nodes['diagram-clear'].click();
  assert.equal(text.value, '  ' + '𠮷'.repeat(99) + '。');
  assert.ok(text.focused && !text.disabled && !file.disabled && !file.files.length && source.hidden);
  text.value = ''; file.files = [{name:'next.txt'}]; update();
  assert.ok(!step.hidden && !text.error && source.hidden && !nodes['diagram-clear'].hidden);
  assert.deepEqual(posts, []);
});

test('通信の失敗は日本語で知らせ、待つのをやめた印はそのまま渡す', async () => {
  const answers = [offline, () => { const error = new Error('stop'); error.name = 'AbortError'; throw error; }, signedOut, accepted], sent = [];
  const context = vm.createContext({fetch: async (url, options) => { sent.push(options); return answers.shift()(); }});
  vm.runInContext(shared, context);
  await assert.rejects(context.ask('/api/x'), /^Error: 通信が途切れました/);
  await assert.rejects(context.ask('/api/x'), {name: 'AbortError'});
  await assert.rejects(context.ask('/api/x', {method: 'POST'}), /ログインが切れています。別のタブで/);
  assert.equal((await context.ask('/api/x', {redirect: 'follow'})).ok, true);
  assert.ok(sent.every(options => options.redirect === 'manual' && options.credentials === 'same-origin') && sent[2].method === 'POST');
  // 人が押して送る所は、どの画面も、この部品か Studio の部品を通す（英語の「Failed to fetch」を見せない）
  for (const name of ['upload', 'progress', 'scene_fix']) {
    const raw = read(`templates/${name}.html`).split('\n').filter(line => /[^.\w]fetch\(/.test(line)).map(line => line.trim());
    assert.deepEqual(raw.filter(line => !/api\/(status|rows|logs|manifest)\/|credentials: 'same-origin' \}\)\)\.json/.test(line)), [], name);
  }
});

test('図解の画面も、ログイン切れを見分け、部品が届かなくても始められる', async () => {
  const page = diagram({answers: [signedOut, accepted]});
  await page.press();
  assert.match(page.errorBox.textContent, /ログインが切れました。別のタブで/);
  await page.press();
  assert.deepEqual(page.went, ['/progress/j']);
  assert.equal(new Set(page.posts).size, 1);
  const bare = diagram({answers: [accepted], keys: null});
  await bare.press();
  assert.deepEqual([bare.posts, bare.went], [[''], ['/progress/j']]);
});

test('数の欄を選んだまま輪を回しても、数を変えない', () => {
  const page = diagram({answers: []}), left = [];
  const [field, other, text] = ['number', 'number', 'text'].map((type, at) => ({type, blur: () => left.push(at)}));
  for (const chosen of [null, field, text]) {
    page.document.activeElement = chosen;
    [field, other, text].forEach(page.wheel);
  }
  assert.deepEqual(left, [0]);  // 選んである数の欄の上で回した時だけ、欄から離れる
});

test('図解の画面も、戻った時に欄の中身へ表示を合わせる', () => {
  const page = diagram({answers: []});
  assert.match(page.estimate.textContent, /最大 80 枚/);
  page.count.value = '25';  // ブラウザーが、送った時の数を欄へ戻した
  page.show(false);
  assert.match(page.estimate.textContent, /最大 50 枚（25か所 × 2案）/);
});

test('案の出し方を試して戻した時は、減らした箇所数も戻す。打ち直した数は変えない', () => {
  const page = diagram({answers: [], mode: 'single', mixed: 3}), {count} = page;
  Object.defineProperty(count, 'validity', {get: () => { const over = Number(count.value) > Number(count.max); return {valid: !over, rangeOverflow: over}; }});
  const after = (...steps) => steps.map(step => { page.choose(step); return Number(count.value); });
  page.type('150');
  assert.deepEqual(after('mixed', 'pair', 'single'), [66, 100, 150]);
  assert.deepEqual(after('mixed'), [66]);
  page.type('30');
  assert.deepEqual(after('pair', 'single'), [30, 30]);
  assert.match(page.estimate.textContent, /最大 30 枚/);
});

test('型違いが2〜3案のチャンネルでは、いちばん多い枚数で数える', () => {
  const page = diagram({answers: [], mode: 'mixed', mixed: 3});
  assert.equal(page.count.max, 66);
  assert.match(page.estimate.textContent, /最大 120 枚（40か所 × 2〜3案）/);
  assert.match(diagram({answers: [], mode: 'mixed'}).estimate.textContent, /最大 80 枚（40か所 × 2案）/);
});

test('前回の画像の指示は、押した時だけ入れる。まとめて作る画面と同じ置き場所に、始められた時だけ覚える', async () => {
  const key = 'sozai.lastInstructions.v1.roshia', page = diagram({answers: [offline, accepted], remembered: {[key]: '帝政期の服装で'}});
  assert.equal(page.lastHint.hidden, false);
  assert.equal(page.hint.value, '');
  page.restore();
  assert.equal(page.hint.value, '帝政期の服装で');
  assert.equal(page.lastHint.hidden, true);
  page.hint.value = '夜の場面を多めに';
  await page.press();
  assert.equal(page.remembered[key], '帝政期の服装で');  // 始まらなかった
  await page.press();
  assert.equal(page.remembered[key], '夜の場面を多めに');
  assert.equal(diagram({answers: []}).lastHint.hidden, true);
  assert.match(read('templates/upload.html'), /'sozai\.lastInstructions\.v1\.'/);
});

test('生成設定へ移った直後の同じ位置への連打で、生成や設定変更をしない', () => {
  for (const template of ['upload','channel_diagram']) {
    assert.ok(read('templates/' + template + '.html').includes("{% include '_generation_options_button.html' %}"));
  }
  const move = read('templates/_generation_options_button.html').split('<script>')[1].split('</script>')[0];
  const doc = new EventTarget();
  let jump, release, moved = 0;
  doc.getElementById = id => id === 'checkOptions'
    ? {addEventListener(type, fn) { assert.equal(type, 'click'); jump = fn; }}
    : {focus() {}, scrollIntoView() { moved++; }};
  vm.runInNewContext(move, {document: doc, AbortController, setTimeout(fn) { release = fn; }});
  const point = {detail:1, clientX:276, clientY:580, button:0};
  const allowed = (type, opts = {}) => doc.dispatchEvent(Object.assign(new Event(type, {cancelable:true}), point, opts));
  jump(point);
  assert.equal(moved, 1);
  for (const type of ['pointerdown','mousedown','click','dblclick']) {
    assert.equal(allowed(type, {clientX:278, clientY:582}), false);
  }
  release();
  assert.equal(allowed('click'), true);
  for (const change of [{detail:0}, {clientX:120}, {button:2}]) {
    jump(point);
    assert.equal(allowed('click', change), true);
    assert.equal(allowed('click'), true);
  }
  jump({detail:0});
  assert.equal(allowed('click'), true);
});
