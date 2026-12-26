// 進捗の画面（templates/progress.html の <script>）を、小さな画面の代わりの上で動かす
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.join(__dirname, '..');
const settle = async () => { for (let i = 0; i < 12; i += 1) await new Promise(resolve => setImmediate(resolve)); };

function page({status = {status:'completed'}, rows, logs = [], body = {}}) {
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
    document:{title:'', hidden:false, body:{...plain('body'), dataset:body}, getElementById:element, createElement:() => plain('new'), querySelectorAll:() => [],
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

test('上限300枚を完成義務にしない。265場面、画像141・前の絵27・素材なし97を重複なく説明', async () => {
  const rows = Array.from({length:265}, (_, i) => i < 141 ? scene(i+1)
    : scene(i+1, {filename:'', status:i < 168 ? 'hold' : 'none', display:i < 168 ? 'hold' : 'none'}));
  const p = page({status:{status:'completed', max_diagrams:300}, rows});
  await settle();
  const note = p.element('imageCountNote');
  assert.equal(note.hidden, true);  // 完了時点より前に要求した一覧は使わない
  await p.run('lastRead(0)');
  assert.equal(note.hidden, false);
  assert.match(note.textContent, /300枚は生成対象の上限.*全265場面.*141場面.*残り124場面.*前の素材を継続 27場面、素材なし 97場面/);
  assert.doesNotMatch(note.textContent, /生成失敗|不足|未確認/);
  assert.equal(p.element('failedCount').textContent, 0);
  assert.equal(p.element('attentionCount').textContent, 0);
  assert.deepEqual(p.requests, []);
  p.server.offline = true;
  await p.run('lastRead(0)');
  assert.equal(note.hidden, true);
  assert.equal(note.textContent, '');
});

test('Webの出典とファイル、素材なし、失敗、未確認を分け、再読込後に直った分を更新', async () => {
  const empty = (n, status, rest) => scene(n, {filename:'', status, ...rest});
  const p = page({status:{status:'completed', max_diagrams:20}, rows:[
    scene(1, {verify_issue:true}), empty(2,'ok',{route:'web_photo', web_local_file:'photo.jpg'}),
    empty(3,'hold'), empty(4,'none'), empty(5,'skipped'), empty(6,'thinned'), empty(7,'skipped_limit'),
    empty(8,'failed',{error:'reason'}), empty(9,'ok',{route:'web_photo', web_source_url:'https://example.org'}),
    empty(10,'ok'), empty(11,'none',{error:'reason'}), empty(12,'ok',{filename:' '})]});
  await settle();
  await p.run('lastRead(0)');
  const note = p.element('imageCountNote');
  assert.match(note.textContent, /全12場面.*のは2場面.*残り10場面.*前の素材を継続 1場面、素材なし 1場面、スキップ 1場面、間引き 1場面、上限で除外 1場面、生成失敗 1場面、Webの参照のみ 1場面、未確認 3場面/);
  p.server.rows[7] = scene(8);
  await p.run('pollRows()');
  assert.match(note.textContent, /のは3場面.*残り9場面/);
  assert.doesNotMatch(note.textContent, /生成失敗|reason|https|jpg/);
  p.run('redoing.add(2)');
  await p.run('pollRows()');
  assert.equal(note.hidden, true);
  assert.deepEqual(p.requests, []);
});

test('図解モード・生成途中・欠損・重複・上限到達時は不足の案内を追加しない', async () => {
  for (const [status, limit, rows, body] of [
      ['running', 300, [scene(1)]], ['interrupted', 300, [scene(1)]], ['cancelled', 300, [scene(1)]],
      ['completed', 300, [scene(1)], {diagramMode:'zukai'}], ['completed',300,[scene(1)], {diagramMode:'diagram'}],
      ['completed', 1, [scene(1)]], ['completed', 300, []], ['completed', 300, [scene(1),scene(1)]],
      ['completed', undefined, [scene(1)]], ['completed','300', [scene(1)]], ['completed', 400, [scene(1)]]]) {
    const p = page({status:{status, max_diagrams:limit}, rows, body});
    await settle();
    await p.run('pollRows()');
    assert.equal(p.element('imageCountNote').hidden, true);
    assert.deepEqual(p.requests, []);
  }
});

test('古い応答が遅れて到着しても、新しい一覧の画像数に戻さない', async () => {
  const p = page({status:{status:'completed', max_diagrams:300}, rows:[scene(1), scene(2)]});
  await settle();
  p.run('const savedFetch=fetch;let releaseOld;fetch=()=>new Promise(r=>releaseOld=r);const oldRead=pollRows();fetch=savedFetch');
  await p.run('pollRows()');
  await p.run('releaseOld({ok:true,headers:{get:()=>""},json:async()=>({rows:[lastRows[0]]})});oldRead');
  assert.match(p.element('imageCountNote').textContent, /全2場面.*のは2場面/);
  assert.equal(p.element('totalCount').textContent, 2);
  assert.equal(p.run('lastRows.length'), 2);
  assert.ok(p.row(2));
  assert.deepEqual(p.requests, []);
});

test('the way to make a run again from its settings appears only after it is over', async () => {
  for (const [status, shown] of [['queued', false], ['running', false], ['cancelling', false], ['completed', true], ['error', true], ['interrupted', true], ['cancelled', true]]) {
    const p = page({status:{status}, rows:[scene(1)]}); await settle();
    assert.equal(!p.element('againBox').classList.contains('hidden'), shown, status);
  }
});

test('場面がまだ無い間も、いまの状態を案内する', async () => {
  const said = async state => { const p = page({status:state, rows:[]}); await settle(); return p.element('progress-next-action').textContent; };
  assert.match(await said({status:'queued'}), /^順番を待っています/);
  assert.match(await said({status:'running'}), /^原稿を読み、場面を選んでいます/);
  assert.match(await said({status:'cancelled'}), /^生成は途中で止まりました。.*残りの生成を再開/);
  const p = page({status:{status:'running'}, rows:[scene(1, {status:'pending', filename:''})]}); await settle();
  assert.match(p.element('progress-next-action').textContent, /^素材を生成しています/);
});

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

test('a run that ends while the page is open shows every scene, not an empty list of problems', async () => {
  const begin = () => page({status:{status:'running'}, rows:[scene(1), scene(2, {status:'pending', filename:''})]});
  const finish = p => { p.server.rows = [scene(1), scene(2)]; p.server.version = 2; };
  const shown = p => [p.run('rowFilter'), ...[1, 2].filter(no => !p.row(no).classList.contains('hidden'))];
  const p = begin(); await settle();
  p.server.status = {status:'completed'}; await p.run('pollStatus()');  // 「状態」だけが先に届いた
  assert.deepEqual(shown(p), ['issues', 2]);
  finish(p); await p.run('pollRows()');
  assert.deepEqual(shown(p), ['all', 1, 2]);
  const q = begin(); await settle();
  finish(q); q.server.status = {status:'completed'}; await q.run('pollStatus()');  // 行は、画面が次に読む前に終わっている
  assert.deepEqual(shown(q), ['all', 1, 2]);
  assert.match(q.element('progress-next-action').textContent, /^生成が終わりました/);
  q.run("setRowFilter('issues')"); await q.run('pollRows()');  // 人が選んだ絞り込みは、変えない
  assert.deepEqual(shown(q), ['issues']);
});

test('種類を替えた直後の札からも、その場面の「ルート違い」を開ける', async () => {
  const p = page({rows:[scene(4)]}); await settle();
  p.run('pollRows = async () => true');  // 表の読み直しより前の、書き換えた札だけを見る
  const made = p.run("regenerateSceneWithRoute(4, 'illustration')"); await settle();
  p.requests[0].done({ok:true, no:4, filename:'4.png', route:'illustration', ts:'1'}); await made;
  assert.match(p.row(4).cells['.route-cell'].innerHTML, /イラスト.*reportRouteError\(4, event\)/);
});

test('完成した直後に表を読めなければ、読めるまで間をあけて取り直す', async () => {
  const p = page({status:{status:'running'}, rows:[scene(1), scene(2, {status:'pending', filename:''})]}); await settle();
  const again = () => { const timer = p.timers.filter(t => t.fn && t.ms === 3000).at(-1), go = timer?.fn; if (timer) timer.fn = null; return go; };
  Object.assign(p.server, {rows:[scene(1), scene(2)], version:2, offline:true});
  await p.run('lastRead(2)'); await again()(); await settle();
  assert.doesNotMatch(p.row(2).cells['.thumb-cell'].innerHTML, /2\.png/);
  p.server.offline = false;
  await again()(); await settle();
  assert.match(p.row(2).cells['.thumb-cell'].innerHTML, /2\.png/);
  assert.equal(again(), undefined);  // 読めたら終わり
  p.server.offline = true;
  await p.run('lastRead(0)');
  assert.equal(again(), undefined);  // いつまでも頼み続けない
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

test('描けなかった絵がある完了の回にだけ、足りない絵だけを描くボタンと理由を出す', async () => {
  const rows = [scene(1, {error:'1案は描けませんでした。混み合っています。', variant_error:'429'}), scene(2, {error:''})];
  const p = page({rows, body:{diagramMode:'1'}, status:{status:'completed', title:'第7回', ai_missing:3}}); await settle();
  assert.equal(p.element('resumeBox').classList.contains('hidden'), false);
  assert.equal(p.element('resumeBtn').textContent, '描けなかった 3 枚だけを描く');
  assert.match(p.element('resumeNote').textContent, /できている絵と選んだ絵は残し、同じ設計のまま/);
  assert.match(p.row(1).cells['.thumb-cell'].innerHTML, /fail-reason">1案は描けませんでした。混み合っています。/);
  assert.doesNotMatch(p.row(2).cells['.thumb-cell'].innerHTML, /fail-reason/);
  for (const status of [{status:'completed'}, {status:'completed', ai_missing:0}, {status:'running', ai_missing:3}, {status:'queued'}]) {
    const other = page({rows, status}); await settle();
    assert.equal(other.element('resumeBox').classList.contains('hidden'), true, JSON.stringify(status));
  }
  const stopped = page({rows, status:{status:'error', ai_missing:0}}); await settle();
  assert.equal(stopped.element('resumeBox').classList.contains('hidden'), false);
  assert.equal(stopped.element('resumeBtn').textContent, '残りの生成を再開');
  assert.match(stopped.element('resumeNote').textContent, /残りだけを作ります/);
});

test('図解モードの回は、1枚ごとの作り直しを候補を選ぶ画面へ案内し、文ごとの回のしくみを出さない', async () => {
  const rows = [scene(1, {route:'map', prompt_fallback:true}), scene(2, {status:'failed', filename:'', error:'画像AIが混み合っています'})];
  const p = page({rows, body:{diagramMode:'zukai'}, status:{status:'completed', title:'第7回', diagram_title:'シベリア鉄道の建設'}}); await settle();
  const text = [1, 2].map(no => Object.values(p.row(no).cells).map(cell => cell.innerHTML).join('')).join('');
  assert.match(text, /href="\/materials\/jobs\/job\?scene=1"/);
  assert.match(text, /href="\/materials\/jobs\/job\?scene=2"/);
  assert.match(text, /画像AIが混み合っています/);
  assert.doesNotMatch(text, /regenerateScene|reportRouteError|generateSkippedScene|旧:地図|「再生成」/);
  assert.match(text, /> ?🧭 地図</);
  assert.match(text, /簡易の指示で作画/);
  assert.equal(p.element('regenIssuesBtn').hidden, true);
  assert.equal(p.element('jobTitle').textContent, '第7回　シベリア鉄道の建設');
  assert.match(p.element('generationReviewText').textContent, /1 枚は、AIの指示文が間に合わず簡易の指示で描いた絵です。「比べる・直す」の画面で/);
  // 前からの図解モードの回：何も選ばない再生成だけを案内に替え、種類の替えと設計の直しは今までどおり使える
  const mode = page({rows:[...rows, scene(3, {route:'chart'}), scene(4, {status:'skipped', route:'skip', filename:''})], body:{diagramMode:'1'}}); await settle();
  const cells = no => Object.values(mode.row(no).cells).map(cell => cell.innerHTML).join('');
  for (const no of [1, 2, 3]) {
    assert.match(cells(no), new RegExp('href="/materials/jobs/job\\?scene=' + no + '"'));
    assert.match(cells(no), new RegExp('reportRouteError\\(' + no + ','));
    assert.doesNotMatch(cells(no), /regenerateScene\(/);
  }
  assert.match(cells(3), /regenerateSceneAs\(3, "diagram"/);
  assert.match(cells(4), /generateSkippedScene\(4/);
  assert.match(cells(1), /> ?🧭 地図</);
  assert.equal(mode.element('regenIssuesBtn').hidden, true);
  for (const [value, hidden] of [['1', false], ['zukai', true]]) {
    const one = page({rows:[scene(1)], body:{diagramMode:value}}); await settle();
    one.run('openModal(1)');
    assert.equal(one.element('diagramEditor').classList.contains('hidden'), hidden, value);
  }
  const usual = page({rows, status:{status:'completed', title:'第7回', diagram_title:'第7回'}}); await settle();
  assert.match(usual.row(2).cells['.thumb-cell'].innerHTML, /regenerateScene\(2/);
  assert.match(usual.row(1).cells['.route-cell'].innerHTML, /旧:地図.*reportRouteError\(1/s);
  assert.equal(usual.element('regenIssuesBtn').hidden, false);
  assert.equal(usual.element('jobTitle').textContent, '第7回');
});
