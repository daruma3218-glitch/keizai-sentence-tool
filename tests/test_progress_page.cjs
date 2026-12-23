// 進捗の画面（templates/progress.html の <script>）を、小さな画面の代わりの上で動かす
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.join(__dirname, '..');
const settle = async () => { for (let i = 0; i < 12; i += 1) await new Promise(resolve => setImmediate(resolve)); };

function page({status = {status:'completed'}, rows, logs = []}) {
  const html = fs.readFileSync(path.join(root, 'templates/progress.html'), 'utf8').replaceAll('\r\n', '\n');
  const at = html.indexOf('<script>\n    const JOB_ID') + 8, code = html.slice(at, html.indexOf('</script>', at)).replace('{{ job_id }}', 'job');
  const shared = fs.readFileSync(path.join(root, 'templates/_ask.html'), 'utf8').replace(/<\/?script>/g, '');
  const elements = new Map(), timers = [], requests = [], alerts = [], server = {status, rows, logs, version:1, gate:null}, documentEvents = {};
  const classes = () => { const set = new Set(); return {add:(...n) => n.forEach(x => set.add(x)), remove:(...n) => n.forEach(x => set.delete(x)), contains:n => set.has(n),
    toggle(n, on = !set.has(n)) { if (on) set.add(n); else set.delete(n); return on; }}; };
  const plain = id => ({id, innerHTML:'', textContent:'', value:'', hidden:false, disabled:false, style:{}, dataset:{}, children:[], classList:classes(), events:{},
    addEventListener(n, h) { this.events[n] = h; }, setAttribute() {}, getAttribute:() => null, appendChild(c) { this.children.push(c); },
    querySelectorAll:() => [], querySelector:() => null, closest:() => null});
  const decode = text => text.replace(/&quot;/g, '"').replace(/&#039;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
  let table = [];
  const makeRow = text => {
    const attrs = Object.fromEntries([...text.slice(0, text.indexOf('<td')).matchAll(/(data-[\w-]+)=("([^"]*)"|'([^']*)')/g)].map(m => [m[1], decode(m[3] ?? m[4] ?? '')]));
    const cells = Object.fromEntries(['thumb-cell', 'route-cell', 'web-cell'].map(name => { const from = text.indexOf('>', text.indexOf(name)) + 1; return ['.' + name, {innerHTML:text.slice(from, text.indexOf('</td>', from))}]; }));
    return {classList:classes(), dataset:{no:attrs['data-no']}, getAttribute:n => attrs[n] ?? null, setAttribute(n, v) { attrs[n] = String(v); }, querySelector:s => cells[s] || null, cells};
  };
  const element = id => {
    if (!elements.has(id)) {
      const item = plain(id);
      if (id === 'rowsTbody') {
        Object.defineProperty(item, 'innerHTML', {get:() => '', set:v => { table = v.split('<tr ').slice(1).map(makeRow); }});
        item.querySelectorAll = () => table; item.querySelector = s => table.find(tr => s.includes('"' + tr.dataset.no + '"')) || null;
      }
      elements.set(id, item);
    }
    return elements.get(id);
  };
  const signedOut = {ok:false, status:0, type:'opaqueredirect', headers:{get:() => null}, json:async () => { throw new Error('opaque'); }};
  const answer = body => ({ok:true, status:200, headers:{get:n => n === 'ETag' ? String(server.version) : null}, json:async () => JSON.parse(JSON.stringify(body)), text:async () => JSON.stringify(body)});
  const context = vm.createContext({console, window:{}, FormData, AbortController, URL, location:{href:''}, StudioStatus:require('../static/studio_status.js'),
    alert:text => alerts.push(text), confirm:() => true, prompt:() => '',
    document:{title:'', hidden:false, body:plain('body'), getElementById:element, createElement:() => plain('new'), querySelectorAll:() => [],
      querySelector:s => s.startsWith('tr[data-no') ? element('rowsTbody').querySelector(s) : s.startsWith('meta') ? {content:'csrf'} : null,
      addEventListener(n, h) { (documentEvents[n] ||= []).push(h); }},
    setTimeout:(fn, ms) => { timers.push({fn, ms}); return timers.length; }, clearTimeout(id) { if (timers[id - 1]) timers[id - 1].fn = null; },
    fetch:async url => {
      if (server.offline) throw new TypeError('Failed to fetch');
      if (server.signedOut) return signedOut;
      if (url.includes('/api/regenerate/')) return new Promise((resolve, reject) => requests.push({no:url.split('/').at(-1), done:body => resolve(answer(body)), fail:reject}));
      if (url.includes('/api/logs/')) { if (server.gate) await new Promise(resolve => server.gate.push(resolve)); return answer({logs:server.logs.slice(Number(url.split('since=')[1]))}); }
      return answer(url.includes('/api/status/') ? server.status : url.includes('/api/rows/') ? {rows:server.rows} : {});
    }});
  vm.runInContext(shared + code, context);
  return {element, timers, requests, alerts, server, documentEvents, run:text => vm.runInContext(text, context), row:no => table.find(tr => tr.dataset.no === String(no))};
}
const scene = (no, more = {}) => ({no, sentence:'文' + no, chapter_title:'第1章', status:'ok', filename:no + '.png', route:'diagram', engine:'ai', display:'image', ...more});

test('a scene being made again is not asked for twice, and keeps its mark until it is done', async () => {
  const p = page({rows:[scene(1), scene(2)]}); await settle();
  const first = p.run("regenerateSceneWithRoute(1, 'diagram')"); await settle();
  assert.equal(p.requests.length, 1);
  const working = p.row(1).cells['.thumb-cell'].innerHTML;
  p.server.version = 2; await p.run('pollRows()'); await settle();  // 数秒ごとの見直し。サーバーの記録は、まだ前の絵のまま
  assert.equal(p.row(1).cells['.thumb-cell'].innerHTML, working);
  const second = await p.run("regenerateSceneWithRoute(1, 'illustration')");
  assert.equal(p.requests.length, 1);
  assert.equal(second.ok, false);
  assert.match(p.alerts.at(-1), /いま作り直しています/);
  p.run("regenerateSceneWithRoute(2, 'diagram')"); await settle();
  assert.equal(p.requests.length, 2);  // ほかの場面は頼める
  p.server.rows = [scene(1, {filename:'1_new.png'}), scene(2)]; p.server.version = 3;
  p.requests[0].done({ok:true, no:1, filename:'1_new.png', route:'diagram', ts:'1'}); await first; await settle();
  assert.match(p.row(1).cells['.thumb-cell'].innerHTML, /1_new\.png/);
  p.run("regenerateSceneWithRoute(1, 'diagram')"); await settle();
  assert.equal(p.requests.length, 3);  // 終わった後は、また頼める
});

test('the button for all failed scenes stays off until the last one is done', async () => {
  const failed = no => scene(no, {status:'failed', filename:'', error:'timeout'});
  const p = page({rows:[1, 2, 3].map(failed)}); await settle();
  const button = p.element('regenIssuesBtn');
  assert.equal(button.disabled, false);
  const all = p.run('regenerateVisibleIssues()'); await settle();
  assert.deepEqual([button.disabled, p.requests.length], [true, 2]);
  p.server.rows = [scene(1), failed(2), failed(3)]; p.server.version = 2;
  p.requests[0].done({ok:true, no:1, filename:'1.png', route:'diagram', ts:'1'}); await settle();
  await p.run('pollRows()'); await settle();
  assert.deepEqual([button.disabled, p.requests.length], [true, 3]);
  await p.run('regenerateVisibleIssues()'); await settle();  // もう一度押しても、重ねて頼まない
  assert.equal(p.requests.length, 3);
  p.server.rows = [scene(1), scene(2), failed(3)]; p.server.version = 3;
  p.requests[1].done({ok:true, no:2, filename:'2.png', route:'diagram', ts:'1'});
  p.requests[2].fail(new Error('通信できませんでした')); await all; await settle();
  assert.equal(button.disabled, false);  // 残った失敗は、もう一度頼める
});

test('a log line is shown once even when the page asks twice at the same time', async () => {
  const p = page({rows:[], logs:[]}); await settle();
  const lines = () => [...p.run('els.logsContainer.children')].map(line => line.innerHTML.match(/(一|二|三)つ目/)[0]);
  p.server.logs = ['一つ目', '二つ目'].map(message => ({time:'10:00:00', category:'system', message, detail:''}));
  p.server.gate = [];
  const both = [p.run('pollLogs()'), p.run('pollLogs()')]; await settle();
  const waiting = p.server.gate; p.server.gate = null;
  assert.equal(waiting.length, 1);
  waiting.forEach(open => open()); await Promise.all(both); await settle();
  p.server.logs.push({time:'10:00:01', category:'system', message:'三つ目', detail:''});
  await p.run('pollLogs()'); await settle();
  assert.deepEqual(lines(), ['一つ目', '二つ目', '三つ目']);
});

test('an expired login and a lost connection are told apart, in Japanese', async () => {
  const p = page({status:{status:'interrupted'}, rows:[scene(1)]}); await settle();
  const notice = p.element('connectionNotice');
  p.server.signedOut = true; await p.run('pollStatus()');
  assert.match(notice.textContent, /ログインが切れました/);
  assert.equal(notice.classList.contains('hidden'), false);
  await p.element('resumeBtn').events.click();
  assert.match(notice.textContent, /別のタブで素材スタジオを開いてログインし/);
  p.server.signedOut = false; p.server.offline = true;
  await p.element('cancelBtn').events.click();
  assert.match(notice.textContent, /通信が途切れました/);
  await p.run("useChartVariant(1, 'screen')");
  assert.match(p.alerts.at(-1), /入れ替えに失敗しました。通信が途切れました/);
  p.server.offline = false; await p.run('pollStatus()');
  assert.equal(notice.classList.contains('hidden'), true);
});

test('a photo turned into a drawing can still be changed back from the found photos', async () => {
  const candidates = [1, 2].map(n => ({thumb_url:'https://example.org/' + n + '.jpg', page_url:'https://example.org/' + n}));
  const p = page({rows:[scene(1, {web_candidates:candidates}), scene(2, {web_candidates:candidates.slice(0, 1)}), scene(3)]}); await settle();
  assert.match(p.row(1).cells['.web-cell'].innerHTML, /候補\(2\)/);
  assert.doesNotMatch(p.row(2).cells['.web-cell'].innerHTML, /候補/);
  assert.match(p.row(3).cells['.web-cell'].innerHTML, /―/);
});
