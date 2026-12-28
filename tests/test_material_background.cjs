const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const tick = () => new Promise(resolve => setImmediate(resolve));

// reopened：前の画面の localStorage とサーバーの中身を渡すと、画面を閉じて開き直した時になる
function fixture(saved = [], prepare = () => {}, reopened = null) {
  const elements = new Map(), calls = [], work = [], resumes = [], notices = [], timers = [], failures = [], windowEvents = {};
  const storage = reopened?.storage || new Map([['material.pending.v1.sample', JSON.stringify(saved)]]);
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      value:'', textContent:'', innerHTML:'', hidden:false, disabled:false, open:false,
      complete:true, naturalWidth:640,
      dataset:{}, files:[], events:{}, classList:{toggle() {}, add() {}, remove() {}},
      addEventListener(name, handler) { this.events[name] = handler; },
      setAttribute() {}, removeAttribute() {}, focus() {},
      showModal() { this.open = true; }, close() { this.open = false; },
      getBoundingClientRect() { return {top:0, bottom:100}; },
      closest(selector) { return selector === '.note-field' ? element(id + '-box') : null; },
      querySelector(selector) { return selector === '.note-state' ? element(id + '-state') : null; }, querySelectorAll() { return []; }, before() {}, append() {}
    });
    return elements.get(id);
  }
  const scenes = [1,2,3].map(no => {
    const scene = element('scene-' + no); scene.dataset.no = String(no);
    const actions = ['generate','edit','flip','upload','select','preview','compare'].map(action => {
      const button = element(no + '-' + action); button.dataset.action = action;
      button.closest = selector => selector === '.scene' ? scene : selector === 'button[data-action]' ? button : null;
      return button;
    });
    scene.querySelector = selector => selector === '.scene-operation' ? element(no + '-status') : null;
    scene.querySelectorAll = selector => selector.includes('data-action') ? actions.slice(0,4) : [];
    scene.actions = actions;
    return scene;
  });
  let latest = reopened?.latest || {status:'completed', rows:[1,2,3].map(no => ({no, chapter_index:1, sentence:'Scene ' + no, display:'image'})),
    library:{revision:1,selection_revision:1,selections:{},flags:{},display:{},requests:{},
      candidates:{'1':[{id:'one',label:'Original'}],'2':[{id:'two',label:'Original'}]}}};
  const copy = value => JSON.parse(JSON.stringify(value));
  prepare({latest, storage, element, failures});  // 最初の読み込みより前に用意する物
  const context = vm.createContext({console, FormData, crypto:require('node:crypto').webcrypto,
    URLSearchParams, location:{search:''},
    MaterialComments:{mount:() => ({openScenes:new Map(), label:() => 'コメント', start() {}, selectImage() {}, variant() {}})},
    setTimeout:(fn, ms) => { timers.push({fn, ms}); return timers.length; }, clearTimeout(id) { if (timers[id - 1]) timers[id - 1].fn = null; },
    requestAnimationFrame:fn => fn(),
    localStorage:{getItem:key => storage.get(key), setItem:(key,value) => storage.set(key,value), removeItem:key => storage.delete(key)},
    window:{materialJobId:'sample',scrollY:0,scrollTo() {},addEventListener(name, handler) { (windowEvents[name] ||= []).push(handler); }},
    MaterialWaiting:require('../static/material_waiting.js'),
    document:{getElementById:element,activeElement:null,hidden:false,addEventListener(name, handler) { (windowEvents[name] ||= []).push(handler); },querySelector:() => null,
      querySelectorAll(selector) { return selector === '.scene' ? scenes : selector.startsWith('#rows button') ? [...scenes.flatMap(s => s.actions), element('review-next')] : []; }},
    MaterialView:require('../static/material_view.js'), StudioStatus:require('../static/studio_status.js'),
    Studio:{escape:value => String(value ?? ''), notice:(...args) => notices.push(args),
      willRecover:error => !error.status || [401,408,429,502,503,504].includes(error.status),
      showStorage:status => { element('storage-notice').textContent = status?.message || ''; },
      api:async (url, options = {}) => {
        calls.push({url,options});
        const failure = failures.find(item => url.endsWith(item.url) && (item.times ?? 1) > 0);
        if (failure) { failure.times = (failure.times ?? 1) - 1; failure.before?.(latest); throw Object.assign(new Error(failure.message || '失敗'), failure.error); }
        if (url.endsWith('/variant')) return new Promise((resolve,reject) => work.push({resolve,reject,options}));
        if (url.endsWith('/selection')) {
          const body = JSON.parse(options.body);
          latest.library.selection_revision += 1; latest.library.revision += 1;
          if (body.action === 'select') { latest.library.selections[body.no] = body.candidate_id; latest.library.display[body.no] = 'image'; }
          else { latest.library.display[body.no] = body.action; delete latest.library.selections[body.no]; }
        }
        if (url.endsWith('/edit-note')) {
          const body = JSON.parse(options.body), notes = latest.library.edit_notes ||= {}, now = notes[body.candidate_id] || '';
          if (body.note !== now && body.before !== now) throw Object.assign(new Error('ほかの人が書き換えました'), {status:409,code:'edit_note_changed',current:now});
          notes[body.candidate_id] = body.note; latest.library.revision += 1;
        }
        if (url.endsWith('/handoff')) return latest.handoff || {ready_for_editing:false,review_comments:{open:0},missing:[],source_job_status:'completed'};
        return copy(latest);
      }},
    StudioOperation:{resume:(id, options) => new Promise((resolve,reject) => resumes.push({id,options,resolve,reject}))}
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/material_flag_review.js'),'utf8'),context);
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/material_library.js'),'utf8'),context);
  async function submit(no) {
    await element('rows').events.click({target:element(no + '-generate')});
    await element('variant-form').events.submit({preventDefault() {}});
    await tick();
  }
  // 時間のたった知らせ（最後に予約された ms のもの）を動かす
  const elapse = ms => timers.filter(timer => timer.fn && timer.ms === ms).at(-1).fn();
  const sent = path => calls.filter(call => call.url.endsWith(path)).map(call => JSON.parse(call.options.body));
  function choose(action, no = '1', candidate = 'one') {
    const button = {dataset:{unsaved:action}}; button.closest = selector => selector === 'button[data-unsaved]' ? button : {dataset:{id:candidate, kind:no}};
    return button;
  }
  function write(text, id = 'one', no = '1') {
    element('rows').events.input({target:{value:text, dataset:{noteFor:id, no}, classList:{contains:name => name === 'edit-note-input'}}, isComposing:false});
  }
  const leaves = () => { let asked = false; windowEvents.beforeunload[0]({preventDefault() { asked = true; }}); return asked; };
  return {element,submit,work,resumes,calls,notices,storage,timers,failures,elapse,sent,choose,write,leaves,windowEvents,document:context.document,globals:context,get latest() {return latest;},set latest(v) {latest=v;}};
}

test('generation leaves review and another scene usable, allows two requests and blocks a duplicate', async () => {
  const f = fixture(); await tick();
  await f.submit(1);
  assert.equal(f.element('1-generate').disabled, true);
  assert.equal(f.element('2-generate').disabled, false);
  assert.equal(f.element('1-select').disabled, false);
  assert.equal(f.element('review-next').disabled, false);
  assert.equal(f.element('variant-dialog').open, false);
  await f.submit(1);
  assert.equal(f.work.length, 1);
  await f.submit(2);
  assert.equal(f.work.length, 2);
  f.work[1].options.onWait({waiting:true});
  assert.match(f.element('2-status').textContent, /順番待ち/);
  f.element('review-next').events.click();
  assert.equal(f.element('preview-dialog').open, true);
  assert.equal(f.element('review-next-scene').disabled, false);
});

test('completion reads current adoption instead of an old response and releases only its own scene', async () => {
  const f = fixture(); await tick(); await f.submit(1); await f.submit(2);
  f.latest.library.revision = 6; f.latest.library.selections['2'] = 'two';
  f.work[0].resolve({library:{revision:2,selections:{}}}); await tick(); await tick();
  assert.equal(f.element('1-generate').disabled, false);
  assert.equal(f.element('2-generate').disabled, true);
  assert.match(f.element('adoption-count').textContent, /^1 \/ 3/);
  assert.ok(f.calls.some(call => call.url === '/api/material-jobs/sample' && call.options.cache === 'no-store'));
});

test('reloading pending work resumes polling with no generation POST', async () => {
  const id = 'c'.repeat(32);
  const f = fixture([{request_id:id,no:'1',kind:'generate'}]); await tick();
  assert.equal(f.resumes.length, 1, JSON.stringify(f.notices)); assert.equal(f.resumes[0].id, id);
  assert.equal(f.work.length, 0);
  assert.equal(f.element('2-generate').disabled, false);
});

test('a saved terminal 500 with no library entry releases the scene after reload', async () => {
  const id = 'd'.repeat(32);
  const f = fixture([{request_id:id,no:'1',kind:'generate',state:'uncertain'}]); await tick();
  f.latest.library.selections['2'] = 'two';
  f.latest.library.selection_revision += 1; f.latest.library.revision += 1;
  f.resumes[0].resolve({ok:false,status:500,operationFinished:true,json:async () => { throw new Error('HTML'); }});
  await tick();
  assert.equal(f.element('1-generate').disabled, false);
  assert.deepEqual(JSON.parse(f.storage.get('material.pending.v1.sample')), []);
  assert.equal(f.work.length, 0);
  assert.match(f.element('1-status').textContent, /もう一度/);
  assert.match(f.element('adoption-count').textContent, /^1 \/ 3/);
});

test('a live disk-full response unlocks the button and preserves the capacity message', async () => {
  const f = fixture(); await tick(); await f.submit(1);
  const message = 'サーバーの空き容量が足りず、候補の作成を開始できませんでした。';
  f.work[0].reject(Object.assign(new Error(message), {status:507,operationFinished:true}));
  await tick();
  assert.equal(f.element('1-generate').disabled, false);
  assert.equal(f.element('1-status').textContent, message);
  assert.equal(f.work.length, 1);
});

test('a failed save releases the scene and refreshes the warning even on the same revision', async () => {
  const id = 'f'.repeat(32);
  const f = fixture([{request_id:id,no:'1',kind:'upload',state:'uncertain'}]);
  f.latest.library.requests[id] = {no:'1',status:'running',operation_id:id};
  await tick();
  assert.equal(f.element('1-upload').disabled, true);
  f.latest.library.requests[id].status = 'failed';
  f.latest.storage = {level:'low',message:'残り約1.75 GB'};
  f.resumes[0].resolve({ok:false,status:507,operationFinished:true,json:async () => ({error:'空き容量不足'})});
  await tick();
  assert.equal(f.element('storage-notice').textContent, '残り約1.75 GB');
  assert.equal(f.element('1-upload').disabled, false);
  assert.deepEqual(JSON.parse(f.storage.get('material.pending.v1.sample')), []);
  assert.equal(f.work.length, 0);
});

test('a polling timeout without a library entry keeps checking the original operation', async () => {
  const id = 'e'.repeat(32);
  const f = fixture([{request_id:id,no:'1',kind:'generate'}]); await tick();
  f.resumes[0].resolve({ok:false,status:504,json:async () => ({error:'通信を確認してください'})});
  await tick();
  assert.equal(f.element('1-generate').disabled, true);
  assert.equal(JSON.parse(f.storage.get('material.pending.v1.sample'))[0].request_id, id);
  assert.equal(f.work.length, 0);
});

test('failure stays on its scene and does not cancel another request or retry a paid generation', async () => {
  const f = fixture(); await tick(); await f.submit(1); await f.submit(2);
  f.work[0].reject(Object.assign(new Error('生成に失敗しました'),{status:409})); await tick(); await tick();
  assert.match(f.element('1-status').textContent,/生成に失敗/);
  assert.equal(f.element('1-generate').disabled, false);
  assert.equal(f.element('2-generate').disabled, true);
  assert.equal(f.work.length, 2);
});

test('adoption request carries its independent selection revision during background work', async () => {
  const f = fixture(); await tick(); await f.submit(1);
  f.element('review-next').events.click();
  await f.element('review-adopt').events.click();
  const request = f.calls.find(call => call.url.endsWith('/selection'));
  assert.equal(JSON.parse(request.options.body).selection_revision, 1);
  assert.equal(f.element('1-generate').disabled, true);
  assert.equal(f.element('2-generate').disabled, false);
});

test('a failed request shows its reason after reload and reopens with the typed instruction', async () => {
  const f = fixture([], ({latest}) => {
    latest.failures = {'1':{request_id:'a'.repeat(32),kind:'edit',error:'画像AIが絵を返しませんでした。',instruction:'矢印を赤くする',candidate_id:'one'}};
  });
  await tick();
  assert.match(f.element('1-status').textContent, /絵を返しませんでした/);
  f.element('review-next').events.click();
  const again = f.element('review-again');
  assert.equal(again.hidden, false);
  const button = {dataset:{action:'retry'}}; button.closest = () => button;
  again.events.click({target:button});
  assert.equal(f.element('variant-dialog').open, true);
  assert.equal(f.element('instruction').value, '矢印を赤くする');
  assert.equal(f.work.length, 0);  // 押しただけでは作らない（文を直せる）
});

test('a failure can be dismissed and stays hidden', async () => {
  const f = fixture([], ({latest}) => {
    latest.failures = {'1':{request_id:'b'.repeat(32),kind:'generate',error:'混み合っています',instruction:''}};
  });
  await tick();
  f.element('review-next').events.click();
  const button = {dataset:{action:'dismiss'}}; button.closest = () => button;
  f.element('review-again').events.click({target:button});
  assert.equal(f.element('1-status').hidden, true);
  assert.deepEqual(JSON.parse(f.storage.get('material.failures.hidden.v1.sample')), ['b'.repeat(32)]);
});

test('closing the dialog without sending keeps the draft for the same scene and operation only', async () => {
  const f = fixture(); await tick();
  await f.element('rows').events.click({target:f.element('1-generate')});
  f.element('instruction').value = '主役を大きく';
  f.element('variant-dialog').close(); f.element('variant-dialog').events.close();
  await f.element('rows').events.click({target:f.element('2-generate')});
  assert.equal(f.element('instruction').value, '');
  await f.element('rows').events.click({target:f.element('1-generate')});
  assert.equal(f.element('instruction').value, '主役を大きく');
});

test('a choice made while another person changed a different scene is saved without a manual retry', async () => {
  const f = fixture(); await tick();
  f.element('review-next').events.click();
  f.failures.push({url:'/selection',error:{status:409},message:'別の操作で更新されています。読み込み直してください',
    before:latest => { latest.library.selections['2'] = 'two'; latest.library.selection_revision += 1; latest.library.revision += 1; }});
  await f.element('review-adopt').events.click();
  const sent = f.calls.filter(call => call.url.endsWith('/selection')).map(call => JSON.parse(call.options.body));
  assert.deepEqual(sent.map(body => body.selection_revision), [1, 2]);
  assert.equal(f.latest.library.selections['1'], 'one');
  assert.match(f.element('review-status').textContent, /採用を保存しました/);
});

test('a choice on a scene that somebody else changed is not overwritten', async () => {
  const f = fixture(); await tick();
  f.element('review-next').events.click();
  f.failures.push({url:'/selection',error:{status:409},message:'別の操作で更新されています。読み込み直してください',
    before:latest => { latest.library.display['1'] = 'none'; latest.library.selection_revision += 1; latest.library.revision += 1; }});
  await f.element('review-adopt').events.click();
  assert.equal(f.calls.filter(call => call.url.endsWith('/selection')).length, 1);
  assert.equal(f.latest.library.selections['1'], undefined);
  assert.match(f.element('review-status').textContent, /先に変わっています/);
});

test('choices made during an update are kept in order and sent when the studio is back', async () => {
  const f = fixture(); await tick();
  f.element('review-next').events.click();
  f.failures.push({url:'/selection',error:{status:503,code:'deployment_pending'},times:1});
  await f.element('review-adopt').events.click();
  assert.equal(f.element('update-state').hidden, false);
  assert.match(f.element('update-state').textContent, /1件は保存待ち/);
  assert.match(f.element('1-status').textContent, /保存待ち/);
  f.element('review-scene-none').events.click();   // 待っている間の変更も、順番どおりに後ろへ
  await tick();
  assert.match(f.element('update-state').textContent, /2件は保存待ち/);
  await f.timers.filter(timer => timer.fn && timer.ms === 10000).at(-1).fn();
  const sent = f.calls.filter(call => call.url.endsWith('/selection')).map(call => JSON.parse(call.options.body).action);
  assert.deepEqual(sent, ['select','select','none']);
  assert.equal(f.element('update-state').hidden, true);
  assert.match(f.notices.at(-1)[0], /2件を保存しました/);
});

test('the saved contents stay visible while the studio is being replaced', async () => {
  const f = fixture([], ({failures}) => failures.push({url:'/sync',error:{status:503,code:'deployment_pending'}}));
  await tick(); await tick();
  assert.equal(f.element('update-state').hidden, false);
  assert.match(f.element('update-state').textContent, /入れ替えています/);
  assert.match(f.element('adoption-count').textContent, /^0 \/ 3/);
  await f.timers.filter(timer => timer.fn && timer.ms === 20000).at(-1).fn();
  await tick(); await tick();
  assert.equal(f.element('update-state').hidden, true);
});

test('a batch makes only the chosen empty scenes, two at a time, and stops for a busy studio', async () => {
  const f = fixture([], ({latest, element}) => {
    latest.rows = [1,2,3,4,5].map(no => ({no, chapter_index:1, sentence:'Scene ' + no, display:no === 1 ? 'image' : 'none', route:no === 5 ? 'illustration' : 'skip'}));
    latest.rows.push({no:6, chapter_index:1, sentence:'', display:'none', route:'skip'});
    latest.library.candidates = {'1':[{id:'one',label:'Original'}]};
    element('batch-type').options = ['', 'diagram', 'illustration'].map(value => ({value}));
    element('batch-type').value = '';
  });
  await tick(); await tick();
  const pick = no => f.element('rows').events.change({target:{dataset:{batch:String(no)}, checked:true}});
  [5,3,2].forEach(pick);
  f.element('batch-start').events.click();
  assert.equal(f.element('batch-dialog').open, true);
  assert.equal(f.work.length, 0);
  f.element('batch-confirm').events.click();
  await tick(); await tick();
  assert.deepEqual(f.work.map(item => item.options.body.get('no')), ['2','3']);
  assert.equal(f.work[0].options.body.get('target_type'), 'illustration');  // この回で一番多い種類
  const finish = async no => {
    const id = f.work.find(item => item.options.body.get('no') === no).options.body.get('request_id');
    f.latest.library.candidates[no] = [{id:'made-' + no,label:'追加の候補',request_id:id}];
    f.latest.library.requests[id] = {no,status:'completed'}; f.latest.library.revision += 1;
    f.work.find(item => item.options.body.get('no') === no).resolve({}); await tick(); await tick();
  };
  await finish('2');
  assert.deepEqual(f.work.map(item => item.options.body.get('no')), ['2','3','5']);
  assert.equal(f.work[2].options.body.get('target_type'), null);  // 元の種類がある場面は、その種類のまま
  await finish('3');
  f.work[2].reject(Object.assign(new Error('混み合っています'), {status:429})); await tick(); await tick();
  assert.match(f.element('batch-state').textContent, /混み合っています.*残り 1場面/);
  assert.equal(f.work.length, 3);
  await f.timers.filter(timer => timer.fn && timer.ms === 60000).at(-1).fn();
  await tick();
  assert.equal(f.work.length, 4);
  f.work.shift(); f.work.shift(); f.work.shift();
  await finish('5');
  assert.match(f.element('batch-state').textContent, /3場面できました/);
  f.element('batch-review').events.click();
  assert.equal(f.element('preview-dialog').open, true);
});

test('an unfinished batch waits for the person after a reload instead of spending money', async () => {
  const f = fixture([], ({storage}) => storage.set('material.batch.v1.sample', JSON.stringify({queue:['3'],done:['2'],failed:[],type:'diagram'})));
  await tick(); await tick();
  assert.equal(f.work.length, 0);
  assert.match(f.element('batch-state').textContent, /途中で止まっています.*残り 1場面/);
  f.element('batch-continue').events.click();
  await tick(); await tick();
  assert.deepEqual(f.work.map(item => [item.options.body.get('no'), item.options.body.get('target_type')]), [['3','diagram']]);
});

const outage = {status:503, code:'deployment_pending'};
const adopt = async f => { f.element('review-next').events.click(); await f.element('review-adopt').events.click(); };
const reopen = f => fixture([], () => {}, {storage:f.storage, latest:f.latest});
const kept = f => JSON.parse(f.storage.get('material.waiting.v1.sample') || '[]');

test('a choice made during an update survives closing the page and is saved on the next visit', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:outage});
  await adopt(f);
  assert.equal(f.leaves(), true);
  assert.equal(kept(f).length, 1);
  const next = reopen(f); await tick(); await tick(); await tick();
  assert.equal(next.latest.library.selections['1'], 'one');
  assert.deepEqual(kept(next), []);
  assert.match(next.notices.at(-1)[0], /待っていた変更 1件を保存しました/);
  assert.equal(next.leaves(), false);
});

test('a waiting choice never replaces what somebody else chose meanwhile, and stays until the person decides', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:outage});
  await adopt(f);
  f.latest.library.display['1'] = 'none'; f.latest.library.selection_revision += 1; f.latest.library.revision += 1;
  await f.elapse(10000);
  assert.equal(f.latest.library.selections['1'], undefined);
  assert.equal(f.sent('/selection').length, 1);  // 送り直していない
  assert.equal(f.element('unsaved-changes').hidden, false);
  assert.match(f.element('unsaved-changes').innerHTML, /場面 1：採用.*「Original」.*ほかの操作でこの場面が変わりました/);
  assert.match(f.element('1-status').textContent, /保存できなかった変更があります/);
  // 残っている間は書き出せない
  await f.element('download').events.click({preventDefault() {}});
  assert.match(f.notices.at(-1)[0], /1件が、まだ保存されていません.*保存するかやめるか/);
  assert.equal(f.element('export-dialog').open, false);
  // 開き直しても残っている。「自分の変更を保存する」で、いまの場面から保存する
  const next = reopen(f); await tick(); await tick();
  assert.equal(next.element('unsaved-changes').hidden, false);
  next.element('unsaved-changes').events.click({target:next.choose('save', undefined, kept(next)[0].id)});
  await tick(); await tick(); await tick();
  assert.equal(next.latest.library.selections['1'], 'one');
  assert.equal(next.element('unsaved-changes').hidden, true);
  await next.element('download').events.click({preventDefault() {}});
  assert.equal(next.element('export-dialog').open, true);
});

test('図解スタジオと同じ作り方の回は、書き出す番号と、その番号を入れた理由を見せる', async () => {
  const table = {start:1,last:5,chosen:false,images:0,suggested:6,why:'前の章「鉄道」が 1〜5 なので、続きの番号を入れてあります。'};
  const f = fixture([], ({latest, element}) => {
    latest.handoff = {ready_for_editing:true,review_comments:{open:0},missing:[],source_job_status:'completed',table};
    Object.defineProperty(element('export-start'), 'valueAsNumber', {get() { return Number(this.value); }});
    element('export-start').validity = {valid:true};
  }); await tick();
  await f.element('download').events.click({preventDefault() {}});
  assert.equal(f.element('export-dialog').open, true);  // 確認する事が無くても、番号を確かめてから書き出す
  assert.deepEqual([f.element('export-start').value, f.element('export-range').textContent, f.element('export-why').textContent], [6, '6〜10', table.why]);
  assert.match(f.element('export-warning').textContent, /採用した画像はまだ0枚なので、書き出しても画像は入りません/);
  f.latest.handoff = {...f.latest.handoff, table:{...table,start:31,last:35,chosen:true,images:3,why:'前に書き出した時の番号を入れてあります。'}};
  await f.element('download').events.click({preventDefault() {}});
  assert.deepEqual([f.element('export-start').value, f.element('export-range').textContent, f.element('export-warning').textContent], [31, '31〜35', '']);
});

test('国境のデータから描く地図は、画像代の文と2案の欄を出さない', async () => {
  const f = fixture([], ({latest}) => { latest.rows[0].route = 'map'; latest.rows[1].route = 'diagram'; }); await tick();
  const ask = async no => {
    await f.element('rows').events.click({target:f.element(no + '-generate')});
    return [f.element('count-field').hidden, /従量料金/.test(f.element('variant-help').textContent), /画像代はかかりません/.test(f.element('variant-help').textContent)];
  };
  assert.deepEqual(await ask(1), [false, true, false]);  // ふつうの回の地図は、画像AIが描く
  f.globals.window.materialByZukai = true;
  assert.deepEqual(await ask(1), [true, false, true]);
  assert.deepEqual(await ask(2), [false, true, false]);
});

test('an unsaved change can be dropped, and choosing again in the scene also clears it', async () => {
  for (const again of [false, true]) {
    const f = fixture(); await tick();
    f.failures.push({url:'/selection', error:outage});
    await adopt(f);
    f.latest.library.display['1'] = 'none'; f.latest.library.selection_revision += 1; f.latest.library.revision += 1;
    await f.elapse(10000);
    assert.equal(kept(f).length, 1);
    if (again) { f.element('review-scene-none').events.click(); await tick(); }
    else f.element('unsaved-changes').events.click({target:f.choose('drop', undefined, kept(f)[0].id)});
    await tick();
    assert.deepEqual(kept(f), []);
    assert.equal(f.element('unsaved-changes').hidden, true);
  }
});

test('a choice saved without its answer is not sent twice', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:{}, message:'通信できませんでした', before:latest => {
    latest.library.selections['1'] = 'one'; latest.library.display['1'] = 'image'; latest.library.selection_revision += 1; latest.library.revision += 1;
  }});
  await adopt(f);
  assert.match(f.element('update-state').textContent, /サーバーにつながりません.*1件は保存待ち.*閉じても/);
  await f.elapse(10000);
  assert.equal(f.sent('/selection').length, 1);
  assert.deepEqual(kept(f), []);
  assert.equal(f.element('update-state').hidden, true);
});

test('a choice left from an earlier day asks before it is saved', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:outage});
  await adopt(f);
  f.storage.set('material.waiting.v1.sample', JSON.stringify(kept(f).map(item => ({...item, at:Date.now() - 2 * 86400000}))));
  const next = reopen(f); await tick(); await tick();
  assert.equal(next.sent('/selection').length, 0);
  assert.match(next.element('unsaved-changes').innerHTML, /前に押したまま、保存できていない変更です/);
});

test('a failure that keeps coming back is handed to the person instead of blocking the others', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:{status:500}, times:5});
  await adopt(f);
  f.element('review-next-scene').events.click(); await f.element('review-adopt').events.click();  // 場面2
  await f.elapse(10000);
  for (let i = 0; i < 3; i += 1) await f.elapse(15000);
  assert.match(f.element('unsaved-changes').innerHTML, /場面 1：採用/);
  assert.equal(f.latest.library.selections['1'], undefined);
  assert.equal(f.latest.library.selections['2'], 'two');  // 後ろの変更は保存できている
  assert.equal(f.element('update-state').hidden, true);
});

test('an expired page keeps the choice and lets the person reload', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:{status:403}, message:'画面を再読み込みして操作してください'});
  await adopt(f);
  assert.match(f.element('update-state').textContent, /画面を再読み込みして操作してください。.*画面を読み込み直すと、続けて保存します/);
  assert.equal(f.leaves(), false);
  const next = reopen(f); await tick(); await tick(); await tick();
  assert.equal(next.latest.library.selections['1'], 'one');
});

test('undo takes back the last waiting change but not the one being sent', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:outage});
  await adopt(f);
  f.element('review-scene-none').events.click(); await tick();
  assert.equal(kept(f).length, 2);
  f.element('undo').events.click(); await tick();
  assert.deepEqual(kept(f).map(item => item.action), ['select']);
  const sending = f.elapse(10000);
  f.element('undo').events.click();
  assert.match(f.notices.at(-1)[0], /いま保存しているところです/);
  await sending;
  assert.equal(f.latest.library.selections['1'], 'one');
});

test('reading again in the background never locks the buttons', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/sync', error:outage});
  await f.element('refresh').events.click(); await tick();
  assert.equal(f.element('update-state').hidden, false);
  const reading = f.elapse(20000);
  assert.equal(f.element('1-select').disabled, false);
  await reading;
  assert.equal(f.element('update-state').hidden, true);
});

test('読み込みに失敗した画像は採用せず、再読み込みに成功してから進める', async () => {
  const f = fixture(); await tick();
  f.element('review-next').events.click();
  const image = f.element('preview-image'), advance = f.element('review-adopt-next');
  image.naturalWidth = 0;
  image.events.error();
  assert.equal(advance.disabled, true);
  assert.equal(f.element('review-retry').hidden, false);
  await advance.events.click();
  assert.equal(f.latest.library.selections['1'], undefined);
  f.element('review-retry').events.click();
  image.naturalWidth = 640;
  image.events.load();
  assert.equal(advance.disabled, false);
  await advance.events.click();
  assert.equal(f.latest.library.selections['1'], 'one');
});

test('the scene after a waiting adoption is the next one, not the same one again', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:outage});
  f.element('review-next').events.click();
  await f.element('review-adopt-next').events.click();
  assert.match(f.element('review-status').textContent, /前の場面の採用は保存待ちです/);
  assert.equal(f.element('review-adopt-next').disabled, true);
  await f.element('review-adopt-next').events.click();
  assert.equal(kept(f).length, 1);
  f.elapse(400);
  assert.equal(f.element('review-adopt').disabled, false);
  await f.element('review-adopt').events.click();
  assert.deepEqual(kept(f).map(item => [item.no, item.candidate_id]), [['1','one'],['2','two']]);
});

test('directions rewritten by somebody else are shown side by side, and both can be kept', async () => {
  const f = fixture([], ({latest}) => { latest.library.edit_notes = {one:'はじめの文'}; }); await tick();
  f.write('自分の文');
  f.latest.library.edit_notes.one = 'ほかの人の文'; f.latest.library.revision += 1;
  await f.elapse(0); await tick();
  assert.equal(f.latest.library.edit_notes.one, 'ほかの人の文');
  assert.match(f.element('unsaved-changes').innerHTML, /自分の文<\/b>自分の文.*いまの文<\/b>ほかの人の文/);
  await f.element('download').events.click({preventDefault() {}});
  assert.match(f.notices.at(-1)[0], /どちらを残すか選んでください/);
  f.element('unsaved-changes').events.click({target:f.choose('both', 'note')});
  await tick(); await tick();
  assert.equal(f.latest.library.edit_notes.one, 'ほかの人の文\n自分の文');
  assert.equal(f.element('unsaved-changes').hidden, true);
  assert.equal(f.storage.has('material.notes.v1.sample'), false);
});

test('my own directions saved without an answer are not treated as somebody else’s', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/edit-note', error:{}, message:'通信できませんでした', before:latest => { latest.library.edit_notes = {one:'矢印を赤く'}; latest.library.revision += 1; }});
  f.write('矢印を赤く'); await f.elapse(0);
  f.write('矢印を赤く、太く'); await f.elapse(0); await tick();
  assert.equal(f.latest.library.edit_notes.one, '矢印を赤く、太く');
  assert.equal(f.element('unsaved-changes').hidden !== false, true);
});

test('directions typed while the studio is away are saved on the next visit', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/edit-note', error:outage});
  f.write('左の男性を会社員に'); await f.elapse(0);
  assert.equal(f.leaves(), true);
  const next = reopen(f); await tick(); await tick(); await tick();
  assert.equal(next.latest.library.edit_notes.one, '左の男性を会社員に');
  assert.equal(next.storage.has('material.notes.v1.sample'), false);
});

test('a page left open does not put back old directions that nobody changed on it', async () => {
  const f = fixture([], ({latest}) => { latest.library.edit_notes = {one:'前の文'}; }); await tick();
  f.write('前の文と'); f.write('前の文');  // 打ってから元に戻した
  f.latest.library.edit_notes.one = '直した文'; f.latest.library.revision += 1;
  await f.element('refresh').events.click(); await tick();
  await f.elapse(0); await tick();
  assert.equal(f.sent('/edit-note').length, 0);
  assert.equal(f.latest.library.edit_notes.one, '直した文');
});

test('an instruction that was refused or left half-written is still there after reopening the page', async () => {
  const f = fixture(); await tick();
  await f.element('rows').events.click({target:f.element('1-generate')});
  f.element('instruction').value = '主役を大きく';
  f.element('variant-dialog').close(); f.element('variant-dialog').events.close();
  let next = reopen(f); await tick();
  await next.element('rows').events.click({target:next.element('1-generate')});
  assert.equal(next.element('instruction').value, '主役を大きく');
  await next.element('variant-form').events.submit({preventDefault() {}}); await tick();
  assert.equal(next.storage.has('material.drafts.v1.sample'), false);
  next.work[0].options.body.set('instruction', '主役を大きく');
  next.work[0].reject(Object.assign(new Error('スタジオを入れ替えています'), outage)); await tick(); await tick();
  next = reopen(next); await tick();
  await next.element('rows').events.click({target:next.element('1-generate')});
  assert.equal(next.element('instruction').value, '主役を大きく');
});

test('a run that stopped halfway points to its own restart instead of the batch', async () => {
  const f = fixture([], ({latest, element, storage}) => {
    Object.assign(latest, {status:'interrupted', resumable:true});
    latest.rows.push({no:4, chapter_index:1, sentence:'まだ絵が無い', display:'none', route:'skip'});
    element('batch-type').options = [{value:'diagram'}]; element('batch-type').value = '';
    storage.set('material.selection.v1.sample', JSON.stringify({filter:'empty', chapter:'', query:'', reviewStatus:'', no:'', offset:0, y:0}));
  });
  await tick(); await tick();
  assert.equal(f.element('batch-resume').hidden, false);
  assert.equal(f.element('batch-picking').hidden, true);
  assert.match(f.element('batch-state').textContent, /途中で止まっています.*残りの生成を再開/);
});

test('採用がまだの場面は、直した最新の案から開く。採用した場面は、採用した案から', async () => {
  const opened = async selections => {
    const f = fixture([], ({latest}) => {
      latest.library.candidates['1'].push({id:'other',label:'第2案'}, {id:'fixed',label:'手直し案',request_id:'r1',parent_id:'one'});
      latest.library.selections = selections; latest.library.table_start = 23;
    }); await tick();
    await f.element('rows').events.click({target:f.element('1-compare')});
    return [f.element('review-candidate-id').value, f.element('review-reference-id').value, f.element('review-location').textContent];
  };
  assert.deepEqual(await opened({}), ['fixed', 'one', '場面 001（表の番号 23） · 章 1']);
  assert.deepEqual((await opened({'1':'one'})).slice(0, 1), ['one']);
  const plain = fixture(); await tick();
  await plain.element('rows').events.click({target:plain.element('1-compare')});
  assert.deepEqual([plain.element('review-candidate-id').value, plain.element('review-location').textContent], ['one', '場面 001 · 章 1']);
});

test('描けなかった絵の案内は、採用がまだの場面に残っている間だけ出す', async () => {
  const lib = {'1':[{id:'one'}], '2':[{id:'two'}]};
  const at = async (selections, more = {}) => {
    const f = fixture([], ({latest, element}) => {
      element('undrawn').firstElementChild = element('undrawn-text');
      Object.assign(latest, {undrawn:3}, more); latest.library.candidates = more.candidates || lib; latest.library.selections = selections;
      latest.rows[1].variant_error = 'Request timed out.';
    }); await tick();
    return f.element('undrawn').hidden ? '' : f.element('undrawn-text').textContent;
  };
  assert.match(await at({}), /^未採用の 2 場面に、描けなかった絵があります。.*（この回の全部で 3 枚）。$/);  // 2は一部の案だけ、3は1枚も無い
  assert.match(await at({'1':'one', '2':'two'}), /^未採用の 1 場面に/);
  assert.equal(await at({'1':'one', '2':'two', '3':'three'}, {candidates:{...lib, '3':[{id:'three'}]}}), '');  // 手で足した絵を選び終えた
  assert.equal(await at({}, {undrawn:0}), '');
});

test('止まった回で全部を採用した時は、終わるのを待たせず、続きの作り方と書き出しを案内する', async () => {
  const said = async (status, chosen = {'1':'one', '2':'two'}) => {
    const f = fixture([], ({latest}) => {
      latest.status = status; latest.rows.pop(); latest.library.selections = chosen;
      if (!Object.keys(chosen).length) latest.rows.forEach(row => { row.display = 'none'; });  // 全部「素材なし」
    }); await tick();
    return f.element('next-action').textContent;
  };
  assert.match(await said('cancelled'), /途中で止まっています。.*残りの生成を再開.*書き出せます/);
  assert.match(await said('cancelled', {}), /途中で止まっています。.*残りの生成を再開」で作れます。$/);  // 採用が無ければ、書き出しを勧めない
  assert.match(await said('running'), /生成の完了までお待ちください/);
  assert.match(await said('completed'), /^選び終わりました/);
});

test('作っている間に開いた画面は、戻ってきた時に読み直す。終わった回では読み直さない', async () => {
  const f = fixture([], ({latest}) => { latest.status = 'running'; }); await tick();
  const reads = () => f.calls.filter(call => call.url.endsWith('/sync')).length, back = () => f.windowEvents.visibilitychange.forEach(handler => handler());
  assert.equal(reads(), 1);
  back(); await tick();
  assert.equal(reads(), 2);
  f.latest.status = 'completed'; back(); await tick();
  assert.equal(reads(), 3);
  assert.match(f.element('next-action').textContent, /あと 3 場面/);
  back(); await tick();
  assert.equal(reads(), 3);
});

test('戻ってきた時の読み直しでは、見ていた場面と位置が動かない。自分で読み込んだ時は動かさない', async () => {
  const f = fixture([], ({latest}) => { latest.status = 'running'; }); await tick();
  const moves = []; let top = -40;
  f.globals.window.scrollTo = to => moves.push(to.top);
  f.element('scene-1').getBoundingClientRect = () => ({top:-200, bottom:-100});
  f.element('scene-2').getBoundingClientRect = () => ({top, bottom:top + 100});
  Object.defineProperty(f.element('rows'), 'innerHTML', {get:() => '', set() { top = 260; }});  // 前の場面の絵が埋まって、下へずれた
  f.windowEvents.visibilitychange.forEach(handler => handler()); await tick();
  assert.deepEqual(moves, [300]);
  f.element('refresh').events.click(); await tick();
  assert.deepEqual(moves, [300]);
});

test('a batch that was stopped does not start again after a busy answer, and a restarted run pauses it', async () => {
  const prepare = ({latest, element, storage}) => {
    latest.rows = [1,2,3,4].map(no => ({no, chapter_index:1, sentence:'Scene ' + no, display:'none', route:'diagram'}));
    latest.library.candidates = {};
    element('batch-type').options = [{value:'diagram'}]; element('batch-type').value = '';
    storage.set('material.batch.v1.sample', JSON.stringify({queue:['1','2','3','4'],done:[],failed:[],type:''}));
  };
  const f = fixture([], prepare); await tick(); await tick();
  f.element('batch-continue').events.click(); await tick(); await tick();
  assert.equal(f.work.length, 2);
  f.element('batch-stop').events.click();
  f.work[0].reject(Object.assign(new Error('混み合っています'), {status:429})); await tick(); await tick();
  assert.equal(f.timers.some(timer => timer.fn && timer.ms === 60000), false);
  assert.equal(f.work.length, 2);
  const g = fixture([], prepare); await tick(); await tick();
  g.latest.status = 'running';
  g.element('batch-continue').events.click(); await tick(); await tick();
  assert.equal(g.work.length, 0);
  assert.match(g.element('batch-state').textContent, /最初の生成が動いているため、止めました.*残り 4場面/);
});

test('a batch never draws a scene that somebody else already made', async () => {
  const f = fixture([], ({latest, storage, element}) => {
    latest.rows = [1,2].map(no => ({no, chapter_index:1, sentence:'Scene ' + no, display:'none', route:'diagram'}));
    latest.library.candidates = {};
    element('batch-type').options = [{value:'diagram'}]; element('batch-type').value = '';
    storage.set('material.batch.v1.sample', JSON.stringify({queue:['1','2'],done:[],failed:[],type:''}));
  });
  await tick(); await tick();
  f.latest.library.candidates['1'] = [{id:'theirs',label:'ほかの人の絵'}]; f.latest.library.revision += 1;
  f.element('batch-continue').events.click(); await tick(); await tick();
  assert.deepEqual(f.work.map(item => item.options.body.get('no')), ['2']);
});

const notes = f => JSON.parse(f.storage.get('material.notes.v1.sample') || '[]');
const decide = (f, action, id, kind) => f.element('unsaved-changes').events.click({target:f.choose(action, kind, id)});

test('a change chosen again is saved after the ones pressed in between', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:outage});
  await adopt(f);
  f.latest.library.display['1'] = 'hold'; f.latest.library.selection_revision += 1; f.latest.library.revision += 1;  // ほかの人が先に変えた
  await f.elapse(10000);
  const [stuck] = kept(f);
  assert.ok(stuck.problem);
  f.failures.push({url:'/selection', error:outage});
  f.element('review-scene-none').events.click(); await tick();
  assert.deepEqual(kept(f).map(item => item.action), ['select', 'none']);
  decide(f, 'save', stuck.id); await tick(); await tick();
  assert.deepEqual(f.sent('/selection').map(body => body.action), ['select', 'none', 'none', 'select']);  // 1つ目と2つ目は、入れ替え中に断られた
  assert.deepEqual(kept(f), []);
  assert.equal(f.latest.library.selections['1'], 'one');  // 最後に選んだ方が残る
});

test('a memo for corrections is not lost when somebody else rewrote it while it was being typed', async () => {
  const f = fixture(); await tick();
  const flag = f.element('1-flag'), press = selector => selector === '.scene' ? f.element('scene-1') : selector === 'button[data-action]' ? flag : null;
  flag.dataset.action = 'flag'; flag.closest = press;
  f.element('rows').events.click({target:flag});
  f.element('flag-note').value = '矢印の向きが逆';
  f.latest.library.flags['1'] = '文字が切れている'; f.latest.library.selection_revision += 1; f.latest.library.revision += 1;
  await f.element('refresh').events.click(); await tick();  // 窓を開いている間に、画面が新しくなった
  f.element('flag-form').events.submit({preventDefault() {}}); await tick(); await tick();
  assert.equal(f.latest.library.flags['1'], '文字が切れている');
  assert.match(f.element('unsaved-changes').innerHTML, /自分のメモ<\/b>矢印の向きが逆.*いまのメモ<\/b>文字が切れている/);
  assert.equal(kept(f)[0].note, '矢印の向きが逆');
});

test('a later choice is not carried over the same choice made by somebody else', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/selection', error:outage});
  await adopt(f);
  f.element('review-scene-none').events.click(); await tick();
  f.latest.library.selections['1'] = 'one'; f.latest.library.display['1'] = 'image';  // ほかの人も、同じ候補を採用した
  f.latest.library.selection_revision += 1; f.latest.library.revision += 1;
  await f.elapse(10000); await tick();
  assert.equal(f.latest.library.selections['1'], 'one');
  assert.deepEqual(kept(f).map(item => [item.action, !!item.problem]), [['none', true]]);
  assert.match(f.notices.at(-1)[0], /拡大画面を閉じて、画面の下で/);  // 一覧は、開いている拡大画面の後ろにある
});

test('a choice is kept in the browser before it is sent, and is not sent twice when it did arrive', async () => {
  const f = fixture(); await tick();
  let seen = null;
  f.failures.push({url:'/selection', error:{}, message:'通信できませんでした', before:latest => {
    seen = kept(f); latest.library.selections['1'] = 'one'; latest.library.display['1'] = 'image'; latest.library.selection_revision += 1; latest.library.revision += 1;
  }});
  await adopt(f);
  assert.deepEqual(seen.map(item => [item.action, item.unsure]), [['select', true]]);
  const next = reopen(f); await tick(); await tick(); await tick();
  assert.equal(next.sent('/selection').length, 0);
  assert.deepEqual(kept(next), []);
});

test('directions that are already saved never hide what somebody else writes later', async () => {
  const f = fixture(); await tick();
  f.document.activeElement = {dataset:{noteFor:'one'}, closest:() => null};
  f.write('矢印を赤く'); await f.elapse(0); await tick();
  assert.equal(f.latest.library.edit_notes.one, '矢印を赤く');
  f.document.activeElement = null;  // 描き直しで欄が入れ替わり、離れた知らせが来ない
  f.latest.library.selections['1'] = 'one'; f.latest.library.edit_notes.one = '矢印は青で'; f.latest.library.revision += 1;
  await f.element('refresh').events.click(); await tick();
  assert.match(f.element('rows').innerHTML, />矢印は青で<\/textarea>/);
});

test('directions sent while leaving are shown for a decision instead of being put back silently', async () => {
  const f = fixture([], ({latest}) => { latest.library.edit_notes = {one:'前の文'}; }); await tick();
  f.write('前の文と追記');
  const sent = [];
  f.document.querySelector = () => ({content:'csrf'});
  f.globals.fetch = (url, options) => { sent.push(JSON.parse(options.body)); return Promise.resolve(); };
  f.windowEvents.pagehide.forEach(leave => leave());
  assert.deepEqual(sent.map(body => [body.note, body.before]), [['前の文と追記', '前の文']]);
  f.latest.library.edit_notes.one = '編集の人が直した文'; f.latest.library.revision += 1;  // 届いた後に、ほかの人が書き直した
  const next = reopen(f); await tick(); await tick(); await tick();
  assert.equal(next.sent('/edit-note').length, 0);
  assert.equal(next.latest.library.edit_notes.one, '編集の人が直した文');
  assert.match(next.element('unsaved-changes').innerHTML, /前に画面を離れる時に送った文です/);
  decide(next, 'theirs', 'one', 'note'); await tick();
  assert.deepEqual(notes(next), []);
});

test('coming back with the back button goes on saving', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/edit-note', error:outage});
  f.write('左の男性を会社員に'); await f.elapse(0);
  f.windowEvents.pageshow[0]({persisted:false}); await tick();
  assert.equal(f.sent('/edit-note').length, 1);
  f.windowEvents.pageshow[0]({persisted:true}); await tick(); await tick();
  assert.equal(f.latest.library.edit_notes.one, '左の男性を会社員に');
});

test('directions that the server keeps failing to save are handed to the person', async () => {
  const f = fixture(); await tick();
  f.failures.push({url:'/edit-note', error:{status:500}, times:4});
  f.write('空の色を朝に'); await f.elapse(0);
  for (let i = 0; i < 3; i += 1) await f.elapse(15000);
  await tick();
  assert.match(f.element('unsaved-changes').innerHTML, /サーバーでうまく保存できませんでした/);
  decide(f, 'mine', 'one', 'note'); await tick(); await tick();
  assert.equal(f.latest.library.edit_notes.one, '空の色を朝に');
  assert.equal(f.element('unsaved-changes').hidden, true);
});

test('the same directions in the list and in the enlarged view stay in step', async () => {
  const f = fixture(); await tick();
  const field = () => ({value:'', dataset:{noteFor:'one', no:'1', base:''}, classList:{contains:name => name === 'edit-note-input'}}), list = field(), large = field();
  const all = f.document.querySelectorAll;
  f.document.querySelectorAll = selector => selector === '.edit-note-input' ? [list, large] : all.call(f.document, selector);
  large.value = '背景を無地に';
  f.element('review-note-box').events.input({target:large, isComposing:false});
  assert.equal(list.value, '背景を無地に');
  await f.elapse(0); await tick();
  assert.deepEqual([list.dataset.base, large.dataset.base], ['背景を無地に', '背景を無地に']);  // 続けて書いた時は、いま保存した文からの直し
});
