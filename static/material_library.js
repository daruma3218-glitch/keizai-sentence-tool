'use strict';
(() => {
  const $ = id => document.getElementById(id), esc = Studio.escape;
  const poseNames = {pointing:'指差し', thinking:'考える', surprised:'驚く', explaining:'両手で説明', good:'グッド'};
  const base = '/api/material-jobs/' + encodeURIComponent(window.materialJobId);
  let data = null, filter = 'all', busy = false, operation = null, flagNo = '', initialView = true, canSavePosition = false;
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
  // Image and scene drafts use distinct keys, including while a save is in flight.
  const noteDrafts = new Map(), noteTimers = new Map(), noteScenes = new Map(), noteWrites = new Map();
  const noteDelay = 2500;
  let composingNote = null, redrawAfterComposition = false;
  const sceneNoteKey = no => 'scene:' + no;
  function storedNote(no, id) {
    return (id === sceneNoteKey(no) ? data.library.scene_edit_notes?.[no] : data.library.edit_notes?.[id]) || '';
  }
  const noteValue = (no, id) => noteDrafts.has(id) ? noteDrafts.get(id) : storedNote(no, id);
  const notePlaceholder = index => index > 0 ? '任意：例「〇〇」からこの画像' : '✎ 編集への指示・出典URL';
  const sceneNoteExample = '例：FLOWで作成した「店頭.mp4」を使用。共有URLもここに記入できます。';
  function noteField(no, id, index) {
    const scene = id === sceneNoteKey(no);
    const label = scene ? '採用画像なしの編集指示' : '編集への指示・出典URL';
    const fieldId = 'scene-note-' + esc(no);
    const input = '<textarea' + (scene ? ' id="' + fieldId + '"' : '') + ' class="edit-note-input" rows="1" maxlength="2000" data-no="' + esc(no) +
      '" data-note-for="' + esc(id) + '" placeholder="' + (scene ? sceneNoteExample : notePlaceholder(index)) +
      '" aria-label="' + label + '">' + esc(noteValue(no, id)) + '</textarea>';
    return '<div class="note-field">' + (scene ? '<label for="' + fieldId + '">' + label + '</label>' : '') + input +
      '<span class="note-state" aria-live="polite"></span></div>' +
      // 書き出しに使う編集指示の下にだけ出す（未採用の候補に書いても、書き出しには入らないため）
      (citations && (scene || MaterialView.selectedIds(data.library, no).includes(id)) ? citeButton : '');
  }
  const citeButton = '<button type="button" class="cite-button" data-action="cite">出典を入れる</button>';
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
  function updateOperations() {
    const active = new Set();
    for (const op of Object.values(data?.library.requests || {})) if (op.status === 'running') active.add(String(op.no));
    for (const op of pending.values()) if (op.state !== 'failed') active.add(String(op.no));
    const labels = {submitting:'候補の作成を受け付けています…', waiting:'候補の作成は順番待ちです',
      running:'候補を作成中です', checking:'候補の処理結果を確認しています…', uncertain:'通信を確認してください。処理結果は「素材を読み込む」で確認できます'};
    document.querySelectorAll('.scene').forEach(scene => {
      const op = sceneOperation(scene.dataset.no), working = !!op && op.state !== 'failed';
      const status = scene.querySelector('.scene-operation');
      if (status) {
        status.hidden = !op;
        status.dataset.tone = op?.state === 'failed' || op?.state === 'uncertain' ? 'attention' : 'working';
        status.textContent = op ? (op.state === 'failed' ? op.error : labels[op.state] || labels.running) : '';
      }
      scene.querySelectorAll('[data-action="generate"], [data-action="edit"], [data-action="flip"], [data-action="upload"], [data-action="photo_edit"]').forEach(button => {
        button.disabled = busy || working;
        if (button.dataset.action === 'generate') button.textContent = working ? (op.state === 'waiting' ? '順番待ち…' : '候補を作成中…') : '候補を生成';
      });
    });
    $('operation-state').hidden = !active.size;
    if (regionEditor && $('preview-dialog').open) $('review-mark').disabled = busy || active.has(reviewNo);
    if ($('preview-dialog').open) sceneTools.querySelectorAll('button').forEach(button => { button.disabled = busy || active.has(reviewNo); });
    if ($('preview-dialog').open) {
      const op = sceneOperation(reviewNo);
      imageActions.querySelectorAll('button').forEach(button => {
        button.disabled = busy || active.has(reviewNo);
      });
      const status = $('review-operation');
      status.hidden = !op;
      status.textContent = op ? (op.error || labels[op.state] || labels.running) : '';
    }
    $('operation-state').dataset.tone = 'working';
    $('operation-state').textContent = active.size + ' 場面の候補を作成・確認中です。ほかの場面の確認・採用・候補追加を続けられます。';
  }
  function applyPayload(next, background = false) {
    if (data && next.library.revision < data.library.revision) return;
    Studio.showStorage(next.storage);
    if (background && data && next.library.revision === data.library.revision) {
      // Failure to persist a final status can leave the revision unchanged.
      data.library.requests = next.library.requests;
      updateOperations(); return;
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
    data = next;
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
      Studio.notice('場面 ' + op.no + ' に候補を追加しました。比べてから採用できます。');
    } catch (error) {
      if (error.operationFinished && error.status >= 500) finishedError = error;
      op.state = !error.status || error.status >= 500 || error.status === 401 ? 'uncertain' : 'failed';
      op.error = error.message;
      Studio.notice('場面 ' + op.no + '：' + error.message, true);
    } finally {
      watching.delete(op.request_id); savePending(); updateOperations();
      // The stored operation response may predate a later adoption. Read the
      // current library and never replace newer UI state with an older revision.
      try {
        const latest = await Studio.api(base, {cache:'no-store'});
        const saved = latest.library.requests[op.request_id];
        if (saved?.status === 'completed') {
          pending.delete(op.request_id);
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
        savePending(); applyPayload(latest, true);
        if (op.source_id && $('preview-dialog').open) renderReview();
        loadReviews();
      }
      catch (_) { Studio.notice('候補の表示を更新できませんでした。「素材を読み込む」で確認してください。', true); }
    }
  }
  function queueCandidate(submitted, body, sourceId = '') {
    for (const [id, op] of pending) if (String(op.no) === String(submitted.no) && op.state === 'failed') pending.delete(id);
    const op = {request_id:submitted.request_id, no:submitted.no, kind:submitted.kind, source_id:sourceId, state:'submitting'};
    pending.set(op.request_id, op); savePending(); updateOperations();
    runPending(op, body);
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
  let dialogScenes = null;
  try { lastVisit = MaterialView.saved(JSON.parse(localStorage.getItem(storageKey))); } catch (_) { /* Storage is optional. */ }
  let reviewStatus = lastVisit?.reviewStatus || '';
  if (lastVisit) { filter = lastVisit.filter; $('search').value = lastVisit.query; $('restore-view').hidden = false; }
  const currentView = () => ({filter, reviewStatus, chapter:$('chapter-filter').value, query:$('search').value.trim(), openScenes:comments.openScenes});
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
    await flushEditNotes();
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
    Studio.notice(adopted ? '文字を直した画像を採用しました。元の画像は候補に残っています。' : '文字を直した画像を候補に足しました。元の画像も残っています。');
    return true;
  }
  const comments = MaterialComments.mount({
    base, sceneCandidates, assetUrl:cardSrc, loadCards,
    switchImage:id => { reviewCandidate = id; renderReview(); $('comment-history-bar').focus(); },
    onChange() {
      $('comment-summary').textContent = comments.summary;
      if (!data) return;
      if (filter === 'comments') { draw(); return; }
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
  function setBusy(value) {
    busy = value;
    $('comment-review-start').disabled = value || !firstCommentRow;
    document.querySelectorAll('#rows button, #scene-jump button, #before-jump, #review-sequence button, #refresh, #undo, #variant-submit, #review-adopt, #review-adopt-next, #review-skip, #review-next, #review-use-reference, #review-candidate-id, #review-reference-id, #review-visibility, #show-hidden-candidates, #review-show-hidden, #review-scene-none').forEach(button => { button.disabled = value || button.dataset.visibilityLocked === 'true'; });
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
      '<p class="scene-operation status-text" role="status" aria-live="polite" hidden></p></article>';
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
    $('adoption-count').textContent = adopted + ' / ' + required.length + ' 場面の素材を採用';
    const adoptionProgress = $('adoption-progress');
    if (adoptionProgress) { adoptionProgress.max = Math.max(required.length, 1); adoptionProgress.value = adopted; }
    StudioStatus.apply($('job-status'), data.status);
    const remaining = MaterialView.remaining(rows, lib).length;
    const pending = required.length - adopted;
    const flags = rows.filter(row => lib.flags[String(row.no)]).length;
    $('next-action').textContent = (pending ? 'あと ' + pending + ' 場面の素材を採用' : '必要な素材は採用済み') + (flags ? ' · 要修正 ' + flags + ' 場面' : '') + (remaining ? ' · 確認が必要 ' + remaining + ' 場面' : ' · 書き出し時に最新版を照合します');
    const choosing = remaining > 0 || !rows.length;
    ['generation','selection','export'].forEach((step, index) => {
      const element = $('library-step-' + step);
      const current = data.status !== 'completed' ? 0 : choosing ? 1 : 2;
      element.setAttribute('aria-current', index === current ? 'step' : 'false');
      element.classList.toggle('is-done', index < current);
    });
    $('download').classList.toggle('dark', !choosing && data.status === 'completed');
    $('review-next').classList.toggle('dark', pending > 0);
    $('review-next').textContent = pending ? '次の未採用を確認' : remaining ? '確認が必要な場面へ' : '採用した素材を見直す';
    $('review-next').classList.toggle('dark', choosing);
    $('next-action').textContent = pending ? '画像を押して比較 → 採用して次へ。あと ' + pending + ' 場面。' : remaining ? '要修正や表示方法を確認してください。採用済みでも確認が残っている場面があります。' : data.status === 'completed' ? '選び終わりました。「採用素材を書き出す」で編集担当へ渡すZIPを保存します。' : '完成した素材から確認できます。生成の完了までお待ちください。';
    document.querySelectorAll('[data-filter]').forEach(button => {
      const labels = {all:'すべて',pending:'未採用',selected:'採用済み',flagged:'要修正',comments:'未対応コメント'};
      const count = {all:rows.length,pending,selected:adopted,flagged:flags,comments:comments.openScenes.size}[button.dataset.filter];
      button.textContent = labels[button.dataset.filter] + ' ' + count;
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
    if (reviewStatus || pending && !MaterialView.nextPending(rows, lib, '', view)) $('review-next').textContent = 'この範囲の素材を見直す';
    if (reviewStatus === MaterialView.noneWithCandidates) {
      $('next-action').textContent = '候補を採用すると表示も切り替わります。画像を使わない場面は「素材なし」のままで構いません。';
    }
    $('scene-count').textContent = $('visible-count').textContent = visible.length + ' / ' + rows.length + ' 場面を表示';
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
        '</div><p class="sentence">' + esc(row.sentence) + '</p><div class="display-options">' +
        '<span class="hint">表示：</span><button data-action="image" class="' + (mode === 'image' ? 'chosen' : '') + '">素材を切り替え</button><button data-action="hold" class="' + (mode === 'hold' ? 'chosen' : '') + '">前の素材を継続</button>' +
        '<button data-action="none" class="' + (mode === 'none' ? 'chosen' : '') + '">素材なし</button>' +
        '<button class="compare-scene" data-action="compare">大きく比較・採用</button><button data-action="photo_edit">写真を加工</button><button data-action="flag">' + (lib.flags[no] ? '修正メモを変更' : '要修正にする') + '</button></div>' +
        (mode !== 'image' || !ids.length ? noteField(no, sceneNoteKey(no)) : '') +
        (lib.flags[no] ? '<p class="hint flag-label">' + esc(lib.flags[no]) + '</p>' : '') +
        '<p class="scene-operation status-text" role="status" aria-live="polite" hidden></p>' +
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
  async function refresh() {
    if (busy) return;
    setBusy(true);
    $('operation-state').hidden = false;
    $('operation-state').dataset.tone = 'working';
    $('operation-state').textContent = '生成済みの画像を候補に取り込んでいます。画像の再生成はしません。';
    try { applyPayload(await Studio.api(base + '/sync', {method:'POST'})); resumePending(); }
    catch (error) { Studio.notice(error.message, true); $('operation-state').dataset.tone = 'attention'; $('operation-state').textContent = error.message; }
    finally { setBusy(false); }
  }
  async function select(no, action, candidate, note, replace) {
    if (busy) return;
    setBusy(true);
    try {
      applyPayload(await Studio.api(base + '/selection', {method:'POST', body:JSON.stringify({revision:data.library.revision,
        selection_revision:data.library.selection_revision, no, action, candidate_id:candidate, note, replace_id:replace})}));
      Studio.notice(action === 'hide' ? '候補から非表示にしました。画像とコメントは残っています。' : action === 'restore' ? '候補に戻しました。' : action === 'undo' ? '直前の操作を戻しました。' : '保存しました。');
      return true;
    } catch (error) { Studio.notice(error.message, true); if ($('preview-dialog').open) $('review-status').textContent = error.message; return false; }
    finally { setBusy(false); }
  }
  function variant(no, kind, candidate, selectRegion = false) {
    const current = sceneOperation(no);
    if (current && current.state !== 'failed') return;
    const row = data.rows.find(row => String(row.no) === no);
    operation = {no, kind, candidate_id:candidate?.id || '', request_id:crypto.randomUUID().replaceAll('-',''), revision:data.library.revision};
    const labels = {generate:'別の候補を作る', edit:'この候補を手直し', flip:'左右を反転した候補を追加', upload:'画像を候補に取り込む', reuse:'別の場面の画像を使う'};
    $('variant-title').textContent = labels[kind];
    $('variant-scene').textContent = row.sentence;
    $('instruction').value = ''; $('image-file').value = ''; $('variant-count').value = '1';
    const ai = kind === 'generate' || kind === 'edit';
    comments.variant(ai ? no : '');
    if ($('pose-field')) { $('pose-field').hidden = !ai; $('suasi-pose').value = ''; }
    $('instruction').hidden = $('instruction-label').hidden = !ai;
    $('instruction').required = kind === 'edit';
    $('instruction-label').textContent = kind === 'edit' ? 'どう直しますか？' : 'どんな案にするか';
    $('instruction').placeholder = kind === 'edit' ? '例：矢印を消す、男性を会社員に変える' : '例：主役を大きく、余白を減らして';
    $('count-field').hidden = !ai;
    $('variant-preview').hidden = !candidate;
    if (candidate) $('variant-preview').src = src(candidate);
    $('variant-submit').textContent = ai ? '候補を生成する' : kind === 'flip' ? '反転して追加' : kind === 'reuse' ? 'この場面の候補に入れる' : '取り込む';
    $('variant-submit').disabled = busy;
    regionEditor?.reset(kind === 'edit' && !!candidate, selectRegion);
    $('variant-help').textContent = kind === 'flip' ? '画像内の文字も反転します。文字がある素材は、指示して手直ししてください。元の候補は残ります。' :
      kind === 'reuse' ? '画像代はかかりません。選んだ画像をこの場面の候補に入れます。入れた後は、採用・2枚目として追加・「この画像を直す」・編集への指示が使えます。元の場面の画像はそのまま残ります。' :
      ai ? '画像生成を実行します（利用先の従量料金が発生します）。できた画像は自動で見直し、数字や依頼と合わない時は1回だけ描き直して別の候補に足します（その1枚分の料金も発生します）。元の候補・採用状態は残ります。' : '元の候補を残して取り込みます。PNG・JPEG・WebPに対応しています。';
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
    if (action === 'preview' || action === 'compare' || action === 'comments') {
      openReview(no, candidate?.id, action === 'comments' ? 'comments' : 'compare');
    } else if (action === 'text') openText(no, candidate);
    else if (action === 'cite') citations.open(no, id);
    else if (['generate','edit','flip','upload','photo_edit','reuse'].includes(action)) variant(no, action, candidate);
    else if (action === 'flag') {
      flagNo = no;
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
  $('preview-dialog').addEventListener('keydown', event => {
    const step = {ArrowLeft:-1, ArrowRight:1}[event.key];
    if (!step || event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.target.closest?.('input, textarea, [contenteditable="true"], #region-overlay')) return;
    const button = $(($('preview-dialog').dataset.mode === 'comments' ? 'comment-' : 'review-') + (step < 0 ? 'prev' : 'next') + '-scene');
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
      box.dataset.state = '';
      box.querySelector('.note-state').textContent = '';
    }
    input.dataset.noteFor = key;
    input.dataset.no = reviewNo;
    input.value = noteValue(reviewNo, key);
  }
  function renderReview() {
    if (composingNote) { redrawAfterComposition = true; return; }
    const row = data.rows.find(row => String(row.no) === reviewNo);
    if (!row) return;
    const candidates = sceneCandidates(reviewNo), chosen = data.library.selections[reviewNo];
    const ids = MaterialView.selectedIds(data.library, reviewNo);
    if (!candidates.some(c => c.id === reviewCandidate)) reviewCandidate = candidates.find(c => c.id === chosen)?.id || candidates[0]?.id || '';
    if (!candidates.some(c => c.id === reviewReference) || reviewReference === reviewCandidate) {
      const current = candidates.find(c => c.id === reviewCandidate);
      const original = current?.photo_edit && candidates.find(c => c.id === current.parent_id);
      reviewReference = original?.id || candidates.find(c => c.id !== reviewCandidate)?.id || '';
    }
    $('review-location').textContent = '場面 ' + String(row.no).padStart(3,'0') + ' · ' + (row.chapter_title || '章 ' + (row.chapter_index ?? 1));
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
      updateOperations();
    }
    if (focused) $('preview-image').src = src(focused); else $('preview-image').removeAttribute('src');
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
    const sceneOp = sceneOperation(reviewNo);
    sceneTools.querySelectorAll('button').forEach(button => { button.disabled = busy || (!!sceneOp && sceneOp.state !== 'failed'); });
    $('review-adopt').hidden = $('review-adopt-next').hidden = !focused || isHidden;
    $('review-visibility').hidden = !focused;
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
      $('review-scene-none').hidden = display(row) === 'none';
    }
    $('review-chosen').textContent = isHidden ?'非表示の候補 · 候補に戻すと採用できます' : adopted ? '✓ 採用中の画像' +
      (sequenceTools ? ' · ' + MaterialView.imageNumber(reviewNo, ids.indexOf(focused.id)) + '（' + (ids.indexOf(focused.id) + 1) + '枚目）' : '') :
      $('preview-dialog').dataset.mode === 'comments' ? '未採用の候補' : '採用すると、この場面で使う画像として保存されます。';
    fillReview($('review-check'), focused, reviewNo);
    comments.selectImage(reviewNo, reviewCandidate);
    const next = MaterialView.nextPending(data.rows, data.library, reviewNo, currentView());
    $('review-skip').hidden = !next;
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
  function openReview(no, candidate, mode = $('preview-dialog').open ? $('preview-dialog').dataset.mode : 'compare') {
    const dialog = $('preview-dialog'), opening = !dialog.open;
    if (opening) {
      reviewTrigger = document.activeElement;
      // Keep arrow navigation stable when adoption or a reply removes the scene from the filtered list.
      const view = currentView();
      dialogScenes = mode === 'comments' || reviewStatus ? data.rows.filter(row =>
        (mode !== 'comments' || sceneCandidates(row.no).length) && MaterialView.matches(row, data.library, view)) : null;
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
    if (!data || busy) return;
    const view = currentView();
    const inScope = row => MaterialView.matches(row, data.library, view);
    const first = reviewStatus ? data.rows.find(inScope) :
      MaterialView.nextPending(data.rows, data.library, '', view) ||
      MaterialView.remaining(data.rows, data.library).find(row => MaterialView.matches(row, data.library, {...view, filter:'all'})) ||
      data.rows.find(row => MaterialView.matches(row, data.library, {...view, filter:'all'}));
    if (first) openReview(first.no); else Studio.notice('この条件に合う場面はありません。絞り込みを解除してください。');
  }
  $('review-next').addEventListener('click', reviewNext);
  $('review-scene-none').addEventListener('click', () => select(reviewNo, 'none'));
  $('review-cite').addEventListener('click', () => citations.open(reviewNo, reviewCandidate));
  $('review-scene-cite').addEventListener('click', () => citations.open(reviewNo));
  $('review-candidate-id').addEventListener('change', event => { reviewCandidate = event.target.value; renderReview(); });
  sequenceTools?.addEventListener('click', async event => {
    const button = event.target.closest('button[data-action]');
    if (!button || busy || !reviewCandidate) return;
    if (await select(reviewNo, button.dataset.action, reviewCandidate)) $('review-status').textContent = '使う画像と順番を保存しました。';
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
    const submitted = {kind, no:reviewNo, candidate_id:candidate.id, count:'1', revision:data.library.revision,
      request_id:crypto.randomUUID().replaceAll('-','')};
    const body = new FormData();
    Object.entries(submitted).forEach(([key, value]) => body.append(key, value));
    if (button.dataset.type) body.append('target_type', button.dataset.type);
    if (kind === 'edit') body.append('preset', button.dataset.edit);
    queueCandidate(submitted, body, candidate.id);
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
    const next = MaterialView.nextPending(data.rows, data.library, reviewNo, currentView());
    if (next) openReview(next.no);
  });
  async function adoptReview(advance) {
    if (busy || !reviewCandidate) return;
    $('review-status').textContent = '採用を保存しています…';
    const alreadyAdopted = sequenceTools && MaterialView.selectedIds(data.library, reviewNo).includes(reviewCandidate);
    if (!alreadyAdopted && !await select(reviewNo, 'select', reviewCandidate)) return;
    if (!$('preview-dialog').open) return;
    $('review-status').textContent = '採用を保存しました。';
    $('review-more').open = false;
    if (advance) {
      const next = MaterialView.nextPending(data.rows, data.library, reviewNo, currentView());
      if (next) openReview(next.no);
      else { $('preview-dialog').close(); Studio.notice('この範囲の未採用素材を確認しました。要修正メモと書き出し前の状態も確認できます。'); }
    }
  }
  $('review-adopt').addEventListener('click', () => adoptReview(false));
  $('review-adopt-next').addEventListener('click', () => adoptReview(true));
  $('review-visibility').addEventListener('click', async () => {
    if (busy || !reviewCandidate) return;
    const action = data.library.hidden_candidates?.[reviewCandidate] ? 'restore' : 'hide';
    if (await select(reviewNo, action, reviewCandidate)) {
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
    pressedBackdrop = false;
    dialogScenes = null;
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
  $('flag-form').addEventListener('submit', event => {
    event.preventDefault(); if (busy || !$('flag-note').value.trim()) return;
    $('flag-dialog').close(); select(flagNo, 'flag', undefined, $('flag-note').value.trim());
  });
  $('clear-flag').addEventListener('click', () => { if (!busy) { $('flag-dialog').close(); select(flagNo, 'unflag'); } });
  // Drafts only contain committed text. The IME owns its preedit text until compositionend.
  function startComposition(field) {
    composingNote = field;
    const id = field.dataset.noteFor;
    clearTimeout(noteTimers.get(id));
    noteTimers.delete(id);
    markNote(id, '');
  }
  function noteInput(field) {
    const id = field.dataset.noteFor, no = field.dataset.no;
    noteDrafts.set(id, field.value); noteScenes.set(id, no);
    markNote(id, '');
    clearTimeout(noteTimers.get(id));
    noteTimers.set(id, setTimeout(() => saveNote(id), document.activeElement === field ? noteDelay : 0));
  }
  async function saveNote(id) {
    if (composingNote?.dataset.noteFor === id) return true;
    clearTimeout(noteTimers.get(id)); noteTimers.delete(id);
    const active = noteWrites.get(id);
    if (active && !await active) return false;
    if (active) return saveNote(id);
    if (!noteDrafts.has(id)) return true;
    const note = noteDrafts.get(id).trim(), editing = () => document.activeElement?.dataset?.noteFor === id;
    if (note === storedNote(noteScenes.get(id), id)) { if (!editing()) noteDrafts.delete(id); return true; }
    markNote(id, 'saving');
    const writing = persistNote(id, note, editing);
    noteWrites.set(id, writing);
    try { return await writing; } finally { noteWrites.delete(id); }
  }
  function noteBody(id, note) {
    const no = noteScenes.get(id);
    const target = id === sceneNoteKey(no) ? {scope:'scene'} : {candidate_id:id};
    return JSON.stringify({no, ...target, note});
  }
  async function persistNote(id, note, editing) {
    try {
      const next = await Studio.api(base + '/edit-note', {method:'POST', body:noteBody(id, note)});
      const current = noteDrafts.get(id)?.trim() === note;
      if (!editing() && current) noteDrafts.delete(id);
      applyPayload(next);
      if (current && composingNote?.dataset.noteFor !== id) markNote(id, 'saved');
      return true;
    } catch (error) { markNote(id, 'error'); Studio.notice(error.message, true); return false; }
  }
  async function flushEditNotes() {
    if (composingNote) throw new Error('編集中の文字を確定してから書き出してください。');
    const ids = new Set([...noteDrafts.keys(), ...noteWrites.keys()]);
    const saved = await Promise.all([...ids].map(id => saveNote(id)));
    if (saved.includes(false)) throw new Error('編集への指示を保存できませんでした。書き出す前に、もう一度お試しください。');
  }
  window.flushMaterialEditNotes = flushEditNotes;
  function markNote(id, state) {
    document.querySelectorAll('.note-field').forEach(box => {
      if (box.querySelector('.edit-note-input')?.dataset.noteFor !== id) return;
      clearTimeout(box.noteStatusTimer);
      box.dataset.state = state;
      const status = box.querySelector('.note-state');
      status.textContent = {saving:'保存中…', saved:'✓ 保存', error:'保存できません'}[state] || '';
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
  window.addEventListener('pagehide', () => {
    // 書いてすぐ閉じた時も、待っている保存を送り切る。
    const csrf = document.querySelector('meta[name="material-csrf"]')?.content || '';
    for (const [id, value] of noteDrafts) {
      clearTimeout(noteTimers.get(id));
      if (!noteWrites.has(id) && value.trim() === storedNote(noteScenes.get(id), id)) continue;
      fetch(base + '/edit-note', {method:'POST', keepalive:true, headers:{'Content-Type':'application/json', 'X-Material-CSRF':csrf},
        body:noteBody(id, value.trim())});
    }
  });
  document.querySelectorAll('[data-filter]').forEach(button => button.addEventListener('click', () => {
    filter = button.dataset.filter;
    draw(); savePosition();
  }));
  $('search').addEventListener('input', () => { draw(); savePosition(); });
  $('chapter-filter').addEventListener('change', () => { draw(); savePosition(); });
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
    filter = 'all'; reviewStatus = status; $('search').value = ''; $('chapter-filter').value = '';
    draw(); savePosition();
  }
  $('clear-view').addEventListener('click', () => showAllChapters(''));
  $('check-none-candidates').addEventListener('click', () => showAllChapters(MaterialView.noneWithCandidates));
  function restoreView(view) {
    if (!view || busy || composingNote) return;
    filter = view.filter; reviewStatus = view.reviewStatus;
    $('search').value = view.query; $('chapter-filter').value = view.chapter;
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
    const {row, id, error} = MaterialView.numberedScene(data.rows, data.library, numberInput.value);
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
  $('refresh').addEventListener('click', refresh);
  $('undo').addEventListener('click', () => { if (data?.rows.length) select(data.rows[0].no, 'undo'); });
  let exportPlan = null;
  async function downloadSelection() {
    if (!exportPlan || busy) return;
    $('export-dialog').close(); setBusy(true);
    try {
      const response = await fetch(base + '/export', {method:'POST', headers:{'Content-Type':'application/json', 'X-Material-CSRF':document.querySelector('meta[name="material-csrf"]').content},
        body:JSON.stringify({revision:exportPlan.material_revision, selection_hash:exportPlan.selection_hash})});
      if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error.error || '書き出しに失敗しました'); }
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement('a'); anchor.href = url; anchor.download = 'materials_' + window.materialJobId + '.zip';
      document.body.append(anchor); anchor.click(); anchor.remove(); setTimeout(() => URL.revokeObjectURL(url), 60000);
      applyPayload(await Studio.api(base)); Studio.notice('採用素材を書き出しました。');
    } catch (error) { Studio.notice(error.message, true); }
    finally { setBusy(false); }
  }
  $('download').addEventListener('click', async event => {
    event.preventDefault(); if (busy) return;
    setBusy(true);
    try {
      await flushEditNotes();
      exportPlan = await Studio.api(base + '/handoff');
      setBusy(false);
      const openComments = exportPlan.review_comments.open;
      if (!exportPlan.ready_for_editing || openComments) {
        const count = new Set(exportPlan.missing.map(item => item.no)).size;
        $('export-title').textContent = exportPlan.ready_for_editing ? '採用素材を書き出します' : '途中の採用素材を書き出します';
        $('export-confirm').textContent = exportPlan.ready_for_editing ? '採用素材を書き出す' : '途中版として書き出す';
        $('export-warning').textContent = (count ? '未採用・要修正など、確認が必要な場面が ' + count + ' 件あります。' : '') +
          (exportPlan.source_job_status !== 'completed' ? '生成処理もまだ完了していません。' : '') +
          (openComments ? '未対応のコメントが ' + openComments + ' 件あります。' : '');
        $('export-dialog').showModal();
      } else await downloadSelection();
    } catch (error) { Studio.notice(error.message, true); }
    finally { setBusy(false); }
  });
  $('export-confirm').addEventListener('click', downloadSelection);
  comments.start();
  // Open the saved candidates for a read-only spot check without importing images.
  if (new URLSearchParams(location.search).get('view') === 'saved') {
    Studio.api(base, {cache:'no-store'}).then(next => { applyPayload(next); loadReviews(); citations?.start(); }).catch(error => Studio.notice(error.message, true));
  } else refresh().then(() => citations?.start());
})();
