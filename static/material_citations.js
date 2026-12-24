'use strict';
// 場面の出典を選んで、編集指示へ「出典：」「概要欄：」の2行で足す（2026-12-22 さゆみさんの依頼）。
(function (root) {
  const DESCRIPTION = /^概要欄[:：]\s*(.+)$/gm;
  const lines = source => '出典：' + source.caption + '\n概要欄：' + source.description;

  // 編集指示に書いてある概要欄の出典を、原稿の順に1つずつ並べる
  function descriptions(notes) {
    const found = [];
    for (const note of notes) for (const match of String(note || '').matchAll(DESCRIPTION)) {
      const text = match[1].trim();
      if (text && !found.includes(text)) found.push(text);
    }
    return found;
  }
  // 手で書いた「出典：財務省…」も、入力済みとして数える
  const written = note => /出典[:：]|概要欄[:：]/.test(note || '');

  function mount({base, rows, notes, flush, apply, recent}) {
    const $ = id => document.getElementById(id), esc = root.Studio.escape;
    const dialog = $('citation-dialog'), entry = $('citation-entry');
    if (!dialog || !entry) return null;
    let state = null, timer = 0, scene = null, picked = new Set(), bulk = null, saving = false, editing = '', failed = '';

    const url = path => base + '/citations' + (path || '');
    async function call(path, body) {
      state = await root.Studio.api(url(path), body === undefined ? {cache:'no-store'} : {method:'POST', body:JSON.stringify(body)});
      failed = '';
      watch();
      return state;
    }
    function watch() {
      clearTimeout(timer);
      if (state?.working) timer = setTimeout(() => call().catch(() => {}).finally(() => { draw(); watch(); }), 4000);
    }
    async function prepare() {
      try { await call('', {}); } catch (error) { failed = error.message; }
      draw();
    }
    async function start() {
      try {
        await call();
        // 開いたばかりの新しい案件は、押す前に準備しておく（PC の契約枠・画像代なし）
        if (state.status === 'none' && state.supported && recent) await prepare();
      } catch (error) { failed = error.message; }
      draw();
    }
    const sceneOf = no => rows().find(row => String(row.no) === String(no));
    const doneScene = no => notes(no).some(written);
    const status = () => failed || (state?.working ? '原稿スタジオの出典を読み込み、書誌情報をそろえています（1〜2分）。この画面のほかの作業は続けられます。' :
      state?.message || '');

    function drawEntry() {
      const groups = (state?.plan || []).filter(group => group.named), count = Object.keys(state?.sources || {}).length;
      const open = groups.filter(group => !group.nos.some(doneScene)).length;
      const copy = descriptions(rows().flatMap(row => notes(row.no)));
      // 出典を読み込めないチャンネルでは、写せる出典がある時だけ出す（押す所の無い欄が残っていた）
      entry.hidden = !failed && (!state || !state.supported && !state.working && !count && !copy.length);
      $('citation-summary').textContent = status() || (state?.status === 'none' ? '原稿スタジオの出典を読み込むと、場面ごとに選んで編集指示へ入れられます。' :
        '出典 ' + count + '件。出典が要りそうな所 ' + groups.length + 'か所のうち、未記入 ' + open + 'か所。');
      entry.dataset.open = open;
      $('citation-load').hidden = !state?.supported || state.working || state.status === 'ready';
      $('citation-bulk').hidden = !groups.length;
      $('citation-copy').hidden = !copy.length;
      $('citation-copy').textContent = '概要欄の出典をコピー（' + copy.length + '件）';
    }
    const filled = source => !!(source.caption && source.description);
    const labelOf = source => !filled(source) ? '<span class="citation-lines">' + esc(source.url) + '<br>資料の情報を読み取れませんでした。「書き方を直す」から書けます。</span>' : '<span class="citation-lines"><b>出典：</b>' + esc(source.caption) + '<br><b>概要欄：</b>' + esc(source.description) + '</span>';
    function sourceCard(id) {
      const source = state.sources[id], link = /^https?:\/\//.test(source.url) ? source.url : '';
      if (editing === id) return '<li class="citation-card editing"><label>動画内の表記<textarea data-edit-caption rows="2" maxlength="500">' + esc(source.caption) + '</textarea></label>' +
        '<label>概要欄<textarea data-edit-description rows="3" maxlength="500">' + esc(source.description) + '</textarea></label>' +
        '<p class="hint">直した内容は、この回のほかの場面で使う時にも反映されます（入力済みの編集指示は変わりません）。</p>' +
        '<div class="citation-tools"><button type="button" class="button compact dark" data-save-edit="' + esc(id) + '">この内容にする</button><button type="button" class="button compact" data-cancel-edit>やめる</button></div></li>';
      const already = scene && notes(scene.no).some(note => note.includes(lines(source)));
      return '<li class="citation-card"><label class="citation-pick"><input type="checkbox" data-pick="' + esc(id) + '"' + (picked.has(id) ? ' checked' : '') + (already || !filled(source) ? ' disabled' : '') + '>' + labelOf(source) + '</label>' +
        (already ? '<p class="citation-done">✓ この場面に入力済み</p>' : '') +
        (source.check?.length ? '<p class="citation-check">要確認：' + source.check.map(esc).join('／') + '</p>' : '') +
        '<div class="citation-tools">' + (link ? '<a href="' + esc(link) + '" target="_blank" rel="noopener noreferrer">資料を開く ↗</a>' : '') +
        '<button type="button" class="text-button" data-edit-source="' + esc(id) + '">書き方を直す</button></div></li>';
    }
    function section(title, ids, open = true) {
      if (!ids.length) return '';
      return '<details class="citation-group"' + (open ? ' open' : '') + '><summary>' + title + '（' + ids.length + '件）</summary><ul>' + ids.map(sourceCard).join('') + '</ul></details>';
    }
    // 同じ表記の資料（別の URL で入っている同じ物）は、1つだけ出す
    function distinct(ids, seen) {
      return ids.filter(id => {
        const source = state.sources[id], key = source && lines(source);
        if (!source || seen.has(key)) return false;
        seen.add(key); return true;
      });
    }
    function drawScene() {
      const no = String(scene.no), seen = new Set();
      const added = Object.keys(state?.sources || {}).filter(id => state.sources[id].added).reverse();
      const best = distinct([...(state?.suggested?.[no] || []), ...[...picked]], seen);
      const near = distinct(state?.related?.[no] || [], seen);
      const rest = distinct([...added, ...Object.keys(state?.sources || {})], seen);
      const opened = [...$('citation-list').querySelectorAll('details')].map(item => item.open);
      $('citation-title').textContent = '出典を入れる';
      $('citation-scene').textContent = '場面 ' + no + '　' + (sceneOf(no)?.sentence || '');
      $('citation-list').innerHTML = section('この文の出典', best) + section('同じ段落の出典', near, !best.length) + section('この回のほかの出典', rest, !best.length && !near.length);
      if (editing) $('citation-list').querySelectorAll('details').forEach((item, i) => { if (opened[i]) item.open = true; });
      const count = picked.size;
      $('citation-insert').textContent = count ? count + '件を編集指示に足す' : '出典を選んでください';
      $('citation-insert').disabled = saving || !count;
    }
    function drawBulk() {
      const chosen = bulk.filter(item => item.nos.size && item.ids.size);
      const scenes = chosen.reduce((sum, item) => sum + item.nos.size, 0);
      $('citation-title').textContent = '出典をまとめて入れる';
      $('citation-scene').textContent = '「〜によると」「〜の研究では」など、資料に触れる文を選んであります。同じ資料の話が続く所は1つの場面だけです。番号を押すと、入れる場面を変えられます。';
      const opened = !!$('citation-list').querySelector('details')?.open;
      const card = (item, index) => {
        const first = [...item.nos][0] || item.group.pick;
        return '<li data-bulk="' + index + '" class="' + (item.done ? 'is-done' : '') + '"><div class="citation-scenes">' +
          item.group.nos.map(no => '<button type="button" data-scene="' + esc(no) + '" aria-pressed="' + item.nos.has(no) + '" title="' + esc(sceneOf(no)?.sentence || '') + '">' + esc(no) + '</button>').join('') +
          (item.done ? '<span class="citation-done">✓ 出典の記入あり</span>' : '') + '</div><p class="citation-sentence">' + esc(sceneOf(first)?.sentence || '') + '</p>' +
          item.sources.map(id => { const source = state.sources[id];
            return '<label class="citation-pick"><input type="checkbox" data-bulk-pick="' + esc(id) + '"' + (item.ids.has(id) ? ' checked' : '') + '>' + labelOf(source) + '</label>' +
              (source.check?.length ? '<p class="citation-check">要確認：' + source.check.map(esc).join('／') + '</p>' : ''); }).join('') + '</li>';
      };
      const list = named => bulk.map((item, index) => item.group.named === named ? card(item, index) : '').join('');
      const rest = bulk.filter(item => !item.group.named).length;
      $('citation-list').innerHTML = '<ul class="citation-bulk">' + list(true) + '</ul>' + (rest ? '<details class="citation-group"' + (opened ? ' open' : '') +
        '><summary>資料の名前は出てこないが、資料にもとづく文（' + rest + 'か所・必要な時だけ選ぶ）</summary><ul class="citation-bulk">' + list(false) + '</ul></details>' : '');
      $('citation-insert').textContent = scenes ? scenes + '場面に足す' : '場面を選んでください';
      $('citation-insert').disabled = saving || !scenes;
    }
    function draw() {
      drawEntry();
      if (!dialog.open) return;
      const message = status() || (scene && state?.status === 'none' ? 'まだ原稿スタジオの出典を読み込んでいません。' : '');
      $('citation-status').hidden = !message;
      $('citation-status').textContent = message;
      $('citation-status').dataset.tone = failed ? 'attention' : 'neutral';
      $('citation-reload').hidden = !state?.supported || state.working || !!bulk;
      $('citation-reload').textContent = state?.status === 'ready' ? '原稿スタジオから読み込み直す' : '原稿スタジオの出典を読み込む';
      $('citation-add').hidden = !!bulk;
      if (bulk) drawBulk(); else if (scene) drawScene();
    }
    function openScene(no, candidate) {
      scene = {no:String(no), candidate:candidate || ''}; bulk = null; editing = '';
      const fresh = id => state.sources[id]?.ready && !notes(no).some(note => note.includes(lines(state.sources[id])));
      picked = new Set((state?.suggested?.[String(no)] || []).filter(fresh));
      $('citation-url').value = ''; $('citation-add-status').textContent = '';
      dialog.showModal(); draw();
      if (state?.status === 'none' && state.supported && !state.working) prepare().then(() => { /* 進み具合は draw が出す */ });
    }
    function openBulk() {
      scene = null; editing = '';
      bulk = (state?.plan || []).map(group => {
        const done = group.nos.some(doneScene), sources = distinct(group.ids, new Set()).filter(id => filled(state.sources[id]));
        // 年や発行元が分からない出典は、人が確かめるまで選んでおかない
        const ids = new Set(sources.filter(id => state.sources[id].ready));
        return {group, done, sources, ids, nos:new Set(done || !ids.size || !group.named ? [] : [group.pick])};
      });
      dialog.showModal(); draw();
      $('citation-list').scrollTop = 0;
    }
    async function insert() {
      const items = bulk ? bulk.filter(item => item.ids.size).flatMap(item => [...item.nos].map(no => ({no, ids:[...item.ids]}))) :
        [{no:scene.no, ids:[...picked], candidate_id:scene.candidate}];
      if (saving || !items.length) return;
      saving = true; draw();
      try {
        await flush();
        const result = await root.Studio.api(url('/insert'), {method:'POST', body:JSON.stringify({items})});
        dialog.close();
        apply(result);
        root.Studio.notice(result.full.length ? '場面 ' + result.full.join('・') + ' は、編集指示の字数の上限（2,000字）を超えるため入れていません。ほかの ' + result.inserted + '場面には足しました。' :
          result.inserted ? (result.inserted > 1 ? result.inserted + '場面の' : '') + '編集指示に出典を足しました。' : '選んだ出典は、すでに入っています。', !!result.full.length);
      } catch (error) { root.Studio.notice(error.message, true); }
      finally { saving = false; draw(); }
    }
    async function add() {
      const value = $('citation-url').value.trim();
      if (!value || saving) return;
      saving = true; $('citation-add-status').textContent = '資料を読んでいます（10〜30秒）…'; $('citation-add-submit').disabled = true;
      try {
        const next = await call('/add', {url:value, no:scene.no});
        const made = next.sources[next.added];
        if (made.ready) picked.add(next.added);
        else if (!filled(made)) editing = next.added;
        $('citation-url').value = ''; $('citation-add-status').textContent = made.ready ? '出典を作りました。内容を確かめてから足してください。' : '分からない項目があります。「書き方を直す」で足してから入れてください。';
      } catch (error) { $('citation-add-status').textContent = error.message; }
      finally { saving = false; $('citation-add-submit').disabled = false; draw(); }
    }
    dialog.addEventListener('change', event => {
      const pick = event.target.dataset.pick, mass = event.target.dataset.bulkPick;
      if (pick) { event.target.checked ? picked.add(pick) : picked.delete(pick); }
      else if (mass) { const item = bulk[event.target.closest('[data-bulk]').dataset.bulk]; event.target.checked ? item.ids.add(mass) : item.ids.delete(mass);
        if (event.target.checked && !item.nos.size) item.nos.add(item.group.pick); }
      else return;
      const top = $('citation-list').scrollTop; draw(); $('citation-list').scrollTop = top;
      $('citation-list').querySelector(pick ? '[data-pick="' + pick + '"]' : 'x')?.focus({preventScroll:true});
    });
    dialog.addEventListener('click', async event => {
      const button = event.target.closest('button'); if (!button) return;
      const top = $('citation-list').scrollTop;
      if (button.dataset.scene) {
        const item = bulk[button.closest('[data-bulk]').dataset.bulk], no = button.dataset.scene;
        item.nos.has(no) ? item.nos.delete(no) : item.nos.add(no);
        if (item.nos.size && !item.ids.size) item.ids = new Set(item.sources);
        draw();
      } else if (button.dataset.editSource) { editing = button.dataset.editSource; draw(); $('citation-list').querySelector('[data-edit-caption]')?.focus({preventScroll:true}); }
      else if ('cancelEdit' in button.dataset) { editing = ''; draw(); }
      else if (button.dataset.saveEdit) {
        const card = button.closest('li'), id = button.dataset.saveEdit; button.disabled = true;
        try {
          await call('/edit', {id, caption:card.querySelector('[data-edit-caption]').value, description:card.querySelector('[data-edit-description]').value});
          editing = ''; picked.add(id); draw();
        } catch (error) { button.disabled = false; root.Studio.notice(error.message, true); }
      } else return;
      $('citation-list').scrollTop = top;
    });
    $('citation-insert').addEventListener('click', insert);
    $('citation-add').addEventListener('submit', event => { event.preventDefault(); add(); });
    $('citation-close').addEventListener('click', () => dialog.close());
    $('citation-reload').addEventListener('click', prepare);
    $('citation-load').addEventListener('click', prepare);
    $('citation-bulk').addEventListener('click', openBulk);
    $('citation-copy').addEventListener('click', async () => {
      const text = descriptions(rows().flatMap(row => notes(row.no))).join('\n');
      try { await navigator.clipboard.writeText(text); root.Studio.notice('概要欄の出典をコピーしました。動画の概要欄に貼り付けられます。'); }
      catch (_) { root.Studio.notice('コピーできませんでした。ブラウザのクリップボードの許可を確認してください。', true); }
    });
    return {start, open:openScene, redraw:drawEntry};
  }
  root.MaterialCitations = {mount, descriptions, written, lines};
})(typeof window === 'undefined' ? globalThis : window);
