'use strict';
(() => {
  const $ = id => document.getElementById(id), esc = Studio.escape;
  const poseNames = {pointing:'指差し', thinking:'考える', surprised:'驚く', explaining:'両手で説明', good:'グッド'};
  const base = '/api/material-jobs/' + encodeURIComponent(window.materialJobId);
  let data = null, filter = 'all', busy = false, operation = null, flagNo = '', flagBefore = '', initialView = true, canSavePosition = false;
  // 一覧で採用・順番を変えた候補。描き直した後も帯の中に見えるようにする（採用中は左へ移るため）。
  let revealCandidate = null;
  // 一覧の見せ方（2026-12-09 三者MTG）：センテンスごと（候補を横に並べる）／グリッド（大きな絵と原稿を並べ、
  // 押すと「大きく比較・採用」を開く＝図解スタジオの選び方）。このブラウザに覚える。
  const layoutKey = 'material.layout.v1';
  let layout = 'list';
  try { if (localStorage.getItem(layoutKey) === 'grid') layout = 'grid'; } catch (_) { /* Optional preference. */ }
  const regionEditor = window.MaterialRegions?.(valid => { $('variant-submit').disabled = busy || !valid; });
  const imageActions = $('review-image-actions');  // 2026-12-09 から全チャンネル（それまではロシアだけ）
  const sceneTools = $('review-scene-tools');
  const sequenceTools = $('review-sequence');
  const storageKey = 'material.selection.v1.' + window.materialJobId;
  const pendingKey = 'material.pending.v1.' + window.materialJobId;
  // まだ保存できていない採用・編集への指示・書きかけの指示は、この端末にも残す。閉じても、開き直せば続きから（2026-12-23）
  const browserStorage = (() => { try { return localStorage; } catch (_) { return null; } })();
  const keep = (name, limits) => MaterialWaiting.list('material.' + name + '.v1.' + window.materialJobId, browserStorage, limits);
  const keptChanges = keep('waiting', {valid:change => change.no && change.action && Array.isArray(JSON.parse(change.before))});
  const keptNotes = keep('notes', {days:14, valid:kept => kept.no && typeof kept.note === 'string'}), drafts = keep('drafts', {max:30, days:14});
  let heldScenes = new Map();  // 場面の番号 → 'waiting'（保存待ち）か 'stuck'（保存できず、本人が選ぶのを待っている）
  // Image and scene drafts use distinct keys, including while a save is in flight.
  const noteDrafts = new Map(), noteTimers = new Map(), noteScenes = new Map(), noteWrites = new Map();
  // 書き始めた時に保存されていた文／送ったが返事を受け取っていない文／消えずに出しておく状態／サーバーの失敗が続いた回数
  const noteBase = new Map(), noteSent = new Map(), noteTrouble = new Map(), noteTries = new Map();
  // 本人にどちらを残すか選んでもらっている欄：いま保存されている文／選んでもらう理由
  const noteConflicts = new Map(), noteReasons = new Map();
  const REWRITTEN = '書いている間に、ほかの人が同じ欄を書き換えました。';
  const noteStates = {saving:'保存中…', saved:'✓ 保存', waiting:'保存待ち（自動で送り直します）', error:'保存できません',
    conflict:'保存できていません。画面の下の「保存できなかった変更」で選んでください'};
  const noteDelay = 2500;
  let composingNote = null, redrawAfterComposition = false;
  const sceneNoteKey = no => 'scene:' + no;
  function storedNote(no, id) {
    return (id === sceneNoteKey(no) ? data.library.scene_edit_notes?.[no] : data.library.edit_notes?.[id]) || '';
  }
  function setStoredNote(no, id, text) {
    if (id === sceneNoteKey(no)) (data.library.scene_edit_notes ||= {})[no] = text; else (data.library.edit_notes ||= {})[id] = text;
  }
  const noteValue = (no, id) => noteDrafts.has(id) ? noteDrafts.get(id) : storedNote(no, id);
  const notePlaceholder = index => index > 0 ? '任意：例「〇〇」からこの画像' : '✎ 編集への指示・出典URL';
  const sceneNoteExample = '例：FLOWで作成した「店頭.mp4」を使用。共有URLもここに記入できます。';
  function noteField(no, id, index) {
    const scene = id === sceneNoteKey(no);
    const label = scene ? '採用画像なしの編集指示' : '編集への指示・出典URL';
    const fieldId = 'scene-note-' + esc(no);
    const input = '<textarea' + (scene ? ' id="' + fieldId + '"' : '') + ' class="edit-note-input" rows="1" maxlength="2000" data-no="' + esc(no) +
      '" data-note-for="' + esc(id) + '" data-base="' + esc(storedNote(no, id)) + '" placeholder="' + (scene ? sceneNoteExample : notePlaceholder(index)) +
      '" aria-label="' + label + '">' + esc(noteValue(no, id)) + '</textarea>';
    const trouble = noteTrouble.get(id) || '';
    return '<div class="note-field" data-state="' + trouble + '">' + (scene ? '<label for="' + fieldId + '">' + label + '</label>' : '') + input +
      '<span class="note-state" aria-live="polite">' + (noteStates[trouble] || '') + '</span></div>' +
      // 書き出しに使う編集指示の下にだけ出す（未採用の候補に書いても、書き出しには入らないため）
      (citations && (scene || MaterialView.selectedIds(data.library, no).includes(id)) ? citeButton : '');
  }
  const citeButton = '<button type="button" class="cite-button" data-action="cite">出典を入れる</button>';
  // 同じ指示の欄（一覧と拡大画面の両方に出る）。data-base は、欄に出した時に保存されていた文
  const noteFields = id => [...document.querySelectorAll('.edit-note-input')].filter(field => field.dataset.noteFor === id);
  function sequenceButtons(ids, id, allowClear = false) {
    if (!sequenceTools || !id || !ids.length) return '';
    const position = ids.indexOf(id);
    const button = (action, label) => '<button type="button" class="button compact" data-action="' + action + '">' + label + '</button>';
    if (position < 0) return button('append', (ids.length + 1) + '枚目として追加');
    return (position > 0 ? button('earlier', '順番を前へ') : '') +
      (position < ids.length - 1 ? button('later', '順番を後ろへ') : '') +
      (allowClear ? button('clear', 'この画像の採用を解除') : '');
  }
  const pending = new Map(), watching = new Set();
  // 失敗した候補づくりの知らせのうち、閉じたもの
  const failureKey = 'material.failures.hidden.v1.' + window.materialJobId;
  let hiddenFailures = new Set();
  try { hiddenFailures = new Set(JSON.parse(localStorage.getItem(failureKey) || '[]')); } catch (_) { /* Optional preference. */ }
  // 途中まで書いて閉じた指示と、受け付けられなかった指示。同じ場面の同じ操作を開いた時に戻す
  const draftKey = (no, kind, id) => [no, kind, kind === 'edit' ? id || '' : ''].join('|');
  function keepDraft(key, text) { if (text.trim()) drafts.put({id:key, text}); else drafts.drop(key); }
  try {
    const saved = JSON.parse(localStorage.getItem(pendingKey) || '[]');
    for (const op of saved) {
      if (/^[a-zA-Z0-9_-]{16,64}$/.test(op.request_id) && /^\d+$/.test(String(op.no))) {
        pending.set(op.request_id, {...op, state:'checking'});
      }
    }
  } catch (_) { /* Progress also lives on the server. */ }
  function savePending() {
    try { localStorage.setItem(pendingKey, JSON.stringify([...pending.values()].filter(op => op.state !== 'failed'))); }
    catch (_) { /* Optional storage; generation continues on the server. */ }
  }
  function sceneOperation(no) {
    const local = [...pending.values()].filter(op => String(op.no) === String(no));
    return local.find(op => op.state !== 'failed') ||
      Object.entries(data?.library.requests || {}).map(([request_id, op]) => ({...op, request_id, state:'running'}))
        .find(op => String(op.no) === String(no) && op.status === 'running') || local[local.length - 1];
  }
  // 失敗したままの候補づくり。理由と打った指示はサーバーにも残るので、開き直した後もここから頼み直せる（2026-12-23）
  function sceneFailure(no) {
    const op = sceneOperation(no);
    if (op && op.state !== 'failed') return null;
    const saved = data?.failures?.[String(no)];
    const same = op && saved?.request_id === op.request_id;
    const found = op ? {...(same ? saved : {}), ...op, candidate_id:op.candidate_id || (same ? saved.candidate_id : '')} : saved;
    return found && !hiddenFailures.has(found.request_id) ? found : null;
  }
  const canRetry = failure => !!failure && ['generate','edit','photo_edit','flip'].includes(failure.kind);
  function closeFailure(no) {
    const failure = sceneFailure(no);
    if (!failure) return;
    hiddenFailures.add(failure.request_id); pending.delete(failure.request_id);
    drafts.drop(draftKey(no, failure.kind, failure.candidate_id));
    try { localStorage.setItem(failureKey, JSON.stringify([...hiddenFailures].slice(-100))); } catch (_) { /* Optional preference. */ }
    updateOperations();
  }
  // 同じ内容でもう一度。文章の指示は、直してから送れるように入れた状態で開く
  function retryScene(no) {
    const failure = sceneFailure(no);
    if (!canRetry(failure) || busy) return;
    const candidate = MaterialView.candidates(data.library, no).find(c => c.id === failure.candidate_id);
    const needsSource = failure.kind === 'flip' || failure.kind === 'edit' || failure.target_type && !!failure.candidate_id;
    if (needsSource && !candidate) { Studio.notice('元の候補が非表示になっています。候補に戻してからお試しください。', true); return; }
    if (failure.preset || failure.target_type || failure.kind === 'flip') { quick(no, failure.kind, candidate, failure); return; }
    // 写真の加工で、元の写真だけ取り込めている時は、その写真から続ける
    const kind = failure.kind === 'photo_edit' && candidate ? 'edit' : failure.kind;
    variant(no, kind, candidate, false, failure);
  }
  function showOperation(status, again, no) {
    const op = sceneOperation(no), working = !!op && op.state !== 'failed', failure = working ? null : sceneFailure(no);
    const held = heldScenes.get(String(no));
    const labels = {submitting:'候補の作成を受け付けています…', waiting:'候補の作成は順番待ちです', running:'候補を作成中です',
      checking:'候補の処理結果を確認しています…', uncertain:'通信を確認してください。処理結果は「素材を読み込む」で確認できます'};
    const text = [held === 'waiting' ? '保存待ちです。つながりしだい自動で保存します。' : held ? '保存できなかった変更があります。画面の下で選んでください。' : '', working ? labels[op.state] || labels.running : failure?.error || ''].filter(Boolean).join(' ');
    status.hidden = !text;
    status.dataset.tone = held || failure || op?.state === 'uncertain' ? 'attention' : 'working';
    status.textContent = text;
    if (!again) return;
    again.hidden = !failure;
    const retry = again.querySelector('[data-action="retry"]');
    if (retry) retry.hidden = !canRetry(failure);
  }
  const againButtons = '<span class="scene-again" hidden><button type="button" data-action="retry">同じ内容でもう一度</button>' +
    '<button type="button" data-action="dismiss" aria-label="この知らせを閉じる">閉じる</button></span>';
  function updateOperations() {
    const active = new Set();
    for (const op of Object.values(data?.library.requests || {})) if (op.status === 'running') active.add(String(op.no));
    for (const op of pending.values()) if (op.state !== 'failed') active.add(String(op.no));
    document.querySelectorAll('.scene').forEach(scene => {
      const op = sceneOperation(scene.dataset.no), working = !!op && op.state !== 'failed';
      const status = scene.querySelector('.scene-operation');
      if (status) showOperation(status, scene.querySelector('.scene-again'), scene.dataset.no);
      scene.querySelectorAll('[data-action="generate"], [data-action="edit"], [data-action="flip"], [data-action="upload"], [data-action="photo_edit"]').forEach(button => {
        button.disabled = busy || working;
        if (button.dataset.action === 'generate') button.textContent = working ? (op.state === 'waiting' ? '順番待ち…' : '候補を作成中…') : '候補を生成';
      });
    });
    $('operation-state').hidden = !active.size;
    if (reviewNo) {
      // 拡大画面を閉じている間も合わせておく。閉じたまま作り終わると、開き直した時にボタンが押せないままだった（2026-12-23）
      const locked = busy || active.has(reviewNo);
      if (regionEditor) $('review-mark').disabled = locked;
      sceneTools.querySelectorAll('button').forEach(button => { button.disabled = locked; });
      imageActions.querySelectorAll('button').forEach(button => { button.disabled = locked; });
      showOperation($('review-operation'), reviewAgain, reviewNo);
    }
    drawBatch();
    // 描けなかった絵の案内は、未採用の場面に残っている間だけ出す（選び終えた人に、要らない絵を描かせない）
    const lacking = data?.undrawn ? data.rows.filter(row => MaterialView.matches(row, data.library, {filter:'pending'}) &&
      (row.variant_error || !data.library.candidates[String(row.no)]?.length)).length : 0;
    $('undrawn').hidden = !lacking;
    if (lacking) $('undrawn').firstElementChild.textContent = '未採用の ' + lacking + ' 場面に、描けなかった絵があります。できた絵と採用はそのままで、同じ設計のまま描けます（この回の全部で ' + data.undrawn + ' 枚）。';
    $('operation-state').dataset.tone = 'working';
    $('operation-state').textContent = active.size + ' 場面の候補を作成・確認中です。ほかの場面の確認・採用・候補追加を続けられます。';
  }
  function applyPayload(next, background = false) {
    if (data && next.library.revision < data.library.revision) return;
    Studio.showStorage(next.storage);
    const resetView = updateOptions(next.view_options);
    if (background && data && next.library.revision === data.library.revision && !resetView) {
      // Failure to persist a final status can leave the revision unchanged.
      data.library.requests = next.library.requests;
      data.failures = next.failures; data.status = next.status; data.resumable = next.resumable; data.undrawn = next.undrawn;
      data.export = next.export;
      updateEditLink(); updateOperations(); return;
    }
    const anchor = background && [...document.querySelectorAll('.scene')].find(el => el.getBoundingClientRect().bottom > 0);
    const position = anchor ? {no:anchor.dataset.no, offset:anchor.getBoundingClientRect().top, y:window.scrollY} : null;
    const focused = background && document.activeElement;
    const focusScene = focused?.closest?.('.scene')?.dataset.no;
    const focusCandidate = focused?.closest?.('.candidate')?.dataset.candidate;
    const focusAction = focused?.dataset?.action;
    const active = document.activeElement;
    const noteFocus = active?.classList?.contains('edit-note-input') && active.closest('#rows')
      ? {id:active.dataset.noteFor, start:active.selectionStart, end:active.selectionEnd} : null;
    data = next; tidyNotes();
    if (!draw()) return;
    if (noteFocus) {
      // 描き直しても、書いている欄と入力位置はそのまま。
      const field = [...document.querySelectorAll('#rows .edit-note-input')].find(el => el.dataset.noteFor === noteFocus.id);
      if (field) { field.focus({preventScroll:true}); field.setSelectionRange(noteFocus.start, noteFocus.end); }
    }
    if (focusScene && focusAction) {
      const scene = [...document.querySelectorAll('.scene')].find(el => el.dataset.no === focusScene);
      const scope = focusCandidate ? [...(scene?.querySelectorAll('.candidate') || [])].find(el => el.dataset.candidate === focusCandidate) : scene;
      scope?.querySelector('[data-action="' + focusAction + '"]')?.focus({preventScroll:true});
    }
    if (position) restorePosition(position);
  }
  async function runPending(op, body) {
    if (watching.has(op.request_id)) return;
    watching.add(op.request_id);
    let finishedError = null;
    const onWait = state => {
      op.state = state.failures ? 'checking' : state.waiting ? 'waiting' : 'running';
      updateOperations();
    };
    try {
      if (body) {
        await Studio.api(base + '/variant', {method:'POST', body, poll:true, operationId:op.request_id, onWait});
      } else {
        const response = await StudioOperation.resume(op.operation_id || op.request_id, {onWait});
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
          const error = new Error(result.error || '処理結果を確認できませんでした。素材を読み込んで確認してください');
          error.status = response.status;
          error.operationFinished = response.operationFinished === true;
          throw error;
        }
      }
      pending.delete(op.request_id);
      if (!op.batch) Studio.notice('場面 ' + op.no + ' に候補を追加しました。比べてから採用できます。');
    } catch (error) {
      if (error.operationFinished && error.status >= 500) finishedError = error;
      const refused = error.code === 'deployment_pending';  // 入れ替えの直前。受け付けていないので、二重に作られる心配は無い
      op.state = !refused && (!error.status || error.status >= 500 || error.status === 401) ? 'uncertain' : 'failed';
      op.http = refused ? 503 : error.status;
      op.error = error.message;
      if (!op.batch) Studio.notice('場面 ' + op.no + '：' + error.message, true);
    } finally {
      watching.delete(op.request_id); savePending(); updateOperations();
      // The stored operation response may predate a later adoption. Read the
      // current library and never replace newer UI state with an older revision.
      try {
        const latest = await Studio.api(base, {cache:'no-store'});
        const saved = latest.library.requests[op.request_id];
        if (saved?.status === 'completed') {
          pending.delete(op.request_id);
          op.state = 'done';
          if (saved.shortfall && !op.batch) Studio.notice('場面 ' + op.no + '：' + saved.shortfall, true);
          const added = latest.library.candidates[String(op.no)]?.find(c => c.request_id === op.request_id);
          const imported = op.kind === 'photo_edit';
          if (added && (op.source_id || imported) && $('preview-dialog').open && $('preview-dialog').dataset.mode === 'compare' &&
              reviewNo === String(op.no) && (reviewCandidate === op.source_id || imported && reviewCandidate === added.parent_id) &&
              !document.activeElement?.matches('textarea, input')) {
            reviewReference = imported ? added.parent_id : op.source_id; reviewCandidate = added.id;
          }
        }
        else if (saved?.status === 'failed' && pending.has(op.request_id)) {
          op.state = 'failed'; op.error ||= '候補を作成できませんでした。元画像と採用状態は保持しています。';
        } else if (!saved && finishedError) {
          // The worker finished before it could register this request. A failed poll alone cannot establish that.
          op.state = 'failed';
          op.error = finishedError.status === 507 ? finishedError.message : '候補を保存できませんでした。この場面でもう一度操作できます。';
        }
        if (!saved) keepRefused(op);
        savePending(); applyPayload(latest, true);
        if (op.source_id && $('preview-dialog').open) renderReview();
        loadReviews();
      }
      catch (_) { keepRefused(op); Studio.notice('候補の表示を更新できませんでした。「素材を読み込む」で確認してください。', true); }
    }
  }
  // 受け付けられなかった依頼の文は、サーバーに残らない。打ち直さずに済むよう、書きかけとして覚えておく
  function keepRefused(op) {
    if (op.state === 'failed' && op.instruction) keepDraft(draftKey(op.no, op.kind, op.candidate_id), op.instruction);
  }
  function queueCandidate(submitted, body, sourceId = '', inBatch = false) {
    for (const [id, op] of pending) if (String(op.no) === String(submitted.no) && op.state === 'failed') pending.delete(id);
    const op = {request_id:submitted.request_id, no:submitted.no, kind:submitted.kind, source_id:sourceId, state:'submitting',
      // 失敗した時に「同じ内容でもう一度」を出せるように、頼んだ内容も持っておく
      candidate_id:submitted.candidate_id || '', instruction:body.get('instruction') || '', preset:body.get('preset') || '',
      target_type:body.get('target_type') || '', edit_base:body.get('edit_base') || '', regions:JSON.parse(body.get('regions') || '[]'),
      ...(inBatch ? {batch:true} : {})};
    pending.set(op.request_id, op); savePending(); updateOperations();
    return runPending(op, body).then(() => op);
  }
  function resumePending() {
    loadReviews();
    for (const [request_id, op] of Object.entries(data?.library.requests || {})) {
      if (op.status === 'running' && op.operation_id && !pending.has(request_id)) pending.set(request_id, {...op, request_id, state:'checking'});
    }
    for (const op of pending.values()) if (op.state !== 'failed') runPending(op);
    updateOperations();
  }
  let lastVisit = null, reviewNo = '', reviewCandidate = '', reviewReference = '', reviewTrigger = null, firstCommentRow = null;
  let dialogScenes = null, reviewTarget = null;
  let afterReview = null, advancing = false;
  try { lastVisit = MaterialView.saved(JSON.parse(localStorage.getItem(storageKey))); } catch (_) { /* Storage is optional. */ }
  let reviewStatus = lastVisit?.reviewStatus || '';
  if (lastVisit) { filter = lastVisit.filter; $('search').value = lastVisit.query; $('restore-view').hidden = false; }
  // 「まとめて作る」でできた候補を順に見ている間だけ true。「採用して次へ」が、その中の未採用へ進む
  let batchReview = false;
  function nextReview() {
    const open = row => heldScenes.get(String(row.no)) !== 'waiting';  // 採用が保存待ちの場面は、もう選び終えている
    if (!batchReview) {
      const view = currentView();
      const matches = row => open(row) && MaterialView.matches(row, data.library, view);
      // 採用済み等を順に確認中は、先頭に戻って同じものを再表示しない。
      if (dialogScenes && ['flagged','selected','comments'].includes(view.filter)) {
        const index = dialogScenes.findIndex(row => String(row.no) === reviewNo);
        const rest = new Set(dialogScenes.slice(index + 1).map(row => String(row.no)));
        return data.rows.find(row => rest.has(String(row.no)) && matches(row)) || null;
      }
      return MaterialView.nextPending(data.rows.filter(row => String(row.no) === reviewNo || matches(row)), data.library, reviewNo, view);
    }
    const at = dialogScenes.findIndex(row => String(row.no) === reviewNo);
    return [...dialogScenes.slice(at + 1), ...dialogScenes.slice(0, Math.max(0, at))].find(row => !data.library.selections[String(row.no)] && open(row)) || null;
  }
  // Extra filters are optional, local to this tab and never restored from saved settings.
  let options = new Map(), optionTimer, optionVersion = 0;
  function updateOptions(packet) {
    if (packet?.issued && packet.issued < optionVersion) return false;
    const now = Date.now(), select = $('view-option');
    const selected = select.value;
    const live = packet?.until * 1000 > now && Array.isArray(packet?.choices) && packet.choices.length;
    clearTimeout(optionTimer);
    if (!live && !options.size) return false;
    optionVersion = Math.max(optionVersion, packet?.issued || 0);
    options = new Map((live ? packet.choices : []).map(item => [item.id, item]));
    select.replaceChildren(new Option('指定なし',''), ...Array.from(options.values(), item => new Option(item.label,item.id)));
    $('view-option-label').hidden = !options.size;
    if (live) optionTimer = setTimeout(() => {
      if (updateOptions(null) && data) draw();
    }, packet.until * 1000 - now + 50);
    if (selected && !options.has(selected)) {
      Studio.notice('追加の絞り込みを終了しました。他の検索条件はそのままです。');
      return true;
    }
    select.value = selected;
    return false;
  }
  const currentView = () => ({filter, reviewStatus, chapter:$('chapter-filter').value, query:$('search').value.trim(),
    openScenes:comments.openScenes, extra:options.get($('view-option').value)});
  function drawReviewFilter(rows) {
    // Count scenes across the whole job, even when a chapter or text search hides some of them.
    const target = MaterialView.noneWithCandidates;
    const counts = new Map([[target, 0]]);
    for (const {review_status:status} of rows) {
      if (status) counts.set(status, (counts.get(status) || 0) + 1);
    }
    // Keep an empty result after the last correction instead of jumping back to all scenes.
    if (reviewStatus && !counts.has(reviewStatus)) counts.set(reviewStatus, 0);
    const select = $('review-status-filter');
    select.innerHTML = '<option value="">すべて</option>' + [...counts].map(([status, count]) =>
      '<option value="' + esc(status) + '">' + esc(status) + '（' + count + '）</option>').join('');
    select.value = reviewStatus;
    const shortcut = $('check-none-candidates');
    shortcut.hidden = !counts.get(target);
    shortcut.textContent = target + ' ' + counts.get(target) + '場面を全章から確認 →';
  }
  function viewPosition() {
    const scene = [...document.querySelectorAll('.scene')].find(el => el.getBoundingClientRect().bottom > 0);
    return {...currentView(), no:scene?.dataset.no || '', offset:scene?.getBoundingClientRect().top || 0, y:window.scrollY};
  }
  function persistView(view) {
    try { localStorage.setItem(storageKey, JSON.stringify(MaterialView.saved(view))); } catch (_) { /* Selection remains usable. */ }
  }
  function savePosition() {
    if (canSavePosition && data) persistView(viewPosition());
  }
  function restorePosition(view) {
    if (!view) { canSavePosition = true; return; }
    canSavePosition = false;
    requestAnimationFrame(() => {
      const scenes = [...document.querySelectorAll('.scene')];
      const scene = scenes.find(el => el.dataset.no === view.no) || scenes.find(el => Number(el.dataset.no) >= Number(view.no));
      window.scrollTo({top:scene ? window.scrollY + scene.getBoundingClientRect().top - view.offset : view.y, behavior:'instant'});
      requestAnimationFrame(() => { canSavePosition = true; });
    });
  }
  const src = candidate => '/materials/asset/' + encodeURIComponent(window.materialJobId) + '/' + encodeURIComponent(candidate.id);
  const cardSrc = candidate => src(candidate) + '?view=card';
  const loadCards = MaterialView.previewLoader();
  // その絵に付いた断り書き（位置を確かめられず載せなかった地名など）
  // 図解スタジオと同じ作り方の回の地図は、国境のデータから描く。画像代がかからず、いつも1枚
  const drawnFromData = row => !!window.materialByZukai && row.route === 'map';
  const candidateNotes = candidate => [].concat(candidate?.notes || candidate?.map_notes || []).filter(Boolean).join('　');
  // 候補の自動の見直し（2026-12-22）。結果は後から届くので、確認中の間だけ数秒ごとに読み、札の中だけを書き換える。
  let reviews = {}, reviewsTimer = 0, reviewsLoading = false, reviewsAgain = false;
  const announced = new Set();
  const reviewRow = no => data.rows.find(row => String(row.no) === String(no));
  function fillReview(box, candidate, no) {
    const found = candidate && MaterialView.reviewOf(candidate, reviewRow(no), reviews);
    box.hidden = !found;
    if (!found) return;
    const content = '<b>' + esc(found.text) + '</b>' + (found.problems.length ? '<ul>' +
      found.problems.map(problem => '<li>' + esc(problem) + '</li>').join('') + '</ul>' : '');
    if (box.innerHTML !== content) box.innerHTML = content;
    box.dataset.tone = found.tone;
  }
  function updateReviews() {
    if (!data) return;
    document.querySelectorAll('#rows .candidate').forEach(card => {
      const no = card.closest('.scene').dataset.no;
      fillReview(card.querySelector('.candidate-review'), MaterialView.candidates(data.library, no, true).find(c => c.id === card.dataset.candidate), no);
    });
    document.querySelectorAll('#rows .grid-scene').forEach(card => {
      const shown = MaterialView.candidates(data.library, card.dataset.no, true).find(c => c.id === card.querySelector('.grid-image').dataset.candidate);
      const found = shown && MaterialView.reviewOf(shown, reviewRow(card.dataset.no), reviews);
      card.querySelector('.grid-review').hidden = found?.tone !== 'attention';
      card.querySelector('.grid-review').title = found?.problems.join(' / ') || '';
    });
    if ($('preview-dialog').open) fillReview($('review-check'), MaterialView.candidates(data.library, reviewNo, true).find(c => c.id === reviewCandidate), reviewNo);
  }
  async function loadReviews() {
    if (reviewsLoading) { reviewsAgain = true; return; }
    reviewsLoading = true;
    clearTimeout(reviewsTimer);
    let wait = 0;
    try {
      const next = await Studio.api(base + '/reviews', {cache:'no-store'});
      reviews = next.reviews || {};
      if (next.active) wait = 4000;
      const added = Object.entries(reviews).filter(([id, review]) => review.redraw_of && !announced.has(id) &&
        !MaterialView.candidates(data.library, review.no, true).some(c => c.id === id));
      if (added.length) {
        added.forEach(([id]) => announced.add(id));
        applyPayload(await Studio.api(base, {cache:'no-store'}), true);
        Studio.notice('場面 ' + [...new Set(added.map(([, review]) => review.no))].join('・') + ' に、自動で直した案を追加しました。');
      }
      updateReviews();
    } catch (_) { wait = Object.values(reviews).some(review => ['checking','redrawing'].includes(review.status)) ? 15000 : 0; }
    finally { reviewsLoading = false; }
    if (reviewsAgain) { reviewsAgain = false; wait = 500; }
    if (wait) reviewsTimer = setTimeout(loadReviews, wait);
  }
  const photo = window.MaterialPhoto?.({getData:() => data, cardSrc, loadCards, onMode:no => comments.variant(no)});
  const sceneCandidates = no => data ? MaterialView.candidates(data.library, no, $('show-hidden-candidates').checked) : [];
  const display = row => MaterialView.mode(row, data.library);
  // いま書き出しに使う編集指示（サーバーの material_store.current_notes と同じ決まり）
  function notesInUse(no) {
    const row = data?.rows.find(item => String(item.no) === String(no));
    const ids = row && display(row) === 'image' ? MaterialView.selectedIds(data.library, String(no)) : [];
    return (ids.length ? ids : [sceneNoteKey(no)]).map(id => noteValue(String(no), id));
  }
  const jobDay = String(window.materialJobId).match(/^(\d{4})(\d\d)(\d\d)_/);
  const citations = window.MaterialCitations?.mount({base, rows:() => data?.rows || [], notes:notesInUse, flush:() => flushEditNotes(),
    apply:next => { applyPayload(next); if ($('preview-dialog').open) $('review-status').textContent = '編集指示に出典を足しました。'; },
    recent:!!jobDay && Date.now() - new Date(jobDay[1] + '-' + jobDay[2] + '-' + jobDay[3]).getTime() < 21 * 86400000});
  const textEditor = window.MaterialText?.mount({onSave:saveText, onError:error => Studio.notice(error.message, true)});
  function openText(no, candidate) {
    if (!textEditor || !candidate) return;
    const row = data.rows.find(item => String(item.no) === String(no));
    textEditor.open({no:String(no), candidate, url:src(candidate), sentence:row?.sentence || '',
      adopted:MaterialView.selectedIds(data.library, String(no)).includes(candidate.id)});
  }
  // 直した範囲だけを送り、元の候補を残して新しい候補にする。元が採用中なら、その位置で差し替える
  async function saveText({no, candidate, blob, boxes, summary, adopt}) {
    if (busy) return false;
    await flushEditNotes(no);
    const request_id = crypto.randomUUID().replaceAll('-', ''), body = new FormData();
    Object.entries({kind:'text', no, candidate_id:candidate.id, request_id, revision:data.library.revision, count:'1',
      boxes:JSON.stringify(boxes), summary:JSON.stringify(summary)}).forEach(([key, value]) => body.append(key, value));
    body.append('image', blob, 'text.png');
    const next = await Studio.api(base + '/variant', {method:'POST', body});
    const added = next.library.requests[request_id]?.candidate_id;
    applyPayload(next);
    if ($('preview-dialog').open && reviewNo === no && added) { reviewReference = candidate.id; reviewCandidate = added; }
    revealCandidate = {no, id:added};
    const adopted = adopt && added && await select(no, 'select', added, undefined, candidate.id);
    if ($('preview-dialog').open) renderReview();
    Studio.notice(adopted === true ? '文字を直した画像を採用しました。元の画像は候補に残っています。' :
      '文字を直した画像を候補に足しました。元の画像も残っています。' + (adopted ? '採用は保存待ちです。つながりしだい自動で保存します。' : ''));
    return true;
  }
  // 非表示の指摘を開く間だけ、その画像をコメント画面に渡す。一覧・採用・チームの候補は変えない。
  const hiddenLink = $('hidden-comment-link'), choices = $('choose-hidden-comment');
  const pendingNotice = $('hidden-comment-update');
  let commentFocus = null, checkingComments = false;
  function reviewCandidates(no) {
    if (commentFocus && String(commentFocus.row.no) === String(no)) {
      return MaterialView.candidates(data.library, no, true).filter(c => c.id === commentFocus.id);
    }
    return sceneCandidates(no);
  }
  function pendingImages() {
    const hidden = [];
    let outside = 0, count = 0;
    if (data && comments.total && Object.keys(data.library.hidden_candidates || {}).length) {
      const lib = data.library, view = currentView();
      for (const row of data.rows) {
        const open = comments.openScenes.get(String(row.no));
        if (!open) continue;
        const excluded = !MaterialView.matches(row, lib, view);
        if (excluded) outside += open;
        MaterialView.candidates(lib, row.no, true).forEach(({id}, index) => {
          if (!lib.hidden_candidates?.[id]) return;
          const n = comments.openCount(id);
          if (n) hidden.push({row, id, index:index + 1, count:n, excluded});
          count += n;
        });
      }
    }
    return {hidden, count, outside};
  }
  function syncPending() {
    const {hidden, count, outside} = pendingImages();
    const multiple = hidden.length > 1;
    $('hidden-feedback').hidden = !count;
    if (!multiple) choices.hidden = true;
    if (!count) { choices.textContent = ''; hiddenLink.dataset.targetCandidate = ''; return; }
    $('hidden-comment-counts').textContent = '通常 ' + (comments.total - count) + '件 ・ 非表示 ' + count + '件';
    $('hidden-comment-outside').textContent = outside ? '全体のうち絞り込み外 ' + outside + '件' : '';
    hiddenLink.textContent = multiple ? '非表示の画像を選ぶ（' + hidden.length + '枚）' : '非表示の指摘を開く';
    hiddenLink.dataset.targetCandidate = multiple ? '' : hidden[0].id;
    if (multiple) {
      hiddenLink.setAttribute('aria-controls', choices.id);
      hiddenLink.setAttribute('aria-expanded', String(!choices.hidden));
    } else {
      hiddenLink.removeAttribute('aria-controls');
      hiddenLink.removeAttribute('aria-expanded');
    }
    const active = document.activeElement?.dataset?.targetCandidate;
    choices.textContent = '';
    if (choices.hidden) return;
    for (const item of hidden) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'button';
      button.dataset.targetCandidate = item.id;
      button.textContent = '場面' + item.row.no + '・候補' + item.index + '（' + item.count + '件）' +
        (item.excluded ? ' 絞り込み外' : '');
      button.addEventListener('click', () => openPending(item.id));
      choices.append(button);
      if (active === item.id) button.focus({preventScroll:true});
    }
  }
  async function openPending(id) {
    if (busy || checkingComments || $('preview-dialog').open) return;
    checkingComments = true;
    pendingNotice.textContent = '最新の状態を確認中…';
    try {
      // クリック時だけ再確認する。ほかの人が対応済みにしたり候補に戻した場合、別の画像に進めない。
      const [latest, current] = await Promise.all([readLatest(), comments.refresh()]);
      if (!current) throw new Error();
      pendingNotice.textContent = '';
      if (busy || document.querySelector('dialog[open]')) return;
      if (latest.library.revision > data.library.revision) applyPayload(latest, true);
      const item = pendingImages().hidden.find(c => c.id === id);
      if (!item) {
        pendingNotice.textContent = '状況が変わりました。現在の候補と指摘の件数を確認してください。';
        return;
      }
      commentFocus = item;
      openReview(item.row.no, item.id, 'comments', [item.row]);
    } catch (_) {
      commentFocus = null;
      pendingNotice.textContent = '最新の状態を確認できません。少し待って、もう一度開いてください。';
    } finally { checkingComments = false; }
  }
  hiddenLink.addEventListener('click', () => {
    if (busy || checkingComments) return;
    if (hiddenLink.dataset.targetCandidate) openPending(hiddenLink.dataset.targetCandidate);
    else { choices.hidden = !choices.hidden; syncPending(); }
  });
  const comments = MaterialComments.mount({
    base, sceneCandidates:reviewCandidates, assetUrl:cardSrc, loadCards,
    isHidden:id => commentFocus?.id === id || !!data?.library.hidden_candidates?.[id],
    switchImage:id => { reviewCandidate = id; renderReview(); $('comment-history-bar').focus(); },
    onChange() {
      $('comment-summary').textContent = comments.summary === '未対応コメント 0 件' ? '' : comments.summary;
      if (!data) return;
      updateEditLink();
      if (filter === 'comments') { draw(); return; }
      if (currentView().extra?.terms.pending) { draw(); return; }
      syncPending();
      document.querySelector('[data-filter="comments"]').textContent = '未対応コメント ' + comments.openScenes.size;
      document.querySelectorAll('.scene').forEach(scene => {
        const count = comments.openScenes.get(scene.dataset.no);
        scene.querySelector('.scene-comments').innerHTML = count ? StudioStatus.html('attention', '未対応コメント ' + count) : '';
        scene.querySelectorAll('[data-action="comments"]').forEach(button => {
          button.textContent = comments.label(button.closest('.candidate').dataset.candidate);
        });
      });
    }
  });
  // このタブから書き出した全編のZIPだけを案内する。リンクには案件情報を渡さない。
  let readyExport = null, selectionFinished = false;
  function updateEditLink() {
    const receipt = data?.export?.last;
    if (readyExport && (!selectionFinished || data.status !== 'completed' || data.export?.changed !== false ||
        receipt?.selection_hash !== readyExport.hash || receipt?.revision !== readyExport.revision ||
        data.library.revision !== readyExport.revision || comments.openScenes.size ||
        noteDrafts.size || keptNotes.all().length || keptChanges.all().length)) readyExport = null;
    const show = !!readyExport && !busy;
    $('prepare-edit').hidden = !show;
    $('next-action').hidden = show;
    $('download').classList.toggle('dark', selectionFinished && !show);
  }
  function setBusy(value) {
    busy = value;
    updateEditLink();
    $('comment-review-start').disabled = value || !firstCommentRow;
    hiddenLink.disabled = value;
    document.querySelectorAll('#rows button, #scene-jump button, #before-jump, #review-sequence button, #refresh, #undo, #variant-submit, #review-adopt, #review-adopt-next, #review-skip, #review-next, #review-use-reference, #review-candidate-id, #review-reference-id, #review-visibility, #show-hidden-candidates, #review-show-hidden, #review-scene-none').forEach(button => { button.disabled = value || button.dataset.visibilityLocked === 'true'; });
    $('review-next').disabled = value || !reviewTarget;
    if ($('preview-dialog').open) reviewButtons();
    updateReviewNavigation();
    if (regionEditor && !regionEditor.valid()) $('variant-submit').disabled = true;
    updateOperations();
  }
  // グリッドの1枚（2026-12-09）。採用中の画像（なければ一番新しい候補）を大きく、原稿を下に。押すと「大きく比較・採用」。
  function gridCard(row, lib) {
    const no = String(row.no), ids = MaterialView.selectedIds(lib, no), mode = display(row);
    const list = MaterialView.displayOrder(sceneCandidates(no), ids);
    const checking = reviewStatus === MaterialView.noneWithCandidates;
    const shown = checking ? MaterialView.candidates(lib, no).at(-1) : list[0];
    const selectionState = MaterialView.state(row, lib), open = comments.openScenes.get(no);
    const placeholder = text => '<span class="grid-placeholder">' + text + '</span>';
    const media = mode === 'hold' ? placeholder('前の素材を継続') : mode === 'none' && !checking ? placeholder('素材なし') :
      shown ? '<img data-card-src="' + cardSrc(shown) + '" alt="' + esc(shown.label) + '">' : placeholder('候補なし');
    return '<article tabindex="-1" class="scene grid-scene" data-tone="' + StudioStatus.describe(selectionState).tone + '" data-selection-tone data-no="' + esc(no) + '">' +
      '<button type="button" class="grid-image" data-action="compare" data-candidate="' + esc(shown?.id || '') + '" aria-label="' + esc('No.' + no + 'を大きく比較・採用') + '">' + media +
      (checking && shown ? '<span class="grid-count">未採用の候補</span>' :
        ids.length > 1 ? '<span class="grid-count">' + ids.length + '枚を採用</span>' : '') + '</button>' +
      '<div class="grid-caption"><span class="scene-number">' + esc(no.padStart(3,'0')) + '</span><span class="selection-state">' + StudioStatus.html(selectionState) + '</span>' +
      '<span class="scene-comments">' + (open ? StudioStatus.html('attention', '未対応コメント ' + open) : '') + '</span>' +
      '<span class="grid-review" hidden>' + StudioStatus.html('attention', '気になる点') + '</span>' +
      '<span class="hint grid-candidates">候補 ' + list.length + '</span></div>' +
      '<p class="sentence">' + esc(row.sentence) + '</p>' +
      (lib.flags[no] ? '<p class="hint flag-label">' + esc(lib.flags[no]) + '</p>' : '') +
      '<p class="scene-operation status-text" role="status" aria-live="polite" hidden></p>' + againButtons + batchPick(row, lib) + '</article>';
  }
  // 章ごとのページ（2026-12-09）。章の札で切り替え、一覧の下に前後の章へのボタンを出す。
  function drawChapterTabs(chapters, rows, lib) {
    const tabs = $('chapter-tabs'), pager = $('chapter-pager'), current = $('chapter-filter').value;
    tabs.hidden = chapters.size < 2;
    if (tabs.hidden) { pager.hidden = true; return; }
    const pendingIn = id => rows.filter(row => MaterialView.chapter(row) === id && display(row) === 'image' && !lib.selections[String(row.no)]).length;
    const tab = (id, label, count, pendingCount) => '<button type="button" data-chapter="' + esc(id) + '" aria-pressed="' + (current === id) + '">' +
      '<strong>' + esc(label) + '</strong><small>' + count + '場面' + (pendingCount ? ' · 未採用 ' + pendingCount : '') + '</small></button>';
    const pendingAll = rows.filter(row => display(row) === 'image' && !lib.selections[String(row.no)]).length;
    tabs.innerHTML = tab('', 'すべての章', rows.length, pendingAll) + [...chapters].map(([id, label]) =>
      tab(id, label, rows.filter(row => MaterialView.chapter(row) === id).length, pendingIn(id))).join('');
    const ids = [...chapters.keys()], index = ids.indexOf(current);
    pager.hidden = index < 0;
    if (index < 0) return;
    pager.innerHTML = (index > 0 ? '<button type="button" class="button" data-chapter="' + esc(ids[index - 1]) + '">← ' + esc(chapters.get(ids[index - 1])) + '</button>' : '<span></span>') +
      (index < ids.length - 1 ? '<button type="button" class="button dark" data-chapter="' + esc(ids[index + 1]) + '">' + esc(chapters.get(ids[index + 1])) + ' →</button>' : '<span class="hint">最後の章です</span>');
  }
  function draw() {
    if (!data) return;
    // Replacing the textarea ends an active IME session, even if focus is restored.
    if (composingNote) { redrawAfterComposition = true; return false; }
    const lib = data.library, rows = data.rows;
    // 自動保存で「編集指示あり」に変わっても、書き終えるまで入力欄を消さない。
    const active = document.activeElement;
    if (reviewStatus && active?.matches?.('#rows .edit-note-input') &&
        rows.some(row => String(row.no) === active.dataset.no && row.review_status !== reviewStatus)) {
      active.onblur = () => setTimeout(draw, 0);
      return false;
    }
    const hiddenCount = Object.values(lib.hidden_candidates || {}).filter(Boolean).length;
    $('hidden-candidates-control').hidden = !hiddenCount;
    $('hidden-candidates-count').textContent = '（' + hiddenCount + '枚）';
    if (!hiddenCount) $('show-hidden-candidates').checked = false;
    const required = rows.filter(row => display(row) === 'image');
    const adopted = required.filter(row => lib.selections[String(row.no)]).length;
    $('adoption-count').textContent = adopted + ' / ' + required.length + ' 場面を採用';
    const adoptionProgress = $('adoption-progress');
    if (adoptionProgress) { adoptionProgress.max = Math.max(required.length, 1); adoptionProgress.value = adopted; }
    StudioStatus.apply($('job-status'), data.status);
    const unresolved = MaterialView.remaining(rows, lib);
    const remaining = unresolved.length;
    const pending = required.length - adopted;
    const flags = rows.filter(row => lib.flags[String(row.no)]).length;
    $('organize-flags').hidden = !window.MaterialFlagReview || (!flags && !data.has_export_notes && !data.flag_history);
    $('organize-flags-here').hidden = filter !== 'flagged' || $('organize-flags').hidden;
    const choosing = remaining > 0 || !rows.length;
    ['generation','selection','export'].forEach((step, index) => {
      const element = $('library-step-' + step);
      const current = data.status !== 'completed' ? 0 : choosing ? 1 : 2;
      element.setAttribute('aria-current', index === current ? 'step' : 'false');
      element.classList.toggle('is-done', index < current);
    });
    const finished = !choosing && data.status === 'completed';
    selectionFinished = finished;
    $('download').textContent = finished ? 'ZIPを保存' : '途中版ZIP';
    const interrupted = ['error','failed','interrupted','cancelled'].includes(data.status);
    $('inspect-progress').hidden = !interrupted;
    $('next-action').textContent = interrupted
      ? '生成は途中で止まっています。手直し画面の「残りの生成を再開」で作れます。' + (adopted ? '採用分は書き出せます。' : '')
      : pending ? 'あと ' + pending + ' 場面' : remaining ? '要確認 ' + remaining + ' 場面' :
        finished ? '選び終わりました。' : data.status === 'completed' ? '場面なし' : '生成の完了までお待ちください。';
    const empty = rows.filter(row => MaterialView.noImage(row, lib)).length;
    document.querySelectorAll('[data-filter]').forEach(button => {
      const labels = {all:'すべて',pending:'未採用',selected:'採用済み',flagged:'要修正',empty:'絵がまだ無い',comments:'未対応コメント'};
      const count = {all:rows.length,pending,selected:adopted,flagged:flags,empty,comments:comments.openScenes.size}[button.dataset.filter];
      button.textContent = labels[button.dataset.filter] + ' ' + count;
      if (button.dataset.filter === 'empty') button.hidden = !empty && filter !== 'empty';
    });
    const exported = data.export?.last;
    $('export-state').textContent = exported ? (data.export.changed ? 'この画面での前回書き出し後に変更があります。編集側へ渡すときは、もう一度書き出してください。' : 'この画面で前回書き出した採用内容と一致しています。') : '';
    $('export-state').classList.toggle('status-text', !!data.export?.changed);
    $('export-state').dataset.tone = data.export?.changed ? 'attention' : 'neutral';
    $('selection-summary').innerHTML = StudioStatus.html('selection_pending', '未採用 ' + (required.length - adopted) + ' 場面') +
      StudioStatus.html('adopted', '採用済み ' + adopted + ' 場面') + StudioStatus.html('flagged', '要修正 ' + rows.filter(row => lib.flags[String(row.no)]).length + ' 場面');
    const selectedChapter = initialView ? lastVisit?.chapter || '' : $('chapter-filter').value;
    const chapters = new Map(rows.map(row => [MaterialView.chapter(row), row.chapter_title || (row.chapter_index != null ? '第' + row.chapter_index + '章' : '章の情報なし')]));
    $('chapter-filter').innerHTML = '<option value="">すべての章</option>' + [...chapters].map(([id, label]) => '<option value="' + esc(id) + '">' + esc(label) + '</option>').join('');
    $('chapter-filter').value = chapters.has(selectedChapter) ? selectedChapter : '';
    drawReviewFilter(rows);
    drawChapterTabs(chapters, rows, lib);
    document.querySelectorAll('[data-filter]').forEach(button => { const active = button.dataset.filter === filter; button.classList.toggle('active', active); button.setAttribute('aria-pressed', String(active)); });
    const view = currentView();
    const visible = rows.filter(row => MaterialView.matches(row, lib, view));
    firstCommentRow = visible.find(row => sceneCandidates(row.no).length);
    syncPending();
    reviewTarget = MaterialView.reviewStart(rows, lib, view);
    const actions = {pending:'次の未採用へ', selected:'採用済みを見る', flagged:'要修正を見る',
      comments:'コメントを確認', empty:'場面を確認', issue:'要確認の場面へ', all:'順に確認する'};
    $('review-next').textContent = reviewTarget ? actions[reviewTarget.kind] : '該当なし';
    const fields = [reviewStatus, view.chapter, view.query, view.extra].filter(Boolean).length;
    const filtered = fields > 0 || filter !== 'all';
    $('clear-view').hidden = !filtered;
    // 絞り込んだ範囲が終わっても、別の章や検索外の場面へ勝手に移動しない。
    const outside = filtered && remaining > 0 && !unresolved.some(row => MaterialView.matches(row, lib, view));
    const reset = filtered && !finished && (!visible.length || outside && reviewTarget?.kind === 'all');
    $('clear-view').classList.toggle('next-reset', reset);
    $('review-next').classList.toggle('dark', choosing && !!reviewTarget && !reset);
    if (outside && !interrupted && data.status === 'completed') {
      $('next-action').textContent = '表示範囲外に要確認 ' + remaining + ' 場面';
    }
    $('search-count').textContent = view.extra ? '　' + view.extra.label + '　' + visible.length + '件' : fields ? ' (' + fields + ')' : '';
    if (initialView && fields) $('library-search').open = true;
    if (reviewStatus === MaterialView.noneWithCandidates && data.status === 'completed') {
      $('next-action').textContent = '画像を使わない場面は「素材なし」のままでOKです。';
    }
    $('scene-count').textContent = visible.length + ' / ' + rows.length + ' 場面を表示';
    $('visible-count').textContent = filtered ? $('scene-count').textContent : '';
    // 候補の帯の横位置を場面ごとに保つ。採用中が左・新しい候補ほど左に並ぶ（2026-12-09）ので、
    // 見ていた候補を同じ位置に戻し、新しく増えた候補・いま採用した候補は帯の中に見えるようにする。
    const list = $('rows'), stripPositions = new Map();
    for (const strip of list.querySelectorAll('.candidate-strip')) {
      const box = strip.getBoundingClientRect();
      const cards = [...strip.querySelectorAll('.candidate')];
      const anchor = cards.find(card => card.getBoundingClientRect().right > box.left + 1);
      stripPositions.set(strip.parentElement.dataset.no, {
        left:strip.scrollLeft, ids:new Set(cards.map(card => card.dataset.candidate)),
        anchor:anchor?.dataset.candidate || '', delta:anchor ? box.left - anchor.getBoundingClientRect().left : 0
      });
    }
    list.classList.toggle('grid-layout', layout === 'grid');
    document.querySelectorAll('[data-layout]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.layout === layout)));
    list.innerHTML = visible.map(row => {
      if (layout === 'grid') return gridCard(row, lib);
      const no = String(row.no), ids = MaterialView.selectedIds(lib, no), mode = display(row);
      const candidates = MaterialView.displayOrder(sceneCandidates(no), ids);
      const hiddenInScene = (lib.candidates[no] || []).filter(c => lib.hidden_candidates?.[c.id]).length;
      const selectionState = MaterialView.state(row, lib);
      return '<article tabindex="-1" class="scene" data-tone="' + StudioStatus.describe(selectionState).tone + '" data-selection-tone data-no="' + esc(no) + '"><div class="scene-caption"><div><span class="scene-number">' +
        esc(String(row.no).padStart(3,'0')) + '</span><span class="pill">' + esc(row.chapter_title || ('第' + (row.chapter_index ?? 1) + '章')) +
        '</span><span class="selection-state">' + StudioStatus.html(selectionState) + '</span><span class="scene-comments">' +
        (comments.openScenes.has(no) ? StudioStatus.html('attention', '未対応コメント ' + comments.openScenes.get(no)) : '') + '</span>' +
        '</div><p class="sentence">' + esc(row.sentence) + '</p>' + (row.unmatched ? '<p class="hint">原稿と一字一句は同じでない抜粋です。</p>' : '') + '<div class="display-options">' +
        '<span class="hint">表示：</span><button data-action="image" class="' + (mode === 'image' ? 'chosen' : '') + '">素材を切り替え</button><button data-action="hold" class="' + (mode === 'hold' ? 'chosen' : '') + '">前の素材を継続</button>' +
        '<button data-action="none" class="' + (mode === 'none' ? 'chosen' : '') + '">素材なし</button>' +
        '<button class="compare-scene" data-action="compare">大きく比較・採用</button><button data-action="photo_edit">写真を加工</button><button data-action="flag">' + (lib.flags[no] ? '修正メモを変更' : '要修正にする') + '</button></div>' +
        (mode !== 'image' || !ids.length ? noteField(no, sceneNoteKey(no)) : '') +
        (lib.flags[no] ? '<p class="hint flag-label">' + esc(lib.flags[no]) + '</p>' : '') +
        '<p class="scene-operation status-text" role="status" aria-live="polite" hidden></p>' + againButtons + batchPick(row, lib) +
        (hiddenInScene ? '<p class="hint">非表示の候補 ' + hiddenInScene + '枚' + (!candidates.length ? ' · 上の「非表示の候補も表示」から戻せます。' : '') + '</p>' : '') +
        '</div><div class="candidate-strip">' + candidates.map(c => {
          const position = ids.indexOf(c.id), chosen = position >= 0, hidden = !!lib.hidden_candidates?.[c.id];
          const chooseLabel = chosen ? (sequenceTools ? '✓ 採用中 ' + esc(MaterialView.imageNumber(no, position)) + '（解除）' : '✓ 採用中（解除する）') :
            sequenceTools && ids.length ? '1枚目と入れ替える' : 'この候補を採用';
          return '<div class="candidate ' + (chosen ? 'selected' : hidden ? 'candidate-hidden' : '') + '" data-candidate="' + esc(c.id) + '">' +
            '<button class="image-button" data-action="preview" aria-label="候補を拡大"><img data-card-src="' + cardSrc(c) + '" alt="' + esc(c.label) + '"></button>' +
            '<div class="candidate-body"><div class="candidate-caption"><strong>' + esc(c.label) + '</strong><span class="hint">' + esc(c.created_at?.slice(0,10)) + '</span></div>' +
            (hidden ? '<p class="hidden-candidate-label">非表示</p>' : '') +
            '<div class="candidate-review" role="status" hidden></div>' +
            (candidateNotes(c) ? '<p class="hint">' + esc(candidateNotes(c)) + '</p>' : '') +
            (poseNames[c.presenter?.pose_id] ? '<p class="hint">すあし社長：' + esc(poseNames[c.presenter.pose_id]) + '</p>' : '') +
            '<button type="button" class="button wide candidate-comments" data-action="comments">' + esc(comments.label(c.id)) + '</button>' +
            (hidden ? '<button class="button wide" data-action="restore">候補に戻す</button>' :
              '<button class="button ' + (chosen ? 'adopted' : '') + ' wide" data-action="' + (chosen ? 'clear' : 'select') + '">' + chooseLabel + '</button>' +
              (sequenceTools && ids.length ? '<div class="image-sequence-tools">' + sequenceButtons(ids, c.id) + '</div>' : '') +
              // 採用した画像（と、指示が残っている画像）の真下に、そのまま書ける欄を出す。
              (chosen || noteValue(no, c.id) ? noteField(no, c.id, position) : '') +
              '<div class="candidate-tools">' + (textEditor ? '<button data-action="text" title="画像の文字を打ち替える・大きさや色を変える・消す（AIなし・費用なし）">文字を直す</button>' : '') + '<button data-action="edit">この画像を直す</button><details class="candidate-more"><summary>その他</summary><div class="candidate-more-actions"><button data-action="flip">左右反転</button><button data-action="hide" data-visibility-locked="' + chosen + '"' + (chosen ? ' disabled title="採用を解除してから非表示にできます"' : '') + '>候補から非表示</button></div></details></div>') +
            (c.web_source_url ? '<a class="hint" href="' + esc(/^https?:\/\//.test(c.web_source_url) ? c.web_source_url : '#') + '" target="_blank" rel="noopener">出典を確認 ↗</a>' : '') +
            '</div></div>';
        }).join('') + '<div class="add-candidate"><span>＋</span><strong>' + (candidates.length ? '別の案も比べる' : 'この場面の素材を追加') + '</strong>' +
        '<button class="button" data-action="generate">候補を生成</button><button class="text-button" data-action="upload">画像を取り込む</button>' +
        '<button class="text-button" data-action="reuse">別の場面の画像を使う</button></div></div></article>';
    }).join('') || '<div class="empty"><p>' + (rows.length ? '該当する場面がありません。絞り込みを解除して確認できます。' : '原稿を解析中、またはまだ素材がありません。「詳しい進捗・手直し」から確認できます。') + '</p></div>';
    loadCards(list);
    if (stripPositions.size) {
      for (const strip of list.querySelectorAll('.candidate-strip')) {
        const no = strip.parentElement.dataset.no, position = stripPositions.get(no);
        if (!position) continue;
        const cards = [...strip.querySelectorAll('.candidate')];
        const anchor = cards.find(card => card.dataset.candidate === position.anchor);
        if (anchor) {
          strip.scrollLeft = 0;
          strip.scrollLeft = anchor.getBoundingClientRect().left - strip.getBoundingClientRect().left + position.delta;
        } else strip.scrollLeft = position.left;
        const added = cards.find(card => !position.ids.has(card.dataset.candidate));
        const acted = revealCandidate?.no === no ? cards.find(card => card.dataset.candidate === revealCandidate.id) : null;
        const target = added || acted;
        if (target) {
          const box = strip.getBoundingClientRect(), rect = target.getBoundingClientRect();
          if (rect.left < box.left) strip.scrollLeft -= box.left - rect.left;
          else if (rect.right > box.right) strip.scrollLeft += rect.right - box.right;
        }
      }
    }
    revealCandidate = null;
    const operations = Object.values(lib.requests);
    const requested = operations.reduce((n, op) => n + (op.requested_images || 0), 0);
    $('cost-note').textContent = 'この画面からの追加生成：' + requested + ' 案を依頼。金額は未集計です。利用先の請求と照合して振り返ります。';
    updateReviews();
    if ($('preview-dialog').open) renderReview();
    citations?.redraw();
    setBusy(busy);
    if (initialView) { initialView = false; restorePosition(lastVisit); }
    return true;
  }
  // 入れ替え中・通信切れ・ログイン切れの知らせ。消えずに出しておき、つながったら自動で消す
  // needsReload：画面を読み込み直すまで保存できない（403）。残りは端末にあるので、読み込み直しを引き止めない
  let refreshTimer = 0, refreshTrouble = null, saveTrouble = null, noteFailure = null, needsReload = false;
  const sentence = text => String(text).replace(/。?$/, '。');
  const AUTO_LIMIT = 45000, HAND_LIMIT = 110000;  // 返事を待つ上限（自動の読み込み・手で押した時）
  const readLatest = () => Studio.api(base, {cache:'no-store', timeout:AUTO_LIMIT});
  function showTrouble() {
    const notes = [...noteTrouble.values()].filter(state => state === 'waiting').length, waiting = waitingChanges().length + notes;
    const error = saveTrouble || refreshTrouble || (notes ? noteFailure : null), box = $('update-state');
    box.hidden = !error;
    if (!error) return;
    const why = [401, 403, 429, 507].includes(error.status) ? sentence(error.message) : error.code === 'deployment_pending' ? 'スタジオを新しい版に入れ替えています（5分ほど）。' :
      error.status === 500 ? 'サーバーでうまく保存できませんでした。' : 'サーバーにつながりません。';
    box.textContent = why + (!waiting ? ' 保存済みの内容は見られます。つながりしだい自動で読み込み直します。' : ' 採用や指示の変更 ' + waiting + '件は保存待ちです。' +
      (error.status === 403 ? '画面を読み込み直すと、続けて保存します。' : 'つながりしだい自動で保存します。' +
        (keptChanges.durable() && keptNotes.durable() ? '閉じても、同じブラウザーで開き直せば続きを保存します。' : 'この画面は、保存が終わるまで閉じないでください。')));
  }
  // auto：つながるまで自動で読み直す時。画面を止めずに裏で読み、返事が来なければ見切りをつける
  async function refresh(auto = false) {
    if (busy) return;
    clearTimeout(refreshTimer);
    if (!auto) {
      setBusy(true);
      $('operation-state').hidden = false;
      $('operation-state').dataset.tone = 'working';
      $('operation-state').textContent = '生成済みの画像を候補に取り込んでいます。画像の再生成はしません。';
    }
    try {
      const synced = await Studio.api(base + '/sync', {method:'POST', timeout:auto ? AUTO_LIMIT : HAND_LIMIT});
      const place = auto && data ? viewPosition() : null;  // 自動の読み直しでは、見ていた場面と位置をそのままにする
      applyPayload(synced); if (place?.no) restorePosition(place);
      refreshTrouble = null; resumePending(); sendKept();
      const broken = synced.unreadable || [];
      if (broken.length) Studio.notice('場面 ' + broken.slice(0, 8).join('・') + (broken.length > 8 ? ' ほか' : '') +
        ' の絵を読み込めませんでした。ほかの場面は読み込みました。この場面は「候補を生成」で作り直してください。', true);
    }
    catch (error) {
      if (Studio.willRecover(error)) {
        refreshTrouble = error;
        refreshTimer = setTimeout(function again() { if (busy) refreshTimer = setTimeout(again, 3000); else return refresh(true); }, 20000);
        // 取り込みは受け付けなくても、保存済みの内容は見られる。端末に預かった採用と指示・作成中の候補も、ここで画面に戻す
        if (!data) try { applyPayload(await readLatest()); resumePending(); sendKept(); } catch (_) { /* つながったら読み込む */ }
      } else { refreshTrouble = null; Studio.notice(error.message, true); }
    }
    finally { showTrouble(); if (!auto) setBusy(false); }
  }
  // 保存できなかった採用・表示の変更。順番どおりに、つながるまで自動で送り直す。その間も画面は見られる。
  // problem がある物は、もう送っても通らない（ほかの人が先に変えた・できない操作だった）。捨てずに見せて、本人に選んでもらう
  const waitingChanges = () => keptChanges.all().filter(change => !change.problem);
  let waitingTimer = 0, sending = null, direct = null, inFlight = '';  // direct：画面から直接送っている1件が終わるのを待つ約束
  function heldChanged() {
    heldScenes = new Map();
    for (const change of keptChanges.all()) if (heldScenes.get(change.no) !== 'waiting') heldScenes.set(change.no, change.problem ? 'stuck' : 'waiting');
    updateEditLink(); drawUnsaved(); showTrouble(); updateOperations();
  }
  const sendChange = (lib, {no, action, candidate_id, note, replace_id}) => Studio.api(base + '/selection', {method:'POST',
    timeout:AUTO_LIMIT, body:JSON.stringify({revision:lib.revision, selection_revision:lib.selection_revision, no, action, candidate_id, note, replace_id})});
  // 保存できた変更で要らなくなった「保存できなかった変更」を片づける（選び直した後まで、書き出しを止めない）。
  // 一覧の並びは押した順。後から押した変更は、まだ本人の答えを待っているので残す
  function dropReplaced(done) {
    const held = keptChanges.all(), at = held.findIndex(change => change.id === done.id);
    for (const old of at < 0 ? held : held.slice(0, at)) if (old.problem && MaterialWaiting.replaces(done, old)) keptChanges.drop(old.id);
  }
  function sendWaiting() {
    sending ||= (direct ? direct.then(sendInOrder) : sendInOrder()).finally(() => { sending = null; inFlight = ''; heldChanged(); });
    return sending;
  }
  function sendAgain(ms) { clearTimeout(waitingTimer); waitingTimer = setTimeout(sendWaiting, ms); }
  async function sendInOrder() {
    clearTimeout(waitingTimer); waitingTimer = 0;
    let saved = 0, stuck = 0, latest = null;
    for (let change = waitingChanges()[0]; change; change = waitingChanges()[0]) {
      inFlight = change.id;
      // 自分が送って変わったか（前に送って、返事だけ届かなかった物も含む）。ほかの人が先に同じ操作をしていた時は、
      // 後ろの変更をその場面に付け替えない（付け替えると、ほかの人の採用を確かめずに上書きする）
      const unsure = !!change.unsure;
      let mine = unsure;
      try {
        latest = await MaterialWaiting.save(change, {known:latest, read:readLatest, send:lib => {
          mine = true;
          keptChanges.update(change.id, {unsure:true});
          return sendChange(lib, change);
        }});
        if (mine) for (const later of MaterialWaiting.rebase(keptChanges.all(), change, latest.library)) keptChanges.update(later.id, {before:later.before});
        dropReplaced(change); keptChanges.drop(change.id); saved += 1;
        applyPayload(latest);
      } catch (error) {
        latest = error.latest || null;
        if (latest) applyPayload(latest);
        const tries = (change.tries || 0) + (error.status === 500 ? 1 : 0);
        if (error.status === 403 || MaterialWaiting.waits(error) && tries < 4) {
          keptChanges.update(change.id, {tries, unsure:unsure || mine && !MaterialWaiting.turnedAway(error)});
          saveTrouble = error; needsReload ||= error.status === 403;
          if (error.status !== 403) sendAgain(15000);
          return;
        }
        if (keptChanges.update(change.id, {problem:error.message})) stuck += 1;  // 別のタブが先に片づけた物は数えない
      }
    }
    saveTrouble = null;
    const left = stuck ? '保存できなかった変更が ' + stuck + '件あります。' + below() + '、保存するかやめるかを選んでください。' : '';
    if (saved || stuck) Studio.notice((saved ? '待っていた変更 ' + saved + '件を保存しました。' : '') + left, !!stuck);
    if (left && $('preview-dialog').open) $('review-status').textContent = left;
  }
  // 「保存できなかった変更」の一覧は、拡大画面を開いている間は後ろに隠れて押せない
  const below = () => $('preview-dialog').open ? '拡大画面を閉じて、画面の下で' : '画面の下で';
  // 端末に残っている物の続き。前の日より古い採用は、いまも要るかを本人に確かめる
  let restored = false;
  function sendKept() {
    if (!restored) {
      restored = true;
      for (const change of waitingChanges()) if (Date.now() - change.at > MaterialWaiting.DAY) keptChanges.update(change.id, {problem:'前に押したまま、保存できていない変更です。'});
      restoreNotes();
    }
    heldChanged();
    if (waitingChanges().length) sendWaiting();
  }
  window.addEventListener('beforeunload', event => { if (!needsReload && (waitingChanges().length || [...noteTrouble.values()].includes('waiting'))) event.preventDefault(); });
  // 保存できなかった変更の一覧（画面の下）。消さずに置いておき、1件ずつ「保存する・やめる」を選ぶ
  const unsaved = $('unsaved-changes');
  function drawUnsaved() {
    if (!data) return;
    const changes = keptChanges.all().filter(change => change.problem), notes = [...noteConflicts.keys()];
    unsaved.hidden = !changes.length && !notes.length;
    if (unsaved.hidden) { unsaved.innerHTML = ''; return; }
    const button = (action, label, dark = false) => '<button type="button" class="button compact' + (dark ? ' dark' : '') + '" data-unsaved="' + action + '">' + label + '</button>';
    const name = (no, id) => (data.library.candidates[no] || []).find(c => c.id === id)?.label || '';
    const quote = (who, text) => '<p class="unsaved-text"><b>' + who + '</b>' + (text.trim() ? esc(text) : '（空）') + '</p>';
    unsaved.innerHTML = '<strong>保存できなかった変更が ' + (changes.length + notes.length) + '件あります</strong><ul>' + changes.map(change =>
      '<li data-id="' + esc(change.id) + '"><p><b>場面 ' + esc(change.no) + '：' + esc(MaterialWaiting.label(change)) + '</b>' +
      esc([name(change.no, change.candidate_id)].filter(Boolean).map(text => '「' + text + '」').join('')) + '<br>' + esc(change.problem) + '</p>' +
      (change.action === 'flag' ? quote('自分のメモ', change.note || '') + quote('いまのメモ', data.library.flags[change.no] || '') : '') +
      '<div class="actions">' + button('open', 'いまの場面を見る') + button('save', '自分の変更を保存する', true) + button('drop', 'やめる') + '</div></li>').join('') + notes.map(id =>
      '<li data-id="' + esc(id) + '" data-kind="note"><p><b>場面 ' + esc(noteScenes.get(id)) + '：編集への指示</b><br>' + esc(noteReasons.get(id) || REWRITTEN) + '</p>' +
      quote('自分の文', noteDrafts.get(id) || '') + quote('いまの文', noteConflicts.get(id)) +
      '<div class="actions">' + button('both', '両方を残す', true) + button('mine', '自分の文にする') + button('theirs', 'いまの文のままにする') + '</div></li>').join('') + '</ul>';
  }
  unsaved.addEventListener('click', event => {
    const button = event.target.closest('button[data-unsaved]');
    if (!button || busy) return;
    const {id, kind} = button.closest('[data-id]').dataset, action = button.dataset.unsaved;
    if (kind === 'note') { settleNote(id, action); return; }
    const change = keptChanges.get(id);
    if (!change) { heldChanged(); return; }
    if (action === 'open') { openReview(change.no, change.candidate_id || ''); return; }
    if (action === 'drop') { keptChanges.drop(id); heldChanged(); return; }
    // いま見えている場面を確かめたうえで押している。その場面から始めた、いちばん新しい変更として送る
    // （元の順番に残すと、間に押した別の変更が後から保存されて、いま選んだ方が負ける）
    keptChanges.drop(id);
    keptChanges.put({...change, problem:'', tries:0, unsure:false, at:Date.now(), before:MaterialWaiting.state(data.library, change.no)});
    heldChanged(); sendWaiting();
  });
  // 戻り値：true＝保存した／'waiting'＝保存待ち（つながりしだい自動で保存）／false＝保存していない
  // before：比べる元の場面。窓を開いてから保存するまで間がある物（要修正のメモ）は、開いた時の場面を渡す
  async function select(no, action, candidate, note, replace, before = MaterialWaiting.state(data.library, no)) {
    if (busy) return false;
    const undo = action === 'undo', waitingText = '保存待ちに入れました。つながりしだい自動で保存します。';
    const change = {id:crypto.randomUUID(), at:Date.now(), no:String(no), action, candidate_id:candidate, note, replace_id:replace, before};
    if (waitingChanges().length) {
      if (undo) {
        const last = waitingChanges().filter(item => item.id !== inFlight).at(-1);  // 送っている最中の1件は、もう取り消せない
        if (last) keptChanges.drop(last.id);
        Studio.notice(last ? '保存待ちの変更を1件取り消しました。' : 'いま保存しているところです。終わってから、もう一度押してください。', !last);
      } else {
        keptChanges.put(change);
        if (!sending && !waitingTimer && saveTrouble?.status !== 403) sendAgain(1000);
        if ($('preview-dialog').open) $('review-status').textContent = waitingText;
      }
      heldChanged();
      return undo ? false : 'waiting';
    }
    setBusy(true); inFlight = change.id;
    // 返事を待つ間に読み込み直しても消えないよう、送る前に端末へ残す。書き出しも、この1件が終わるのを待ってから始まる
    if (!undo) keptChanges.put({...change, unsure:true});
    let answered;
    direct = new Promise(resolve => { answered = resolve; });
    try {
      applyPayload(await (undo ? sendChange(data.library, change) :
        MaterialWaiting.save(change, {known:data, read:readLatest, send:lib => sendChange(lib, change)})));
      if (!undo) { dropReplaced(change); keptChanges.drop(change.id); heldChanged(); }
      Studio.notice(action === 'hide' ? '候補から非表示にしました。画像とコメントは残っています。' : action === 'restore' ? '候補に戻しました。' : undo ? '直前の操作を戻しました。' : '保存しました。');
      return true;
    } catch (error) {
      if (error.latest) applyPayload(error.latest);
      const later = !undo && (error.status === 403 || MaterialWaiting.waits(error)), memo = error.moved && action === 'flag';
      if (later) {
        keptChanges.put({...change, unsure:!MaterialWaiting.turnedAway(error)}); saveTrouble = error; needsReload ||= error.status === 403;
        if (error.status !== 403) sendAgain(10000);
      } else if (memo) keptChanges.put({...change, problem:'書いている間に、ほかの人がこの場面のメモを書き換えました。'});  // 書いた文を捨てない
      else keptChanges.drop(change.id);
      if (!undo) heldChanged();
      const message = later ? 'いまは保存できません。' + (error.status === 403 ? sentence(error.message) + '読み込み直すと、続けて保存します。' : waitingText) :
        memo ? 'メモは、ほかの人が先に書き換えています。書いた文は残してあります。' + below() + '、どちらを残すか選んでください。' :
        error.moved ? 'この場面は、ほかの操作で先に変わっています。最新の内容を表示しました。確かめてから、もう一度選んでください。' : error.message;
      Studio.notice(message, true);
      if ($('preview-dialog').open) $('review-status').textContent = message;
      return later ? 'waiting' : false;
    }
    finally { inFlight = ''; direct = null; answered(); setBusy(false); }
  }
  // 元の候補が決まっていて、文章の指示が要らない直し（反転・文字を全部消す・種類を変えるなど）
  function quick(no, kind, candidate, {preset = '', target_type = ''} = {}) {
    const submitted = {kind, no, candidate_id:candidate?.id || '', count:'1', revision:data.library.revision,
      request_id:crypto.randomUUID().replaceAll('-','')};
    const body = new FormData();
    Object.entries(submitted).forEach(([key, value]) => body.append(key, value));
    if (target_type) body.append('target_type', target_type);
    if (preset) body.append('preset', preset);
    queueCandidate(submitted, body, candidate?.id || '');
  }
  function variant(no, kind, candidate, selectRegion = false, again = null) {
    const current = sceneOperation(no);
    if (current && current.state !== 'failed') return;
    const row = data.rows.find(row => String(row.no) === no);
    operation = {no, kind, candidate_id:candidate?.id || '', request_id:crypto.randomUUID().replaceAll('-',''), revision:data.library.revision};
    const labels = {generate:'別の候補を作る', edit:'この候補を手直し', flip:'左右を反転した候補を追加', upload:'画像を候補に取り込む', reuse:'別の場面の画像を使う'};
    $('variant-title').textContent = labels[kind];
    $('variant-scene').textContent = row.sentence;
    // 直前に失敗した時の文・書きかけて閉じた文は、打ち直さずに続けられるように入れておく
    const failure = sceneFailure(no), key = draftKey(no, kind, candidate?.id);
    const failed = failure && failure.kind === kind && !failure.preset && !failure.target_type &&
      (kind !== 'edit' || failure.candidate_id === candidate?.id) ? failure.instruction : '';
    $('instruction').value = again?.instruction || drafts.get(key)?.text || failed || '';
    $('image-file').value = ''; $('variant-count').value = '1';
    const steps = kind === 'edit' ? candidate?.edit_steps || 0 : 0;
    $('edit-first').checked = !!steps && again?.edit_base === 'first';
    $('edit-first-field').hidden = !steps;
    $('edit-first-help').textContent = 'この候補は' + steps + '回直しています。直すたびに絵全体を描き直すため、色や線が少しずつ変わります。最初の版に、これまでの指示' + steps + '件と今回の指示をまとめて入れます。';
    const ai = kind === 'generate' || kind === 'edit';
    comments.variant(ai ? no : '');
    if ($('pose-field')) { $('pose-field').hidden = !ai; $('suasi-pose').value = ''; }
    $('instruction').hidden = $('instruction-label').hidden = !ai;
    $('instruction').required = kind === 'edit';
    $('instruction-label').textContent = kind === 'edit' ? 'どう直しますか？' : 'どんな案にするか';
    $('instruction').placeholder = kind === 'edit' ? '例：矢印を消す、男性を会社員に変える' : '例：主役を大きく、余白を減らして';
    const map = kind === 'generate' && drawnFromData(row);
    $('count-field').hidden = !ai || map;
    $('variant-preview').hidden = !candidate;
    if (candidate) $('variant-preview').src = src(candidate);
    $('variant-submit').textContent = ai ? '候補を生成する' : kind === 'flip' ? '反転して追加' : kind === 'reuse' ? 'この場面の候補に入れる' : '取り込む';
    $('variant-submit').disabled = busy;
    regionEditor?.reset(kind === 'edit' && !!candidate, selectRegion || !!again?.regions?.length, again?.regions);
    $('variant-help').textContent = kind === 'flip' ? '画像内の文字も反転します。文字がある素材は、指示して手直ししてください。元の候補は残ります。' :
      kind === 'reuse' ? '画像代はかかりません。選んだ画像をこの場面の候補に入れます。入れた後は、採用・2枚目として追加・「この画像を直す」・編集への指示が使えます。元の場面の画像はそのまま残ります。' :
      map ? '地図を、国境のデータから描き直します（画像代はかかりません）。元の候補・採用状態は残ります。' :
      ai && (candidate?.board || kind === 'generate' && row.engine === 'render' && !row.hand_fixed && row.diagram_blueprint?.board) ?
        '数字や言葉の図は、画像代なしで、文字を正確に描き直します。背景や人物の描き足しなど、この図で表せない依頼と、2案を選んだ時の2枚目は画像AIが描き、その分の従量料金がかかります。元の候補・採用状態は残ります。' :
      ai ? '画像生成を実行します（利用先の従量料金が発生します）。' + (window.materialByZukai ? '' : 'できた画像は自動で見直し、数字や依頼と合わない時は1回だけ描き直して別の候補に足します（その1枚分の料金も発生します）。') + '元の候補・採用状態は残ります。' : '元の候補を残して取り込みます。PNG・JPEG・WebPに対応しています。';
    $('reuse-field').hidden = kind !== 'reuse';
    if (kind === 'reuse' && !openReuse(no)) return;
    if (!photo && ['photo_edit','upload'].includes(kind)) {
      Studio.notice('画像の取り込み画面を読み込めません。再読み込みしてください。', true); return;
    }
    photo?.reset(operation);
    $('variant-dialog').showModal();
  }
  // 別の場面の画像を、この場面の候補に入れる（2026-12-09 さゆみさん「16で作った画像を35で使いたい」）。
  // 直前の場面から順に、候補がある場面を選べるようにする。並びは一覧と同じ（採用中が左・残りは新しい順）。
  function openReuse(no) {
    const scenes = data.rows.filter(row => String(row.no) !== no && sceneCandidates(String(row.no)).length);
    if (!scenes.length) { Studio.notice('ほかの場面に使える画像がありません。', true); operation = null; return false; }
    const before = scenes.filter(row => Number(row.no) < Number(no));
    $('reuse-scene').innerHTML = scenes.map(row => '<option value="' + esc(String(row.no)) + '">' +
      esc('No.' + String(row.no).padStart(3,'0') + ' · ' + String(row.sentence || '').slice(0, 28)) + '</option>').join('');
    $('reuse-scene').value = String((before.at(-1) || scenes[0]).no);
    drawReuseOptions();
    return true;
  }
  function drawReuseOptions() {
    if (!operation || operation.kind !== 'reuse') return;
    const sourceNo = $('reuse-scene').value, ids = MaterialView.selectedIds(data.library, sourceNo);
    const list = MaterialView.displayOrder(sceneCandidates(sourceNo), ids);
    operation.source_no = sourceNo;
    if (!list.some(c => c.id === operation.candidate_id)) operation.candidate_id = list[0]?.id || '';
    $('reuse-options').innerHTML = list.map(c => {
      const position = ids.indexOf(c.id), checked = c.id === operation.candidate_id;
      return '<button type="button" class="reuse-option" role="radio" aria-checked="' + checked + '" data-id="' + esc(c.id) + '">' +
        '<img data-card-src="' + cardSrc(c) + '" alt=""><span>' + esc(position >= 0 ? '採用中 ' + MaterialView.imageNumber(sourceNo, position) : c.label) + '</span></button>';
    }).join('');
    loadCards($('reuse-options'));
    $('variant-submit').disabled = busy || !operation.candidate_id;
  }
  $('reuse-scene').addEventListener('change', () => { if (operation) operation.candidate_id = ''; drawReuseOptions(); });
  $('reuse-options').addEventListener('click', event => {
    const option = event.target.closest('.reuse-option');
    if (!option || !operation) return;
    operation.candidate_id = option.dataset.id;
    drawReuseOptions();
  });
  $('rows').addEventListener('click', event => {
    const button = event.target.closest('button[data-action]'); if (!button || busy) return;
    const no = button.closest('.scene').dataset.no, action = button.dataset.action;
    const id = button.closest('.candidate')?.dataset.candidate || button.dataset.candidate;
    const candidate = (data.library.candidates[no] || []).find(c => c.id === id);
    if (action === 'retry') retryScene(no);
    else if (action === 'dismiss') closeFailure(no);
    else if (action === 'preview' || action === 'compare' || action === 'comments') {
      openReview(no, candidate?.id, action === 'comments' ? 'comments' : 'compare');
    } else if (action === 'text') openText(no, candidate);
    else if (action === 'cite') citations.open(no, id);
    else if (['generate','edit','flip','upload','photo_edit','reuse'].includes(action)) variant(no, action, candidate);
    else if (action === 'flag') {
      flagNo = no; flagBefore = MaterialWaiting.state(data.library, no);
      $('flag-note').value = data.library.flags[no] || '';
      $('clear-flag').hidden = !data.library.flags[no];
      $('flag-dialog').showModal();
    } else {
      if (id) revealCandidate = {no, id};
      select(no, action, id);
    }
  });
  $('show-hidden-candidates').addEventListener('change', () => draw());

  function reviewScenes() {
    if (dialogScenes) return dialogScenes;
    // 状態の絞り込みは採用直後に変わるため、閲覧中は章・検索の範囲を順にたどる。
    return data ? data.rows.filter(row => MaterialView.matches(row, data.library, {...currentView(), filter:'all'})) : [];
  }
  $('comment-review-start').addEventListener('click', () => {
    if (!firstCommentRow || busy) return;
    openReview(firstCommentRow.no, '', 'comments');
  });
  function updateReviewNavigation() {
    const rows = reviewScenes(), index = rows.findIndex(row => String(row.no) === reviewNo);
    $('comment-prev-scene').disabled = $('review-prev-scene').disabled = busy || index <= 0;
    $('comment-next-scene').disabled = $('review-next-scene').disabled = busy || index < 0 || index >= rows.length - 1;
    $('comment-position').textContent = $('review-position').textContent = index < 0 ? '' : (index + 1) + ' / ' + rows.length + ' 場面';
  }
  function moveReview(direction) {
    if (busy) return;
    const rows = reviewScenes(), index = rows.findIndex(row => String(row.no) === reviewNo);
    const next = index >= 0 && rows[index + direction];
    if (next) openReview(next.no);
  }
  $('review-prev-scene').addEventListener('click', () => moveReview(-1));
  $('review-next-scene').addEventListener('click', () => moveReview(1));
  $('comment-prev-scene').addEventListener('click', () => moveReview(-1));
  $('comment-next-scene').addEventListener('click', () => moveReview(1));
  // 拡大画面は ← → キーでも前後の場面へ（2026-12-09・図解スタジオと同じ）。文字を書く欄では使わない。
  // 開くと「採用する候補」の選択欄にカーソルが入るので、そこでも ← → は場面の移動（↑↓ は候補の切り替えのまま）。
  // 作り直しなどのボタンは、押すと押せなくなってカーソルが拡大画面の外へ外れるので、画面全体で受ける（2026-12-24）。上に別の窓がある間は動かさない。
  document.addEventListener('keydown', event => {
    const dialog = $('preview-dialog'), step = {ArrowLeft:-1, ArrowRight:1}[event.key];
    if (!step || !dialog.open || event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.target.closest?.('input, textarea, [contenteditable="true"], #region-overlay') || document.querySelector('dialog[open]:not(#preview-dialog)')) return;
    const button = $((dialog.dataset.mode === 'comments' ? 'comment-' : 'review-') + (step < 0 ? 'prev' : 'next') + '-scene');
    if (button.disabled) return;
    event.preventDefault();
    moveReview(step);
  });
  function showCommentScript(show) {
    $('comment-script-toggle').setAttribute('aria-expanded', String(show));
    $('comment-script').hidden = !show;
  }
  $('comment-script-toggle').addEventListener('click', () => showCommentScript($('comment-script').hidden));
  function showReviewNote(input, key) {
    if (document.activeElement === input && input.dataset.noteFor === key) return;
    if (input.dataset.noteFor && input.dataset.noteFor !== key) {
      const box = input.closest('.note-field');
      clearTimeout(box.noteStatusTimer);
      box.dataset.state = noteTrouble.get(key) || '';
      box.querySelector('.note-state').textContent = noteStates[noteTrouble.get(key)] || '';
    }
    input.dataset.noteFor = key;
    input.dataset.no = reviewNo;
    input.dataset.base = storedNote(reviewNo, key);
    input.value = noteValue(reviewNo, key);
  }
  function reviewButtons() {
    const image = $('preview-image');
    const ready = reviewCandidate && image.complete && image.naturalWidth > 0 && !image.hidden;
    const locked = busy || advancing || !ready;
    $('review-adopt').disabled = $('review-adopt-next').disabled = locked;
    sequenceTools?.querySelectorAll('[data-action="append"]').forEach(button => { button.disabled = locked; });
  }
  function loadReviewImage(url) {
    const image = $('preview-image');
    $('review-retry').hidden = true;
    image.hidden = false;
    image.dataset.requested = url;
    if (url) image.src = url;
    else image.removeAttribute('src');
    reviewButtons();
  }
  for (const type of ['load', 'error']) $('preview-image').addEventListener(type, () => {
    const image = $('preview-image');
    if (!image.dataset.requested || !image.complete) return;
    image.hidden = !image.naturalWidth;
    $('review-retry').hidden = !image.hidden;
    reviewButtons();
  });
  $('review-retry').addEventListener('click', () => loadReviewImage($('preview-image').dataset.requested));
  function renderReview() {
    if (composingNote) { redrawAfterComposition = true; return; }
    const row = data.rows.find(row => String(row.no) === reviewNo);
    if (!row) return;
    const candidates = reviewCandidates(reviewNo), chosen = data.library.selections[reviewNo];
    const ids = MaterialView.selectedIds(data.library, reviewNo);
    if (!candidates.some(c => c.id === reviewCandidate)) reviewCandidate = candidates.find(c => c.id === chosen)?.id ||
      candidates.filter(c => c.request_id).at(-1)?.id || candidates[0]?.id || '';  // 採用がまだなら、直した最新の案から（一覧の左端と同じ。request_id は、後から足した案だけにある）
    if (!candidates.some(c => c.id === reviewReference) || reviewReference === reviewCandidate) {
      const current = candidates.find(c => c.id === reviewCandidate);
      const original = current?.photo_edit && candidates.find(c => c.id === current.parent_id);
      reviewReference = original?.id || candidates.find(c => c.id !== reviewCandidate)?.id || '';
    }
    const first = data.library.table_start || 1;
    $('review-location').textContent = '場面 ' + String(row.no).padStart(3,'0') + (first > 1 ? '（表の番号 ' + (Number(row.no) + first - 1) + '）' : '') + ' · ' + (row.chapter_title || '章 ' + (row.chapter_index ?? 1));
    const reading = $('preview-dialog').dataset.mode === 'comments';
    $('review-sentence').hidden = reading;
    $('review-sentence').textContent = row.sentence;
    $('comment-script').textContent = reading ? row.sentence : '';
    $('comment-script-toggle').hidden = !reading || !row.sentence;
    if ($('comment-script-toggle').hidden) showCommentScript(false);
    $('review-candidate-label').classList.toggle('sr-only', reading);
    $('review-candidate-id').hidden = reading && candidates.length < 2;
    $('review-flag').hidden = !data.library.flags[reviewNo];
    $('review-flag').textContent = '要修正：' + (data.library.flags[reviewNo] || '') + '（採用後もメモは残ります）';
    const options = candidates.map((c,i) => '<option value="' + esc(c.id) + '">候補 ' + (i + 1) + (reading && c.label === '最初の候補' ? '' : ' · ' + esc(c.label)) + (ids.includes(c.id) ? ' · 採用中' + (sequenceTools ? ' ' + esc(MaterialView.imageNumber(reviewNo, ids.indexOf(c.id))) : '') : '') + (data.library.hidden_candidates?.[c.id] ? ' · 非表示' : '') + '</option>').join('');
    $('review-candidate-id').innerHTML = $('review-reference-id').innerHTML = options;
    $('review-candidate-id').value = reviewCandidate; $('review-reference-id').value = reviewReference;
    const focused = candidates.find(c => c.id === reviewCandidate), reference = candidates.find(c => c.id === reviewReference);
    const webSource = $('review-web-source');
    if (webSource) {
      const url = focused?.web_source_url || '';
      webSource.hidden = !/^https?:\/\//i.test(url);
      webSource.href = webSource.hidden ? '#' : url;
      webSource.textContent = '出典・利用条件を確認 ↗';
    }
    const isHidden = !!data.library.hidden_candidates?.[focused?.id];
    const adopted = ids.includes(focused?.id);
    $('review-notes').textContent = candidateNotes(focused);  // 採用を決める画面にも、断り書き（載せなかった地名など）を出す
    $('review-notes').hidden = reading || !$('review-notes').textContent;
    if (sequenceTools) {
      sequenceTools.innerHTML = sequenceButtons(ids, focused?.id, true);
      sequenceTools.hidden = reading || isHidden || !sequenceTools.childElementCount;
    }
    if (imageActions) {
      imageActions.hidden = reading || !focused || isHidden;
      const type = focused?.route || row.route;
      imageActions.querySelectorAll('[data-type]').forEach(button => {
        button.hidden = !row.sentence || (button.dataset.type === type && !['diagram','web_photo'].includes(type)) ||
          (button.dataset.type === 'realphoto' && (data.context?.generation_settings?.allow_ai_realphoto ?? data.context?.profile?.allow_ai_realphoto) === false);
      });
      imageActions.querySelectorAll('[data-type="diagram"] span').forEach(span => { span.textContent = type === 'diagram' ? '図解（再生成）' : '図解'; });
      const better = type === 'map' && row.map_alt || '';  // 地図が合わない時の代わりの種類（要所を選んだ時の判断）
      imageActions.querySelectorAll('[data-type]').forEach(button => {
        const name = button.querySelector('span'), picked = button.dataset.type === better;
        name.textContent = name.textContent.replace('（おすすめ）', '') + (picked ? '（おすすめ）' : '');
        button.classList.toggle('recommended', picked);
      });
      updateOperations();
    }
    const url = focused ? src(focused) : '';
    if (url !== $('preview-image').dataset.requested) loadReviewImage(url);
    else reviewButtons();
    // 見ている1枚だけを保存（2026-12-09・図解スタジオの「この画像をダウンロード」）。名前は場面の番号と候補の番号。
    const save = $('review-download');
    save.hidden = !focused;
    if (focused) {
      const ext = (String(focused.filename || '').match(/\.[a-z0-9]+$/i) || ['.png'])[0].toLowerCase();
      save.href = src(focused);
      save.download = '場面' + String(row.no).padStart(3,'0') + '_候補' + (candidates.indexOf(focused) + 1) + ext;
    }
    const showReference = !!reference && $('preview-dialog').dataset.mode !== 'comments';
    if (showReference) $('review-reference-image').src = src(reference); else $('review-reference-image').removeAttribute('src');
    $('review-reference').hidden = !showReference;
    $('review-grid').classList.toggle('single', !reference);
    $('review-grid').hidden = !focused; $('review-no-candidate').hidden = !!focused;
    // 候補を足す（全チャンネル）。別の場面の画像は、ほかの場面に候補があるときだけ。
    sceneTools.hidden = reading;
    const toolsHome = focused ? $('review-sequence').parentElement : $('review-no-candidate');
    if (sceneTools.parentElement !== toolsHome) { if (focused) $('review-sequence').before(sceneTools); else toolsHome.append(sceneTools); }
    const otherImages = data.rows.some(r => String(r.no) !== reviewNo && sceneCandidates(String(r.no)).length);
    sceneTools.querySelectorAll('[data-variant="reuse"]').forEach(button => { button.hidden = !otherImages; });
    if (drawnFromData(row)) sceneTools.querySelector('[data-variant="generate"] small').textContent = '画像代なし';
    else if (window.materialByZukai) sceneTools.querySelector('[data-variant="generate"] small').textContent = '画像1枚分〜';
    const sceneOp = sceneOperation(reviewNo);
    sceneTools.querySelectorAll('button').forEach(button => { button.disabled = busy || (!!sceneOp && sceneOp.state !== 'failed'); });
    $('review-adopt').hidden = $('review-adopt-next').hidden = !focused || isHidden;
    $('review-visibility').hidden = !focused || !!commentFocus;
    if (regionEditor) {
      $('review-mark').hidden = !focused || isHidden;
      const op = sceneOperation(reviewNo);
      $('review-mark').disabled = busy || (!!op && op.state !== 'failed');
    }
    $('review-visibility').textContent = isHidden ? '候補に戻す' : '候補から非表示';
    $('review-visibility').dataset.visibilityLocked = String(!focused || adopted);
    $('review-visibility').disabled = busy || !focused || adopted;
    $('review-visibility').title = adopted ? '採用を解除してから非表示にできます' : '';
    $('review-show-hidden').hidden = !!focused || !MaterialView.candidates(data.library, reviewNo, true).length;
    const noteInputEl = $('review-note-input');
    noteInputEl.placeholder = ids.length || reading ? notePlaceholder(ids.indexOf(focused?.id)) : 'この候補を採用する場合の編集指示・出典URL';
    $('review-note-box').hidden = !focused || isHidden;
    $('review-cite').hidden = !citations || reading || !adopted || display(row) !== 'image';
    if (focused) showReviewNote(noteInputEl, focused.id);
    const sceneDirections = $('review-scene-directions');
    sceneDirections.hidden = reading || (display(row) === 'image' && ids.length > 0);
    if (!sceneDirections.hidden) {
      const input = $('review-scene-input');
      input.placeholder = sceneNoteExample;
      showReviewNote(input, sceneNoteKey(reviewNo));
      // 既存の編集指示と、候補の無い場面を隠さない。同じ場面の更新では開閉状態を保つ。
      if (sceneDirections.dataset.scene !== reviewNo || !focused || input.value.trim()) {
        sceneDirections.open = !focused || !!input.value.trim() || display(row) === 'none';
        sceneDirections.dataset.scene = reviewNo;
      }
      $('review-scene-none').hidden = display(row) === 'none';
    }
    $('review-chosen').textContent = isHidden ?'非表示の候補 · 候補に戻すと採用できます' : adopted ? '✓ 採用中の画像' +
      (sequenceTools ? ' · ' + MaterialView.imageNumber(reviewNo, ids.indexOf(focused.id)) + '（' + (ids.indexOf(focused.id) + 1) + '枚目）' : '') :
      $('preview-dialog').dataset.mode === 'comments' ? '未採用の候補' : '';
    fillReview($('review-check'), focused, reviewNo);
    comments.selectImage(reviewNo, reviewCandidate);
    $('hidden-thread-note').hidden = !reading || !commentFocus || !isHidden || adopted;
    if (reading && commentFocus) {
      $('review-location').textContent += ' · 候補 ' + commentFocus.index;
      $('review-title').textContent = isHidden && !adopted ? '非表示の画像' :
        adopted ? '採用中の画像' : '候補に戻った画像';
    }
    const next = nextReview();
    $('review-skip').hidden = !next;
    $('review-skip').textContent = batchReview || !reviewStatus && ['all','pending'].includes(filter) ?
      '今回は選ばず、次の未採用へ' : '今回は選ばず、次の場面へ';
    $('review-more').hidden = !focused && !next;
    $('review-adopt-next').textContent = next ? '採用して次へ →' : '採用して一覧へ戻る';
    $('review-adopt').textContent = adopted ? '採用中の候補を保存' : '採用してこの場面にとどまる';
    if (sequenceTools && ids.length) {
      const verb = adopted ? '' : '1枚目と入れ替えて';
      $('review-adopt-next').textContent = verb + (next ? '次へ →' : '一覧へ戻る');
      $('review-adopt').textContent = adopted ? 'この場面にとどまる' : '1枚目と入れ替える';
    }
    updateReviewNavigation();
  }
  function openReview(no, candidate, mode = $('preview-dialog').open ? $('preview-dialog').dataset.mode : 'compare', scenes = null, fromList = false) {
    const dialog = $('preview-dialog'), opening = !dialog.open;
    if (opening) {
      afterReview = null;
      reviewTrigger = document.activeElement;
      // Keep arrow navigation stable when adoption or a reply removes the scene from the filtered list.
      const view = currentView();
      batchReview = !!scenes;
      // 一覧上部の「順に確認」は絞り込みを保つ。個別の「大きく比較」からは前後の文脈にも移動できる。
      dialogScenes = scenes || (mode === 'comments' || reviewStatus || fromList && filter !== 'all' ? data.rows.filter(row =>
        (mode !== 'comments' || sceneCandidates(row.no).length) && MaterialView.matches(row, data.library, view)) : null);
    }
    dialog.dataset.mode = mode;
    if (opening) showCommentScript(false);
    $('review-title').textContent = mode === 'comments' ? '画像のコメント' : '候補を比較・採用';
    $('review-candidate-label').textContent = mode === 'comments' ? '確認する画像' : '採用する候補';
    reviewNo = String(no); reviewCandidate = candidate || ''; reviewReference = '';
    if (mode === 'comments' && !reviewCandidate) {
      const candidates = sceneCandidates(reviewNo);
      const unresolved = filter === 'comments' && candidates.find(c => comments.hasOpen(c.id));
      reviewCandidate = unresolved?.id || data.library.selections[reviewNo] || candidates.at(-1)?.id || '';
    }
    $('review-status').textContent = '';
    $('review-more').open = false;
    renderReview();
    if (opening) dialog.showModal();
    dialog.scrollTop = $('review-body').scrollTop = 0;
    if (mode === 'compare' || opening) $(mode === 'comments' ? 'review-title' : 'review-candidate-id').focus({preventScroll:true});
  }
  function reviewNext() {
    if (!data || busy || !reviewTarget) return;
    const {row, kind} = reviewTarget;
    openReview(row.no, '', kind === 'comments' && sceneCandidates(row.no).length ? 'comments' : 'compare', null, true);
  }
  $('review-next').addEventListener('click', reviewNext);
  $('review-scene-none').addEventListener('click', () => select(reviewNo, 'none'));
  $('review-cite').addEventListener('click', () => citations.open(reviewNo, reviewCandidate));
  $('review-scene-cite').addEventListener('click', () => citations.open(reviewNo));
  $('review-candidate-id').addEventListener('change', event => { reviewCandidate = event.target.value; renderReview(); });
  sequenceTools?.addEventListener('click', async event => {
    const button = event.target.closest('button[data-action]');
    if (!button || button.disabled || busy || !reviewCandidate) return;
    if (await select(reviewNo, button.dataset.action, reviewCandidate) === true) $('review-status').textContent = '使う画像と順番を保存しました。';
  });
  imageActions?.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || button.disabled || busy) return;
    const current = sceneOperation(reviewNo);
    if (current && current.state !== 'failed') return;
    const candidate = sceneCandidates(reviewNo).find(c => c.id === reviewCandidate);
    if (!candidate || data.library.hidden_candidates?.[candidate.id]) return;
    if (button.dataset.edit === 'text') { openText(reviewNo, candidate); return; }
    if (button.dataset.edit === 'instruct') { variant(reviewNo, 'edit', candidate); return; }
    const kind = button.dataset.type ? 'generate' : button.dataset.edit === 'flip' ? 'flip' : 'edit';
    quick(reviewNo, kind, candidate, {target_type:button.dataset.type, preset:kind === 'edit' ? button.dataset.edit : ''});
  });
  const reviewAgain = $('review-again');
  reviewAgain.addEventListener('click', event => {
    const button = event.target.closest('button[data-action]');
    if (!button || busy) return;
    if (button.dataset.action === 'retry') retryScene(reviewNo); else closeFailure(reviewNo);
  });
  sceneTools.addEventListener('click', event => {
    const button = event.target.closest('button[data-variant]');
    if (!button || button.disabled || busy) return;
    variant(reviewNo, button.dataset.variant);
  });
  $('review-mark')?.addEventListener('click', () => {
    const candidate = sceneCandidates(reviewNo).find(c => c.id === reviewCandidate);
    if (!busy && candidate) variant(reviewNo, 'edit', candidate, true);
  });
  $('review-use-reference').addEventListener('click', () => {
    if (busy || !reviewReference) return;
    [reviewCandidate, reviewReference] = [reviewReference, reviewCandidate];
    renderReview();
    $('review-status').textContent = '採用する候補を切り替えました。下のボタンで確定します。';
    $('review-adopt-next').focus({preventScroll:true});
  });
  $('review-reference-id').addEventListener('change', event => { reviewReference = event.target.value; renderReview(); });
  $('review-skip').addEventListener('click', () => {
    if (busy) return;
    const next = nextReview();
    if (next) openReview(next.no);
  });
  // 一覧へ戻った瞬間、同じ場所の連打が背後の候補や保存ボタンに届くのを防ぐ。
  // キーボード、別の位置の操作、時間が経ってからのクリックは通す。
  function guardReturnClick(event) {
    if (!event?.detail) return;
    const types = ['pointerdown', 'mousedown', 'click', 'dblclick'];
    const clear = () => { for (const type of types) document.removeEventListener(type, stop, true); };
    const stop = e => {
      if (e.button !== 0 || (e.type === 'click' && !e.detail) || e.timeStamp - event.timeStamp > 400 ||
          Math.hypot(e.clientX - event.clientX, e.clientY - event.clientY) > 24) return clear();
      e.preventDefault();
      e.stopImmediatePropagation();
    };
    for (const type of types) document.addEventListener(type, stop, true);
    setTimeout(clear, 400);
  }

  async function adoptReview(advance, event) {
    if (busy || advancing || !reviewCandidate || $('review-adopt-next').disabled) return;
    $('review-status').textContent = '採用を保存しています…';
    // 保存待ちがある場面は、画面では採用中に見えても、つながると変わる。省かずに、最後に選んだ物として待ちに入れる
    const alreadyAdopted = sequenceTools && !waitingChanges().some(change => change.no === String(reviewNo)) && MaterialView.selectedIds(data.library, reviewNo).includes(reviewCandidate);
    const scene = reviewNo, candidate = reviewCandidate;
    const saved = alreadyAdopted || await select(scene, 'select', candidate);
    if (!saved || !$('preview-dialog').open || reviewNo !== scene || reviewCandidate !== candidate) return;
    const message = saved === 'waiting' ? '採用は保存待ちです。つながりしだい自動で保存します。' : '採用を保存しました。';
    $('review-status').textContent = message;
    $('review-more').open = false;
    if (advance) {
      const next = nextReview();
      if (next) {
        // ダブルクリック・連続タップの2回目で、次の場面を見ずに採用しない。
        advancing = true;
        setTimeout(() => { advancing = false; reviewButtons(); }, 400);
        openReview(next.no);
        if (saved === 'waiting') $('review-status').textContent = '前の場面の' + message;
      } else {
        // 自動ダウンロードはしない。保存待ちや要修正の場面が残っていない場合だけ保存ボタンへ。
        if (saved === true && !keptChanges.all().length && !noteTrouble.size && !noteDrafts.size) {
          if (data.status === 'completed' && data.rows.length && !MaterialView.remaining(data.rows, data.library).length) {
            afterReview = $('download');
          } else if (!$('clear-view').hidden && (!reviewTarget || reviewTarget.kind === 'all')) {
            afterReview = $('clear-view');
          } else if (reviewTarget?.kind === 'issue') afterReview = $('review-next');
        }
        guardReturnClick(event);
        $('preview-dialog').close();
        Studio.notice(saved === 'waiting' ? message : afterReview === $('download') ? '選定完了' : 'この範囲の確認を終えました。');
      }
    }
  }
  $('review-adopt').addEventListener('click', () => adoptReview(false));
  $('review-adopt-next').addEventListener('click', event => event?.detail > 1 ? undefined : adoptReview(true, event));
  $('review-visibility').addEventListener('click', async () => {
    if (busy || !reviewCandidate) return;
    const action = data.library.hidden_candidates?.[reviewCandidate] ? 'restore' : 'hide';
    if (await select(reviewNo, action, reviewCandidate) === true) {
      $('review-status').textContent = action === 'hide' ? '候補から非表示にしました。画像とコメントは残っています。' : '候補に戻しました。';
      ($('review-visibility').hidden ? $('review-show-hidden') : $('review-visibility')).focus({preventScroll:true});
    }
  });
  $('review-show-hidden').addEventListener('click', () => { $('show-hidden-candidates').checked = true; draw(); });
  $('review-add').addEventListener('click', () => {
    $('preview-dialog').close();
    if (layout === 'grid') document.querySelector('[data-layout="list"]').click();  // グリッドには候補を足す札が無い
    const scene = [...document.querySelectorAll('.scene')].find(el => el.dataset.no === reviewNo);
    scene?.scrollIntoView({block:'center',behavior:'instant'});
    scene?.querySelector('[data-action="generate"]')?.focus({preventScroll:true});
  });
  const reviewDialog = $('preview-dialog');
  let pressedBackdrop = false;
  function onCompareBackdrop(event) {
    if (reviewDialog.dataset.mode !== 'compare' || event.target !== reviewDialog) return false;
    // The backdrop and the white padding both dispatch events to the dialog.
    const {left, right, top, bottom} = reviewDialog.getBoundingClientRect();
    return event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom;
  }
  reviewDialog.addEventListener('pointerdown', event => {
    pressedBackdrop = event.isPrimary && event.button === 0 && onCompareBackdrop(event);
  });
  reviewDialog.addEventListener('pointercancel', () => { pressedBackdrop = false; });
  reviewDialog.addEventListener('click', event => {
    const dismiss = pressedBackdrop && onCompareBackdrop(event);
    pressedBackdrop = false;
    if (dismiss) reviewDialog.close();
  });
  reviewDialog.addEventListener('close', () => {
    const fromHidden = commentFocus;
    commentFocus = null;
    pressedBackdrop = false;
    dialogScenes = null;
    batchReview = false;
    if (afterReview) {
      const target = afterReview;
      afterReview = null;
      if (!target.hidden && !target.disabled) {
        target.focus({preventScroll:true});
        target.scrollIntoView({block:'center', behavior:'instant'});
        return;
      }
    }
    if (fromHidden) {
      const buttons = [...choices.querySelectorAll('button')];
      const focus = buttons.find(button => button.dataset.targetCandidate === fromHidden.id) || buttons[0];
      const fallback = $('comment-review-start').disabled ? document.querySelector('[data-filter="comments"]') : $('comment-review-start');
      (focus || ($('hidden-feedback').hidden ? fallback : hiddenLink)).focus({preventScroll:true});
      return;
    }
    const scene = [...document.querySelectorAll('.scene')].find(el => el.dataset.no === reviewNo);
    const trigger = reviewDialog.dataset.mode === 'comments' && reviewTrigger?.isConnected && reviewTrigger;
    (trigger || scene || $('review-next')).focus({preventScroll:true});
    // 拡大画面で前後の場面へ移った後も、閉じた時に一覧のその場面が見えるようにする
    if (!trigger && scene) scene.scrollIntoView({block:'nearest', behavior:'instant'});
  });
  $('variant-form').addEventListener('submit', async event => {
    event.preventDefault(); if (busy || !operation) return;
    const submitted = {...operation};
    const current = sceneOperation(submitted.no);
    if (current && current.state !== 'failed') return;
    const body = new FormData();
    if (submitted.kind === 'edit' && regionEditor && !regionEditor.append(body)) return;
    Object.entries({...submitted, revision:data.library.revision}).forEach(([key, value]) => body.append(key, value));
    if (!$('instruction').hidden) body.append('instruction', $('instruction').value);
    body.append('count', $('variant-count').value);
    if ($('suasi-pose') && !$('pose-field').hidden) body.append('suasi_pose', $('suasi-pose').value);
    if (photo && !photo.append(body)) return;
    if (submitted.kind === 'edit' && !$('edit-first-field').hidden && $('edit-first').checked &&
        !['edit_scope','combine_no','combine_image'].some(name => body.has(name))) body.append('edit_base', 'first');
    drafts.drop(draftKey(submitted.no, submitted.kind, submitted.candidate_id));
    $('variant-dialog').close(); operation = null;
    const slow = ['generate','edit','photo_edit'].includes(submitted.kind);
    if (slow) {
      // Only this scene's generation controls wait. Adoption and other scenes
      // remain available, and the server keeps its existing resource limits.
      // 拡大画面から頼んだときは、できた候補を拡大画面に出し、元の候補を比較側へ回す（ロシアの直すボタンと同じ）
      queueCandidate(submitted, body, $('preview-dialog').open && reviewNo === String(submitted.no) ? reviewCandidate : '');
      return;
    }
    setBusy(true);
    $('operation-state').hidden = false; $('operation-state').textContent = '候補を作成しています。このままお待ちください。';
    // 生成・手直しは時間がかかるので「受け付け → 問い合わせ」で待つ（左右反転・取り込みはすぐ終わるので今までどおり）
    try {
      applyPayload(await Studio.api(base + '/variant', {method:'POST', body}));
      const added = (data.library.candidates[String(submitted.no)] || []).find(c => c.request_id === submitted.request_id);
      if (added && $('preview-dialog').open && reviewNo === String(submitted.no)) {
        if (reviewCandidate && reviewCandidate !== added.id) reviewReference = reviewCandidate;
        reviewCandidate = added.id; renderReview();
      }
      Studio.notice(submitted.kind === 'reuse' ? '場面' + submitted.source_no + 'の画像を候補に入れました。採用するか、2枚目として追加できます。' : '候補を追加しました。比べてから採用できます。'); }
    catch (error) { Studio.notice(error.message, true); }
    finally { setBusy(false); await refresh(); }
  });
  document.querySelectorAll('[data-close]').forEach(button => button.addEventListener('click', () => $(button.dataset.close).close()));
  // 送らずに閉じた時は、書きかけの指示を覚えておく（送った時は operation が空になっている）
  function keepInstruction() {
    if (operation && !$('instruction').hidden) keepDraft(draftKey(operation.no, operation.kind, operation.candidate_id), $('instruction').value);
  }
  $('variant-dialog').addEventListener('close', () => { if (!$('variant-dialog').open) keepInstruction(); });

  // ---- 絵がまだ無い場面を、選んでまとめて作る（2026-12-23） ----
  // 以前は、最初に絵が無かった場面（ある回では241場面中102）を1つずつ開いて頼み、1枚ごとに1分ほど待っていた。
  // 2場面ずつ順番に頼む（サーバーの枠4つのうち2つまで。ほかの人の手直しを待たせない）。採用は人が決める。
  const batchKey = 'material.batch.v1.' + window.materialJobId;
  const BATCH_MAX = 40, BATCH_PARALLEL = 2;
  const batch = {picked:new Set(), queue:[], running:new Set(), done:[], failed:[], type:'', state:'idle', why:'', stopped:false, timer:0};
  try {
    const saved = JSON.parse(localStorage.getItem(batchKey) || 'null');
    if (saved?.queue?.length || saved?.done?.length) {
      Object.assign(batch, {queue:saved.queue.map(String), done:saved.done.map(String), failed:(saved.failed || []).map(String), type:saved.type || '',
        state:saved.queue.length ? 'paused' : 'finished'});
    }
  } catch (_) { /* Optional storage. */ }
  function saveBatch() {
    const {queue, running, done, failed, type, state} = batch;
    try {
      if (state === 'idle') localStorage.removeItem(batchKey);
      else localStorage.setItem(batchKey, JSON.stringify({queue, done:[...done, ...running], failed, type}));
    } catch (_) { /* Optional storage. */ }
  }
  // 途中で止まった回（resumable）の残りは「残りの生成を再開」で作る。ここで作ると、再開した時に同じ場面をもう一度描く
  const settled = () => ['completed','error','failed','cancelled','interrupted'].includes(data?.status) && !data.resumable;
  const canBatch = row => settled() && MaterialView.noImage(row, data.library) && !!String(row.sentence || '').trim();
  function batchPick(row, lib) {
    const no = String(row.no);
    if (filter !== 'empty' || batch.state === 'running' || !canBatch(row)) return '';
    return '<label class="batch-pick"><input type="checkbox" data-batch="' + esc(no) + '"' + (batch.picked.has(no) ? ' checked' : '') + '>まとめて作る</label>';
  }
  function drawBatch() {
    if (!data) return;
    const {queue, running, done, failed, state} = batch, left = queue.length;
    const show = {running:state === 'running', paused:state === 'paused', finished:state === 'finished', picking:state === 'idle' && filter === 'empty'};
    $('batch-bar').hidden = !Object.values(show).some(Boolean);
    if ($('batch-bar').hidden) return;
    for (const no of [...batch.picked]) {
      const row = reviewRow(no);
      if (!row || !canBatch(row)) batch.picked.delete(no);
    }
    const picked = batch.picked.size, total = done.length + failed.length + running.size + left;
    $('batch-state').textContent = show.running ? total + '場面のうち ' + done.length + '場面できました（作成中 ' + running.size + '・残り ' + left + '）。この画面は開いたままにしてください。' :
      show.paused ? (batch.why || 'まとめて作る途中で止まっています。') + '残り ' + left + '場面。' :
      show.finished ? done.length + '場面できました。' + (failed.length ? '作れなかった場面：' + failed.join('・') + '（理由は各場面に出ています）。' : '') :
      data.resumable ? 'この回は途中で止まっています。残りの場面は「残りの生成を再開」で作れます。' :
      !settled() ? '最初の生成が終わると、絵がまだ無い場面をまとめて作れます。' :
      picked ? picked + '場面を選びました。' : '絵が要る場面にチェックを入れると、まとめて作れます。';
    $('batch-picking').hidden = !show.picking || !settled();
    $('batch-resume').hidden = !show.picking || !data.resumable;
    $('batch-start').disabled = !picked || busy;
    $('batch-continue').hidden = !show.paused;
    $('batch-stop').hidden = !show.running && !show.paused;
    $('batch-review').hidden = !(show.finished || show.paused) || !done.length;
    $('batch-close').hidden = !show.finished;
  }
  // 「場面に合わせる」：最初に決めた種類がある場面はそのまま。無い場面（「素材なし」だった場面）は、この回で一番多い種類にする
  // 図解スタジオと同じ作り方の回は、グラフと地図も、その種類のまま描ける
  const imageTypes = ['diagram','illustration','realphoto', ...(window.materialByZukai ? ['chart','map'] : [])];
  function commonType() {
    const allowed = [...$('batch-type').options || []].map(option => option.value);
    const count = type => data.rows.filter(row => row.route === type).length;
    return imageTypes.filter(type => allowed.includes(type)).sort((a, b) => count(b) - count(a))[0] || 'diagram';
  }
  // 1場面が終わるたびに呼ぶ。止まっている間・枠がいっぱいの間は何もしない
  function pauseBatch(why, soon = false) {
    batch.state = 'paused'; batch.why = why + (soon ? '1分後に自動で続けます。' : '');
    clearTimeout(batch.timer);
    if (soon) batch.timer = setTimeout(continueBatch, 60000);
  }
  function pumpBatch() {
    if (batch.state === 'running' && batch.queue.length && !settled()) {
      pauseBatch(data.resumable ? 'この回は途中で止まっています。残りの場面は「残りの生成を再開」で作れます。' : '最初の生成が動いているため、止めました。終わってから続けられます。');
    }
    while (batch.state === 'running' && batch.running.size < BATCH_PARALLEL && batch.queue.length) {
      const no = batch.queue.shift(), row = reviewRow(no), current = sceneOperation(no);
      if (!row || !canBatch(row) || current && current.state !== 'failed') continue;  // もう絵がある・作成中
      batch.running.add(no);
      const submitted = {kind:'generate', no, candidate_id:'', count:'1', revision:data.library.revision, request_id:crypto.randomUUID().replaceAll('-','')};
      const body = new FormData();
      Object.entries(submitted).forEach(([key, value]) => body.append(key, value));
      const type = batch.type || (imageTypes.includes(row.route) ? '' : commonType());
      if (type) body.append('target_type', type);
      queueCandidate(submitted, body, '', true).then(op => {
        batch.running.delete(no);
        const unsure = op.state === 'uncertain';
        if (op.state !== 'failed' && !unsure) batch.done.push(no);
        else if ((unsure || [429, 503, 507].includes(op.http)) && !batch.stopped) {
          // 混み合い・入れ替え・通信切れ・空き容量。続けて頼んでも通らないので、残りを止める
          if (unsure) batch.failed.push(no); else { batch.queue.unshift(no); pending.delete(op.request_id); }
          pauseBatch(op.error, [429, 503].includes(op.http));
        } else batch.failed.push(no);  // 「残りをやめる」の後は、列に戻さない
        // 最後の1場面が通信切れで終わった時も、残りが無ければ終わりにする（「残り0場面」で止まり、「続きを作る」が効かなかった）
        if (['running','paused'].includes(batch.state) && !batch.queue.length && !batch.running.size) finishBatch();
        saveBatch(); drawBatch(); pumpBatch();
      });
    }
    if (batch.state === 'running' && !batch.queue.length && !batch.running.size) finishBatch();
    saveBatch(); drawBatch();
  }
  function finishBatch() {
    clearTimeout(batch.timer);
    batch.state = 'finished';
    Studio.notice('まとめて作る：' + batch.done.length + '場面できました。' + (batch.failed.length ? '作れなかった場面が ' + batch.failed.length + ' あります。' : ''));
  }
  async function continueBatch() {
    clearTimeout(batch.timer);
    if (batch.state === 'paused' && !batch.queue.length && !batch.running.size) { finishBatch(); saveBatch(); drawBatch(); }
    if (batch.state !== 'paused' || !batch.queue.length) return;
    // 開いたままの古い画面から始めても、ほかの人がもう作った場面は描かないように、始める直前に最新を読む
    try { applyPayload(await readLatest(), true); }
    catch (error) {
      if (batch.state === 'paused') { pauseBatch(error.message, Studio.willRecover(error)); drawBatch(); }
      return;
    }
    if (batch.state !== 'paused' || !batch.queue.length) return;  // 読んでいる間に「残りをやめる」を押した
    batch.state = 'running'; batch.why = '';
    pumpBatch(); draw();
  }
  $('rows').addEventListener('change', event => {
    const no = event.target.dataset?.batch;
    if (!no) return;
    if (event.target.checked && batch.picked.size >= BATCH_MAX) {
      event.target.checked = false;
      Studio.notice('1回にまとめて作れるのは' + BATCH_MAX + '場面までです。', true);
    } else if (event.target.checked) batch.picked.add(no); else batch.picked.delete(no);
    drawBatch();
  });
  $('batch-all').addEventListener('click', () => {
    const boxes = [...$('rows').querySelectorAll('[data-batch]')], all = boxes.every(box => batch.picked.has(box.dataset.batch));
    for (const box of boxes) {
      if (all) batch.picked.delete(box.dataset.batch);
      else if (batch.picked.size < BATCH_MAX) batch.picked.add(box.dataset.batch);
      box.checked = batch.picked.has(box.dataset.batch);
    }
    if (!all && boxes.some(box => !box.checked)) Studio.notice('1回にまとめて作れるのは' + BATCH_MAX + '場面までです。先頭から' + BATCH_MAX + '場面を選びました。');
    drawBatch();
  });
  $('batch-start').addEventListener('click', () => {
    const count = batch.picked.size;
    if (!count || busy) return;
    $('batch-confirm').textContent = count + '場面を作る（画像' + count + '枚分）';
    $('batch-minutes').textContent = 'およそ' + Math.max(2, Math.ceil(count / BATCH_PARALLEL * 1.2)) + '分';
    $('batch-dialog').showModal();
  });
  $('batch-confirm').addEventListener('click', () => {
    $('batch-dialog').close();
    if (batch.state !== 'idle' || !batch.picked.size) return;
    const wanted = new Set(batch.picked);
    Object.assign(batch, {queue:data.rows.map(row => String(row.no)).filter(no => wanted.has(no)), done:[], failed:[], type:$('batch-type').value,
      state:'paused', why:'いまの状態を確かめています。', stopped:false});
    batch.picked.clear();
    saveBatch(); drawBatch(); continueBatch();
  });
  $('batch-continue').addEventListener('click', continueBatch);
  function closeBatch() {
    clearTimeout(batch.timer);
    batch.queue = []; batch.stopped = true;
    if (batch.running.size) { batch.state = 'running'; }  // 頼み終えた分は、できあがるまで待つ
    else batch.state = batch.done.length && batch.state !== 'finished' ? 'finished' : 'idle';
    if (batch.state === 'idle') Object.assign(batch, {done:[], failed:[], why:''});
    saveBatch(); draw();
  }
  $('batch-stop').addEventListener('click', closeBatch);
  $('batch-close').addEventListener('click', closeBatch);
  $('batch-review').addEventListener('click', () => {
    if (busy) return;
    const scenes = data.rows.filter(row => batch.done.includes(String(row.no)) && sceneCandidates(String(row.no)).length);
    const first = scenes.find(row => !data.library.selections[String(row.no)]) || scenes[0];
    if (first) openReview(first.no, '', 'compare', scenes); else Studio.notice('できた候補が見つかりません。「素材を読み込む」で確かめてください。', true);
  });
  $('flag-form').addEventListener('submit', event => {
    event.preventDefault(); if (busy || !$('flag-note').value.trim()) return;
    $('flag-dialog').close(); select(flagNo, 'flag', undefined, $('flag-note').value.trim(), undefined, flagBefore);
  });
  $('clear-flag').addEventListener('click', () => { if (!busy) { $('flag-dialog').close(); select(flagNo, 'unflag', undefined, undefined, undefined, flagBefore); } });
  // Drafts only contain committed text. The IME owns its preedit text until compositionend.
  function startComposition(field) {
    composingNote = field;
    const id = field.dataset.noteFor;
    clearTimeout(noteTimers.get(id));
    noteTimers.delete(id);
    if (!noteConflicts.has(id)) markNote(id, '');  // どちらを残すか選ぶまでは、案内を出したままにする
  }
  function noteInput(field) {
    const id = field.dataset.noteFor, no = field.dataset.no;
    // 書き始めた時に欄に出ていた文も一緒に送る（裏で読み直した最新ではない）。その間にほかの人が書き換えていたら、上書きせずに両方を見せる
    if (!noteBase.has(id)) noteBase.set(id, field.dataset.base ?? storedNote(no, id));
    noteDrafts.set(id, field.value); noteScenes.set(id, no);
    updateEditLink();
    for (const other of noteFields(id)) if (other !== field) other.value = field.value;  // 一覧と拡大画面で、文が食い違わないように
    if (keptNotes.get(id)) keepNote(id);  // 保存待ちの間に書き足した分も、端末に残す
    if (noteConflicts.has(id)) { drawUnsaved(); return; }  // どちらを残すか選ぶまでは送らない
    markNote(id, '');
    clearTimeout(noteTimers.get(id));
    noteTimers.set(id, setTimeout(() => saveNote(id), document.activeElement === field ? noteDelay : 0));
  }
  let leaving = false;  // 画面を離れるところ。この後に送った文は、返事を受け取れない
  // まだ保存できていない文を、この端末にも残す（保存済みと同じなら片づける）
  function keepNote(id) {
    const no = noteScenes.get(id), note = noteDrafts.get(id), current = noteConflicts.get(id), sent = noteSent.get(id);
    if (note === undefined || current === undefined && !sent && note.trim() === storedNote(no, id)) keptNotes.drop(id);
    else keptNotes.put({id, no, note, before:noteBase.get(id) || '', sent, current, why:noteReasons.get(id), unsure:leaving && noteTrouble.get(id) !== 'waiting'});
  }
  // もう欄にいないのに残っている、保存済みの文を片づける（描き直しで欄が入れ替わると、離れた知らせが来ない）。
  // 残したままだと、ほかの人が後から書いた文が、この画面にだけ出てこない
  function tidyNotes() {
    const writing = [document.activeElement?.dataset?.noteFor, composingNote?.dataset.noteFor];
    for (const [id, note] of noteDrafts) {
      if (!writing.includes(id) && ![noteTimers, noteWrites, noteSent, noteConflicts].some(busy => busy.has(id)) && note.trim() === noteBase.get(id)?.trim()) forgetNote(id);
    }
  }
  function forgetNote(id) { noteDrafts.delete(id); noteBase.delete(id); noteSent.delete(id); noteTries.delete(id); keptNotes.drop(id); }
  // どちらの文を残すか、本人に選んでもらう（画面の下の「保存できなかった変更」）。選ぶまでは送らない
  function holdNote(id, why, current = storedNote(noteScenes.get(id), id)) {
    clearTimeout(noteTimers.get(id)); noteTimers.delete(id);
    noteConflicts.set(id, current); noteReasons.set(id, why);
    keepNote(id); markNote(id, 'conflict');
  }
  // 前に保存できなかった文の続き（画面を開き直した時）
  function restoreNotes() {
    for (const {id, no, note, before, sent, current, why, unsure, at} of keptNotes.all()) {
      const exists = id === sceneNoteKey(no) ? data.rows.some(row => String(row.no) === no) : (data.library.candidates[no] || []).some(c => c.id === id);
      if (!exists || note.trim() === storedNote(no, id)) { keptNotes.drop(id); continue; }
      noteDrafts.set(id, note); noteScenes.set(id, no); noteBase.set(id, before);
      if (sent) noteSent.set(id, sent);
      if (current !== undefined) holdNote(id, why || REWRITTEN);
      // 離れる時に送った文。届いた後に編集の人が消したのかもしれないので、黙って戻さない
      else if (unsure) holdNote(id, '前に画面を離れる時に送った文です。いまの文と違うので、確かめてください。');
      else if (Date.now() - at > MaterialWaiting.DAY) holdNote(id, '前に書いたまま、保存できていない文です。');
      else saveNote(id);
    }
    if (noteDrafts.size) draw();
  }
  function settleNote(id, action) {
    const current = noteConflicts.get(id), mine = (noteDrafts.get(id) || '').trim();
    const both = mine.includes(current) ? mine : current.includes(mine) ? current : current + '\n' + mine;
    if (action === 'both' && both.length > 2000) { Studio.notice('両方を合わせると2,000字を超えます。どちらかの文を選んでから、足りない分を書き足してください。', true); return; }
    noteConflicts.delete(id); noteReasons.delete(id); noteTries.delete(id); markNote(id, '');
    if (action === 'theirs') forgetNote(id);
    else { noteDrafts.set(id, action === 'both' ? both : mine); noteBase.set(id, current); keepNote(id); }
    draw(); heldChanged();
    if (action !== 'theirs') saveNote(id);
  }
  async function saveNote(id) {
    if (composingNote?.dataset.noteFor === id) return true;
    clearTimeout(noteTimers.get(id)); noteTimers.delete(id);
    if (noteConflicts.has(id)) return false;
    const active = noteWrites.get(id);
    if (active && !await active) return false;
    if (active) return saveNote(id);
    if (!noteDrafts.has(id)) return true;
    const note = noteDrafts.get(id).trim(), stored = storedNote(noteScenes.get(id), id), editing = () => document.activeElement?.dataset?.noteFor === id;
    // 送る物が無い：保存済みの文と同じか、書き始めた時の文のまま（ほかの人が直した文を、古い文で戻さない）
    if (!noteSent.has(id) && (note === stored || note === (noteBase.get(id) ?? stored).trim())) {
      if (editing()) keptNotes.drop(id); else { forgetNote(id); if (note !== stored) draw(); }
      return true;
    }
    markNote(id, 'saving');
    const writing = persistNote(id, note, editing);
    noteWrites.set(id, writing);
    try { return await writing; } finally { noteWrites.delete(id); }
  }
  function noteBody(id, note, before = noteBase.get(id)) {
    const no = noteScenes.get(id);
    const target = id === sceneNoteKey(no) ? {scope:'scene'} : {candidate_id:id};
    return JSON.stringify({no, ...target, note, before:before ?? storedNote(no, id)});
  }
  async function persistNote(id, note, editing) {
    const sent = noteSent.get(id) || [];
    noteSent.set(id, [...sent, note].slice(-5));
    try {
      const next = await Studio.api(base + '/edit-note', {method:'POST', timeout:AUTO_LIMIT, body:noteBody(id, note)});
      const current = noteDrafts.get(id)?.trim() === note;
      noteTrouble.delete(id); noteSent.delete(id); noteTries.delete(id);
      if (!editing() && current) forgetNote(id);
      else { noteBase.set(id, note); keptNotes.drop(id); }  // 続きを書いている。いま保存した文からの直しとして扱う
      for (const field of noteFields(id)) field.dataset.base = note;  // 描き直さずに続けて書いた時も、いま保存した文からの直し
      applyPayload(next); showTrouble();
      if (current && composingNote?.dataset.noteFor !== id) markNote(id, 'saved');
      return true;
    } catch (error) {
      if (error.code === 'edit_note_changed' && sent.includes(error.current)) {
        // 返事だけ届かなかった自分の文が、もう保存されていた。その文からの直しとして送り直す
        noteBase.set(id, error.current); noteSent.delete(id);
        return persistNote(id, note, editing);
      }
      if (error.code === 'edit_note_changed') {
        noteSent.delete(id); setStoredNote(noteScenes.get(id), id, error.current || '');
        holdNote(id, REWRITTEN);
        Studio.notice('場面 ' + noteScenes.get(id) + ' の編集への指示は、書いている間にほかの人が書き換えました。' + below() + '、どちらを残すか選んでください。', true);
        heldChanged();
        readLatest().then(next => applyPayload(next)).catch(() => { /* 次の読み込みで新しくなる */ });
      } else if (error.status === 403 || MaterialWaiting.waits(error)) {
        // 書いた文は欄と端末に残っている。つながりしだい送り直す（403 は、画面を読み込み直すと送る）
        if (MaterialWaiting.turnedAway(error)) { if (sent.length) noteSent.set(id, sent); else noteSent.delete(id); }  // 届いていないと分かった文
        const tries = (noteTries.get(id) || 0) + (error.status === 500 ? 1 : 0);
        noteTries.set(id, tries);
        if (tries >= 4) {  // 送り直しても直らない。書き出しが止まったままにならないよう、本人に渡す
          holdNote(id, 'サーバーでうまく保存できませんでした。'); heldChanged();
          return false;
        }
        keepNote(id); needsReload ||= error.status === 403; noteFailure = error;
        if (error.status === 403) Studio.notice(sentence(error.message) + '書いた文は残っています。', true);
        else if (!noteTimers.has(id)) noteTimers.set(id, setTimeout(() => saveNote(id), 15000));
        markNote(id, 'waiting');
      } else { keepNote(id); markNote(id, 'error'); Studio.notice(error.message, true); }
      return false;
    }
  }
  // 書いた指示を送り終える。no を渡すと、その場面の指示だけを待つ
  async function flushEditNotes(no = '') {
    if (composingNote) throw new Error('編集中の文字を確定してから書き出してください。');
    const ids = [...new Set([...noteDrafts.keys(), ...noteWrites.keys()])].filter(id => !no || noteScenes.get(id) === String(no));
    const saved = await Promise.all(ids.map(id => saveNote(id)));
    if (ids.some(id => noteConflicts.has(id))) throw new Error('保存できていない編集への指示があります。画面の下の「保存できなかった変更」で、どちらを残すか選んでください。');
    if (saved.includes(false)) throw new Error('編集への指示を保存できませんでした。書き出す前に、もう一度お試しください。');
  }
  // 書き出す前に、待っている採用と指示を送り終える。残っていれば止める（前の採用のまま渡さないため）
  async function flushChanges() {
    await flushEditNotes();
    if (waitingChanges().length) await sendWaiting();
    const waiting = waitingChanges().length, left = keptChanges.all().length;
    if (left) heldChanged();  // 別のタブで残った物も、このタブの一覧に出す（出ないと、選べないまま書き出しだけが止まる）
    if (left) throw new Error('採用や表示の変更 ' + left + '件が、まだ保存されていません。' +
      (waiting ? 'つながってから、もう一度書き出してください。' : '画面の下の「保存できなかった変更」で、保存するかやめるかを選んでください。'));
  }
  window.flushMaterialEditNotes = flushChanges;
  window.MaterialFlagReview?.mount({
    base, flush:flushChanges, setBusy, busy:() => busy, src:id => cardSrc({id}), loadCards,
    refresh:async () => applyPayload(await readLatest())
  });
  function markNote(id, state) {
    const before = noteTrouble.get(id);
    if (['waiting','error','conflict'].includes(state)) noteTrouble.set(id, state); else noteTrouble.delete(id);
    if (before !== noteTrouble.get(id)) showTrouble();  // 送れない理由（ログイン切れ・入れ替え中など）は、画面の上に出す
    document.querySelectorAll('.note-field').forEach(box => {
      if (box.querySelector('.edit-note-input')?.dataset.noteFor !== id) return;
      clearTimeout(box.noteStatusTimer);
      box.dataset.state = state;
      const status = box.querySelector('.note-state');
      status.textContent = noteStates[state] || '';
      if (state === 'saved') box.noteStatusTimer = setTimeout(() => {
        box.dataset.state = ''; status.textContent = '';
      }, 1800);
    });
  }
  const isNote = field => field.classList?.contains('edit-note-input');
  for (const box of [$('rows'), $('review-note-box'), $('review-scene-directions')]) {
    box.addEventListener('compositionstart', ({target}) => { if (isNote(target)) startComposition(target); });
    box.addEventListener('input', ({target, isComposing}) => {
      if (!isNote(target) || composingNote === target) return;
      if (isComposing) startComposition(target);
      else noteInput(target);
    });
    box.addEventListener('compositionend', ({target}) => {
      if (!isNote(target)) return;
      composingNote = null;
      noteInput(target);
      if (redrawAfterComposition) setTimeout(() => {
        if (!composingNote && redrawAfterComposition) { redrawAfterComposition = false; applyPayload(data); }
      });
    });
    box.addEventListener('focusout', ({target}) => {
      const id = target.dataset.noteFor;
      if (isNote(target) && noteDrafts.has(id)) setTimeout(() => {
        if (document.activeElement?.dataset?.noteFor !== id) saveNote(id);
      });
    });
  }
  // 画面を離れる時。スマホは裏に回った画面を黙って閉じることがあるので、その前に端末へ残す
  function keepUnsaved() {
    for (const id of noteDrafts.keys()) keepNote(id);
    if ($('variant-dialog').open) keepInstruction();
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return keepUnsaved();
    // 作っている間に開いた画面は、戻ってきた時に読み直す。終わっているのに「生成の完了までお待ちください」のままだった
    if (data && !['completed','error','failed','interrupted','cancelled'].includes(data.status)) refresh(true);
  });
  window.addEventListener('pageshow', event => {
    if (!event.persisted) return;  // 「戻る」で同じ画面が戻った時だけ。離れる時に止めた保存を続ける
    leaving = false;
    for (const id of [...noteDrafts.keys()]) saveNote(id);
    refresh(true);
  });
  window.addEventListener('pagehide', () => {
    leaving = true;
    keepUnsaved();
    // 書いてすぐ閉じた時も、待っている保存を送り切る。
    const csrf = document.querySelector('meta[name="material-csrf"]')?.content || '';
    for (const [id, value] of noteDrafts) {
      clearTimeout(noteTimers.get(id));
      if (noteConflicts.has(id) || !noteWrites.has(id) && value.trim() === storedNote(noteScenes.get(id), id)) continue;
      fetch(base + '/edit-note', {method:'POST', keepalive:true, headers:{'Content-Type':'application/json', 'X-Material-CSRF':csrf},
        body:noteBody(id, value.trim(), noteWrites.has(id) ? noteSent.get(id)?.at(-1) : undefined)});
    }
  });
  document.querySelectorAll('[data-filter]').forEach(button => button.addEventListener('click', () => {
    filter = button.dataset.filter;
    draw(); savePosition();
  }));
  $('search').addEventListener('input', () => { draw(); savePosition(); });
  $('chapter-filter').addEventListener('change', () => { draw(); savePosition(); });
  $('view-option').addEventListener('change', () => draw());
  $('review-status-filter').addEventListener('change', event => {
    reviewStatus = event.target.value;
    draw(); savePosition();
  });
  document.querySelectorAll('[data-layout]').forEach(button => button.addEventListener('click', () => {
    if (layout === button.dataset.layout) return;
    const anchor = [...document.querySelectorAll('#rows .scene')].find(el => el.getBoundingClientRect().bottom > 0);
    layout = button.dataset.layout;
    try { localStorage.setItem(layoutKey, layout); } catch (_) { /* Optional preference. */ }
    draw();
    // 見ていた場面のあたりを表示したまま切り替える
    const scene = anchor && [...document.querySelectorAll('#rows .scene')].find(el => el.dataset.no === anchor.dataset.no);
    scene?.scrollIntoView({block:'start', behavior:'instant'});
  }));
  function showChapter(id) {
    $('chapter-filter').value = id;
    draw(); savePosition();
    // 章の札が上の固定欄（.selection-toolbar）の下にすぐ見える位置へ
    const bar = document.querySelector('.selection-toolbar')?.getBoundingClientRect().bottom || 0;
    const top = $('chapter-tabs').getBoundingClientRect().top;
    if (top < bar || top > window.innerHeight * 0.6) window.scrollBy({top:top - bar - 12, behavior:'instant'});
  }
  $('chapter-tabs').addEventListener('click', event => {
    const button = event.target.closest('button[data-chapter]');
    if (button && !busy) showChapter(button.dataset.chapter);
  });
  $('chapter-pager').addEventListener('click', event => {
    const button = event.target.closest('button[data-chapter]');
    if (button && !busy) showChapter(button.dataset.chapter);
  });
  function showAllChapters(status) {
    $('view-option').value = '';
    filter = 'all'; reviewStatus = status; $('search').value = ''; $('chapter-filter').value = '';
    if (status) $('library-search').open = true;
    draw(); savePosition();
  }
  $('clear-view').addEventListener('click', () => {
    showAllChapters('');
    if (reviewTarget) $('review-next').focus();
  });
  $('check-none-candidates').addEventListener('click', () => showAllChapters(MaterialView.noneWithCandidates));
  function restoreView(view) {
    if (!view || busy || composingNote) return;
    $('view-option').value = '';
    filter = view.filter; reviewStatus = view.reviewStatus;
    $('search').value = view.query; $('chapter-filter').value = view.chapter;
    if (reviewStatus || view.query || view.chapter) $('library-search').open = true;
    draw();
    // すぐに再読み込みしても、スクロールの復元を待つ間に古い条件へ戻さない。
    persistView(view);
    restorePosition(view);
  }
  $('restore-view').addEventListener('click', () => restoreView(lastVisit));

  $('jump-to-list').addEventListener('click', () => {
    const scene = $('rows').querySelector('.scene');
    if (!scene) {
      Studio.notice('表示できる候補がありません。章や絞り込みを確認してください。');
      return;
    }
    scene.focus({preventScroll:true});
    scene.scrollIntoView({block:'start', behavior:'instant'});
  });
  const numberInput = $('scene-jump-input');
  let beforeJump = null;
  numberInput.addEventListener('input', () => numberInput.setCustomValidity(''));
  $('scene-jump').addEventListener('submit', event => {
    event.preventDefault();
    if (!data || busy || composingNote) return;
    const {row, id, error} = MaterialView.numberedScene(data.rows, data.library, numberInput.value, data.library.table_start);
    if (error) {
      numberInput.setCustomValidity(error);
      numberInput.reportValidity();
      return;
    }
    const outside = !MaterialView.matches(row, data.library, currentView());
    if (outside) {
      beforeJump = viewPosition();
      $('before-jump').hidden = false;
      showAllChapters('');
    }
    numberInput.value = '';
    openReview(row.no, id);
    if (outside) $('review-status').textContent = '全場面から開きました。閉じた後に「元の絞り込みへ」で戻れます。';
  });
  $('before-jump').addEventListener('click', () => {
    if (busy || composingNote) return;
    restoreView(beforeJump);
    beforeJump = null;
    $('before-jump').hidden = true;
    numberInput.focus({preventScroll:true});
  });
  if (window.ResizeObserver) {
    const toolbar = document.querySelector('.selection-toolbar');
    // 縦の余白が足りない時は一覧を覆わず、必要なときだけ上の操作欄に戻れるようにする。
    function sizeToolbar() {
      const compact = toolbar.offsetHeight > innerHeight * 0.43 || innerWidth <= 650;
      toolbar.classList.toggle('flow-toolbar', compact);
      $('scene-return').hidden = !compact;
      const height = compact ? $('scene-return').offsetHeight : toolbar.offsetHeight;
      $('rows').style.setProperty('--toolbar-offset', (height + 12) + 'px');
    }
    new ResizeObserver(sizeToolbar).observe(toolbar);
    window.addEventListener('resize', sizeToolbar);
    sizeToolbar();
    $('to-filters').addEventListener('click', () => {
      numberInput.focus({preventScroll:true});
      numberInput.scrollIntoView({block:'center', behavior:'instant'});
    });
  }
  let positionTimer;
  window.addEventListener('scroll', () => { clearTimeout(positionTimer); positionTimer = setTimeout(savePosition, 250); }, {passive:true});
  window.addEventListener('pagehide', savePosition);
  $('refresh').addEventListener('click', () => refresh());
  $('undo').addEventListener('click', () => { if (data?.rows.length) select(data.rows[0].no, 'undo'); });
  let exportPlan = null;
  // 図解スタジオと同じ作り方の回：1本を章ごとに作るので、書き出す番号をディレクターの表に合わせる
  function showExportRange() {
    const {start, last} = exportPlan.table, first = $('export-start').valueAsNumber;
    $('export-range').textContent = $('export-start').validity.valid ? first + '〜' + (first + last - start) : '―';
  }
  $('export-start').addEventListener('input', showExportRange);
  async function downloadSelection() {
    if (!exportPlan || busy) return;
    const table = exportPlan.table;
    if (table && !$('export-start').reportValidity()) return;
    $('export-dialog').close(); setBusy(true);
    try {
      const response = await Studio.reach(() => fetch(base + '/export', {method:'POST', redirect:'manual', headers:{'Content-Type':'application/json', 'X-Material-CSRF':document.querySelector('meta[name="material-csrf"]').content},
        body:JSON.stringify({revision:exportPlan.material_revision, selection_hash:exportPlan.selection_hash,
          ...(table ? {table_start:$('export-start').valueAsNumber} : {})})}));
      if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error.error || '書き出しに失敗しました'); }
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement('a'); anchor.href = url; anchor.download = table?.archive_name || 'materials_' + window.materialJobId + '.zip';
      document.body.append(anchor); anchor.click(); anchor.remove(); setTimeout(() => URL.revokeObjectURL(url), 60000);
      applyPayload(await Studio.api(base));
      if (!table && exportPlan.ready_for_editing && exportPlan.review_comments.open === 0 && exportPlan.selection_hash) {
        readyExport = {hash:exportPlan.selection_hash, revision:exportPlan.material_revision};
      }
      Studio.notice('採用素材を書き出しました。');
    } catch (error) { Studio.notice(error.message, true); }
    finally {
      setBusy(false);
      if (readyExport && document.activeElement === $('download')) $('prepare-edit').focus({preventScroll:true});
    }
  }
  $('download').addEventListener('click', async event => {
    event.preventDefault(); if (busy) return;
    readyExport = null;
    setBusy(true);
    try {
      await flushChanges();
      exportPlan = await Studio.api(base + '/handoff');
      setBusy(false);
      const openComments = exportPlan.review_comments.open, table = exportPlan.table;
      $('export-numbers').hidden = !table;
      if (table) { $('export-start').value = table.chosen ? table.start : table.suggested; $('export-why').textContent = table.why; showExportRange(); }
      if (!exportPlan.ready_for_editing || openComments || table) {
        const count = new Set(exportPlan.missing.map(item => item.no)).size;
        $('export-title').textContent = exportPlan.ready_for_editing ? '採用素材を書き出します' : '途中の採用素材を書き出します';
        $('export-confirm').textContent = exportPlan.ready_for_editing ? '採用素材を書き出す' : '途中版として書き出す';
        $('export-warning').textContent = (count ? '未採用・要修正など、確認が必要な場面が ' + count + ' 件あります。' : '') +
          (exportPlan.source_job_status !== 'completed' ? '生成処理もまだ完了していません。' : '') +
          (openComments ? '未対応のコメントが ' + openComments + ' 件あります。' : '') +
          (table && !table.images ? '採用した画像はまだ0枚なので、書き出しても画像は入りません。' : '');
        $('export-dialog').showModal();
      } else await downloadSelection();
    } catch (error) { Studio.notice(error.message, true); }
    finally { setBusy(false); }
  });
  $('export-confirm').addEventListener('click', downloadSelection);
  comments.start();
  // 進み具合の画面から、場面を指して開いた時
  function openAsked() {
    const wanted = new URLSearchParams(location.search).get('scene');
    if (!wanted || !data?.rows.length) return;
    history.replaceState(null, '', location.pathname);  // 読み込み直した時に、また開かない
    numberInput.value = wanted;
    $('scene-jump').requestSubmit();
  }
  // Open the saved candidates for a read-only spot check without importing images.
  if (new URLSearchParams(location.search).get('view') === 'saved') {
    Studio.api(base, {cache:'no-store'}).then(next => { applyPayload(next); loadReviews(); citations?.start(); }).catch(error => Studio.notice(error.message, true));
  } else refresh().then(() => { citations?.start(); openAsked(); });
})();
