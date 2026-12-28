'use strict';
(function(root) {
  const mode = (row, lib) => lib.display[String(row.no)] || row.display || (row.route === 'skip' ? 'none' : 'image');
  const chapter = row => row.chapter_index != null ? 'i:' + row.chapter_index : row.chapter_title ? 't:' + row.chapter_title : 'unknown';
  const candidates = (lib, no, includeHidden = false) => (lib.candidates[String(no)] || [])
    .filter(c => includeHidden || !lib.hidden_candidates?.[c.id]);
  const selectedIds = (lib, no) => lib.selections[no] ? [lib.selections[no], ...(lib.additional_selections?.[no] || [])] : [];
  const imageNumber = (no, index) => index ? no + '-' + (index + 1) : String(no);
  const normalize = value => String(value || '').normalize('NFKC').toLowerCase();
  // 19-2 は採用の2枚目。生成順の候補番号では探さない。
  // first は、書き出しで決めた最初の番号。24b のような印つきは書き出した画像の名前、数字だけは画面の番号 → 表の番号の順に探す。
  function numberedScene(rows, lib, input, first = 1) {
    const match = normalize(input).trim().match(/^(?:no\.?|#|場面|第)?\s*(\d+)(?:\s*[-‐‑‒–—−ー]\s*(\d+)|([a-y]))?\s*(?:場面|番)?$/);
    if (!match || !Number(match[1])) return {error:'場面番号を入力してください。例　19、19-2'};
    const at = no => rows.find(row => Number(row.no) === no);
    const row = !match[3] && at(Number(match[1])) || at(Number(match[1]) - first + 1);
    if (!row) return {error:'この原稿にその場面はありません。'};
    if (match[2] === undefined && !match[3]) return {row};
    const id = selectedIds(lib, row.no)[match[3] ? match[3].charCodeAt(0) - 97 : Number(match[2]) - 1];
    if (!id || !candidates(lib, row.no).some(c => c.id === id)) {
      return {error:'その番号の採用画像はありません。場面番号だけでも開けます。'};
    }
    return {row, id};
  }
  const noneWithCandidates = '素材なし・候補あり';
  // 一覧での候補の並び（2026-12-09 さゆみさん・社長「一番左に採用、残りは新しい順」）。
  // 採用中の画像を採用の順に左へ、残りは新しく足した候補ほど左へ。保存の順（古い順）は変えない。
  function displayOrder(list, ids) {
    const chosen = new Map((ids || []).map((id, index) => [id, index]));
    return (list || []).map((c, index) => ({c, index})).sort((a, b) => {
      const pa = chosen.has(a.c.id), pb = chosen.has(b.c.id);
      if (pa || pb) return pa && pb ? chosen.get(a.c.id) - chosen.get(b.c.id) : pa ? -1 : 1;
      return b.index - a.index;
    }).map(item => item.c);
  }
  // 候補の自動の見直し（2026-12-22）。手直し・追加の候補は material_reviews.json、最初に一括で作った絵は場面の記録から。
  // 戻り値 {tone, text, problems}。見直していない候補（取り込み・左右反転など）は null。
  function reviewOf(candidate, row, reviews) {
    const saved = reviews?.[candidate.id];
    if (saved) {
      const problems = saved.problems || [];
      if (saved.status === 'checking') return {tone:'working', text:'自動で見直し中…', problems:[]};
      if (saved.status === 'redrawing') return {tone:'working', text:'気になる点があり、自動で描き直し中…', problems};
      if (saved.status === 'ok') return {tone:'done', text:saved.redraw_of ? '自動で直して、見直し済み' : '自動の見直し済み', problems:[]};
      if (saved.status === 'ng') return {tone:'attention', problems, text:saved.redraw_of ? '1回直しても残った点' :
        saved.redraw_id ? '気になる点（自動で直した案を追加しました）' : '気になる点'};
      return {tone:'neutral', text:'自動の見直しは未確認', problems:[]};
    }
    if (candidate.label !== '生成した素材' || !row?.verify_status || row.regen_finished_at) return null;
    if (row.verify_status === 'pass') return {tone:'done', text:'自動の見直し済み', problems:[]};
    if (row.verify_status === 'needs_fix') return {tone:'attention', text:'気になる点', problems:row.verify_reason ? [row.verify_reason] : []};
    return {tone:'neutral', text:'自動の見直しは未確認', problems:[]};
  }
  function state(row, lib) {
    const no = String(row.no);
    if (lib.flags[no]) return 'flagged';
    if (mode(row, lib) !== 'image') return mode(row, lib);
    return lib.selections[no] ? 'adopted' : 'selection_pending';
  }
  // 絵がまだ1枚も無い場面（前の素材を続ける場面は除く）。「素材なし」の場面には後から絵を足すことが多いので、それも入れる
  const noImage = (row, lib) => mode(row, lib) !== 'hold' && !(lib.candidates[String(row.no)] || []).length;
  // These are data-only comparisons. Neither a label nor a predicate is executable code.
  function extraMatches(row, lib, view) {
    if (!view.extra) return true;
    const no = String(row.no), display = mode(row, lib);
    const visible = candidates(lib, no).length;
    const fields = {visible, hidden:(lib.candidates[no] || []).length - visible,
      selected:Number(display === 'image' && !!lib.selections[no]),
      pending:view.openScenes?.get(no) || 0, flagged:Number(!!lib.flags[no]),
      picks:display === 'image' ? selectedIds(lib,no).length : 0,
      hold:Number(display === 'hold'), none:Number(display === 'none')};
    const terms = Object.entries(view.extra.terms || {});
    return terms.length > 0 && terms.length <= 2 && terms.every(([field,n]) =>
      Object.hasOwn(fields,field) && (n === 1 || n === 2) && fields[field] >= n);
  }
  function matches(row, lib, view) {
    const no = String(row.no);
    return extraMatches(row, lib, view) && (!view.chapter || chapter(row) === view.chapter) &&
      (!view.reviewStatus || row.review_status === view.reviewStatus) &&
      (!view.query || normalize(view.query).trim().split(/\s+/).every(word => normalize(row.sentence).includes(word))) &&
      (view.filter === 'all' || view.filter === 'pending' && mode(row, lib) === 'image' && !lib.selections[no] ||
       view.filter === 'selected' && mode(row, lib) === 'image' && !!lib.selections[no] || view.filter === 'flagged' && !!lib.flags[no] ||
       view.filter === 'empty' && noImage(row, lib) || view.filter === 'comments' && !!view.openScenes?.has(no));
  }
  // Preserve chapter/search scope while moving forward, then wrap once.
  function nextPending(rows, lib, no, view) {
    const index = rows.findIndex(row => String(row.no) === String(no));
    const ordered = rows.slice(index + 1).concat(rows.slice(0, Math.max(0, index)));
    // G列を指定したときは、素材なしのまま候補が残った場面も順に確認できる。
    if (view.reviewStatus) return ordered.find(row => matches(row, lib, view) &&
      (view.reviewStatus === noneWithCandidates || mode(row, lib) === 'image' && !lib.selections[String(row.no)])) || null;
    return ordered.find(row => matches(row, lib, {...view, filter:'pending'})) || null;
  }
  function remaining(rows, lib) {
    let previous = null, previousChapter = null;
    return rows.filter(row => {
      const ch = row.chapter_index ?? 0;
      if (ch !== previousChapter) previous = null;
      previousChapter = ch;
      const no = String(row.no), value = mode(row, lib);
      const chosen = (lib.candidates[no] || []).some(c => c.id === lib.selections[no]);
      let unresolved = !!lib.flags[no];
      if (value === 'image') { unresolved ||= !chosen; previous = chosen; }
      else if (value === 'hold') unresolved ||= !previous;
      else if (value === 'none') previous = null;
      else unresolved = true;
      return unresolved;
    });
  }
  // 一覧の主ボタンは実際の表示範囲内で選ぶ。章をまたぐ「前の素材を継続」の判定は全行で行う。
  function reviewStart(rows, lib, view) {
    const visible = rows.filter(row => matches(row, lib, view));
    if (!visible.length) return null;
    if (view.filter !== 'all' || view.reviewStatus) return {row:visible[0], kind:view.filter};
    const pending = visible.find(row => mode(row, lib) === 'image' && !lib.selections[String(row.no)]);
    if (pending) return {row:pending, kind:'pending'};
    const issue = remaining(rows, lib).find(row => matches(row, lib, view));
    return issue ? {row:issue, kind:'issue'} : {row:visible[0], kind:'all'};
  }
  function saved(value) {
    if (!value || typeof value !== 'object') return null;
    return {filter:['all','pending','selected','flagged','empty','comments'].includes(value.filter) ? value.filter : 'all',
      reviewStatus:typeof value.reviewStatus === 'string' ? value.reviewStatus.slice(0,100) : '',
      chapter:typeof value.chapter === 'string' ? value.chapter.slice(0,200) : '',
      query:typeof value.query === 'string' ? value.query.slice(0,256) : '',
      no:typeof value.no === 'string' ? value.no.slice(0,40) : '',
      offset:Number.isFinite(value.offset) ? Math.max(-5000, Math.min(5000, value.offset)) : 0,
      y:Number.isFinite(value.y) ? Math.max(0, value.y) : 0};
  }
  // Browsers can queue many lazy images at once during a jump or a redraw.
  // Share two requests across the list, grid and pickers. Originals are separate.
  function previewLoader() {
    const pending = new Set(), watched = new Set(), active = new Set();
    const observer = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver(entries => {
      for (const {target, isIntersecting} of entries) {
        if (!watched.has(target)) continue;
        if (isIntersecting) pending.add(target);
        else pending.delete(target);
      }
      pump();
    }, {rootMargin:'400px 0px'});
    function forget(img) {
      observer?.unobserve(img);
      watched.delete(img);
      pending.delete(img);
    }
    function watch(img) {
      if (!img.isConnected) return;
      watched.add(img);
      if (observer) observer.observe(img);
      else pending.add(img);
    }
    function pump() {
      for (const img of pending) {
        if (active.size >= 2) break;
        forget(img);
        if (!img.isConnected) continue;
        active.add(img);
        img.onload = img.onerror = event => {
          img.onload = img.onerror = null;
          active.delete(img);
          const retries = Number(img.dataset.retries || 0);
          if (event.type === 'error' && img.isConnected && retries < 3) {
            img.dataset.retries = String(retries + 1);
            setTimeout(() => { watch(img); pump(); }, 1000 * 2 ** retries + Math.random() * 300);
          }
          pump();
        };
        img.src = img.dataset.cardSrc;
      }
    }
    return container => {
      for (const img of watched) if (!img.isConnected) forget(img);
      for (const img of container.querySelectorAll('img[data-card-src]:not([src])')) watch(img);
      pump();
    };
  }
  const api = {mode, chapter, state, reviewOf, noImage, matches, saved, reviewStart, nextPending, remaining, candidates, selectedIds, imageNumber, numberedScene, displayOrder, noneWithCandidates, previewLoader};
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.MaterialView = api;
})(typeof window === 'object' ? window : {});
