'use strict';
// Manual review is independent of the current list's filters. No preselection or hidden clear-all.
window.MaterialFlagReview = (() => {
  const $ = id => document.getElementById('fr-' + id);
  function node(tag, text, parent, name) {
    const child = document.createElement(tag);
    child.textContent = text;
    if (name) child.className = name;
    parent.append(child);
    return child;
  }
  // A cached copy of the calling script may not yet pass its shared loader.
  function mount({base, busy, setBusy, flush, refresh, src, loadCards = MaterialView.previewLoader()}) {
    const dialog = document.getElementById('flag-review');
    const endpoint = base + '/flag-review';
    const chosen = new Set(), size = 10;
    let snapshot, mode, page, restore, working = false;
    const date = iso => new Date(iso).toLocaleString('ja-JP', {timeZone:'Asia/Tokyo'});
    function inform(message='', error=false) {
      $('status').dataset.error = error ? 'yes' : 'no';
      $('status').textContent = message;
    }
    function footer() {
      const n = chosen.size;
      const check = mode === 'confirm', undo = mode === 'restore';
      $('apply').hidden = !snapshot || mode === 'history';
      $('apply').disabled = working || (!undo && !n);
      $('apply').textContent = check ? n + '件の印を解除' : undo ? 'この解除を取り消す' : '選んだ場面を確認';
      const outside = snapshot && mode === 'active' ? n - snapshot.items.slice(page*size, (page+1)*size)
        .filter(item => chosen.has(item.no)).length : 0;
      $('selected').textContent = !snapshot || mode === 'history' ? '' : undo ? restore.items.length + '件のメモを戻します' :
        n + '件を選択' + (check ? '' : ' ／ ' + snapshot.items.length + '件') + (outside ? '（別ページに' + outside + '件）' : '');
      $('back').textContent = check || undo ? '選び直す' : '閉じる';
      for (const key of ['active','history','close','back','refresh']) $(key).disabled = working;
    }
    function historyCard(entry, list) {
      const card = node('div','',list,'fr-card');
      node('strong', date(entry.at) + '　' + entry.items.length + '件　' + (entry.own ? 'あなた' : 'ほかの担当者'),card);
      const details = node('details','',card);
      node('summary','解除したメモを見る',details);
      for (const item of entry.items) node('p','場面 ' + item.no + '　' + item.memo,details);
      if (entry.can_restore) {
        const action = node('button','この解除を取り消す',card,'button compact');
        action.type = 'button';
        action.onclick = () => { restore = entry; show('restore'); };
      } else node('p',entry.restored ? '取り消し済み' : !entry.own ? '解除した本人だけが取り消せます。' :
        '解除後に変更があります。場面 ' + entry.blocked.join('・') + ' を個別にご確認ください。',card,'fr-reason');
    }
    function show(target, index=0) {
      mode = target;
      page = index;
      inform();
      const list = $('list');
      list.replaceChildren();
      $('scroll').scrollTop = 0;
      const history = mode === 'history', picking = mode === 'active';
      const rows = history ? snapshot.history : mode === 'restore' ? restore.items :
        picking ? snapshot.items : snapshot.items.filter(item => chosen.has(item.no));
      $('active').setAttribute('aria-pressed',String(picking || mode === 'confirm'));
      $('history').setAttribute('aria-pressed',String(history || mode === 'restore'));
      $('guide').textContent = ({
        active:'この回全体の要修正（ZIPに入るメモを含む）です。画像・指示・メモを確認し、印を外してよい場面だけ選んでください。最大' + snapshot.limit + '件まで選べます。',
        history:'この回でまとめて解除したメモを確認できます。解除後に対象の内容が変わった場合は取り消せません。',
        confirm:'選んだ場面の要修正の印を外します。他の担当者の画面にも反映され、メモは解除履歴に残ります。採用画像・編集指示・コメントは変わりません。',
        restore:'元の要修正の印とメモだけを戻します。現在の採用画像や編集指示は変更しません。'
      })[mode];
      const pages = picking || history;
      $('page').hidden = !pages || rows.length <= size;
      $('prev').disabled = !index;
      $('next').disabled = (index+1)*size >= rows.length;
      $('counter').textContent = (index+1) + ' / ' + Math.ceil(rows.length/size);
      if (!rows.length) node('p',history ? 'まとめて解除した記録はまだありません。' : '要修正の場面はありません。',list);
      for (const row of pages ? rows.slice(index*size, (index+1)*size) : rows) {
        if (history) { historyCard(row,list); continue; }
        const card = node('div','',list,'fr-card');
        const title = '場面 ' + row.no;
        if (!picking) {
          node('strong',title,card);
          node('p',row.memo || row.flag,card,'fr-note');
          continue;
        }
        const label = node('label','',card);
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.value = row.no;
        box.disabled = !!row.reason;
        box.checked = chosen.has(row.no);
        label.append(box);
        box.onchange = () => {
          if (box.checked && chosen.size >= snapshot.limit) {
            box.checked = false;
            inform('一度に選べるのは' + snapshot.limit + '件までです。',true);
            return;
          }
          if (box.checked) chosen.add(row.no); else chosen.delete(row.no);
          footer();
        };
        node('span',title + '　' + ({image:'採用画像',hold:'前の素材を継続',none:'素材なし'}[row.mode] || '要確認'),label);
        node('p',row.flag,card,'fr-note');
        for (const concern of row.concerns) node('p','画像の見直し　' + concern,card,'fr-reason');
        if (row.reason) node('p',row.reason + '。ここでは解除できません。',card,'fr-reason');
        if (row.sentence) node('p',row.sentence,card);
        if (row.note) node('p','編集指示　' + row.note,card);
        for (const note of row.instructions) node('p','編集指示　' + note,card);
        if (row.images.length && !row.reason) {
          const strip = node('div','',card,'fr-images');
          for (const [i,id] of row.images.entries()) {
            const img = document.createElement('img');
            img.alt = title + ' の画像 ' + (i+1);
            img.dataset.cardSrc = src(id);
            strip.append(img);
          }
        }
      }
      // Share the list's two slots and retry policy, even for a full page.
      loadCards(list);
      footer();
    }
    function clearList() {
      const list = $('list');
      list.replaceChildren();
      loadCards(list); // Stop observing detached cards on close or refresh.
    }
    async function load(write=false, history=false) {
      if (working || busy()) return;
      working = true;
      setBusy(true);
      const body = write ? {action:mode === 'restore' ? 'restore' : 'clear',
        reviewed:true, operation:crypto.randomUUID().replaceAll('-',''), version:snapshot.version,
        ...(mode === 'restore' ? {batch:restore.batch} : {numbers:[...chosen]})} : null;
      const count = chosen.size;
      chosen.clear();
      snapshot = null;
      $('page').hidden = true;
      clearList();
      $('guide').textContent = '';
      footer();
      inform(write ? '保存しています…' : '要修正を確認しています…');
      if (!dialog.open) dialog.showModal();
      try {
        if (!write) await flush();
        snapshot = await Studio.api(endpoint,write ? {method:'POST',body:JSON.stringify(body)} : {cache:'no-store'});
        show(history || (write && body.action === 'clear') || (!snapshot.items.length && snapshot.history.length) ? 'history' : 'active');
        if (write) {
          const message = body.action === 'clear' ? count + '件の印を解除しました。次のZIPから反映されます。' : '印とメモを戻しました。';
          inform(message);
          try { await refresh(); } catch (_) { inform(message + ' 一覧は画面を更新してご確認ください。',true); }
        }
      } catch (error) {
        snapshot = null;
        clearList();
        inform((error.message || '読み込めませんでした。') + (write ? ' 再読み込みして解除履歴を確認してください。' : ''),true);
      } finally { working = false; setBusy(false); footer(); }
    }
    for (const id of ['organize-flags','organize-flags-here']) document.getElementById(id).onclick = () => load();
    $('close').onclick = () => dialog.close();
    dialog.addEventListener('cancel',e => { if (working) e.preventDefault(); });
    dialog.addEventListener('close',() => { chosen.clear(); snapshot = restore = null; clearList(); });
    $('active').onclick = () => { chosen.clear(); if (snapshot) show('active'); else load(); };
    $('history').onclick = () => { chosen.clear(); if (snapshot) show('history'); else load(false,true); };
    $('refresh').onclick = () => load(false,mode === 'history');
    $('prev').onclick = () => show(mode,page-1);
    $('next').onclick = () => show(mode,page+1);
    $('back').onclick = () => {
      if (!snapshot || (mode !== 'confirm' && mode !== 'restore')) dialog.close();
      else show(mode === 'restore' ? 'history' : 'active');
    };
    $('apply').onclick = () => {
      if (!snapshot || working) return;
      if (mode === 'active') {
        show('confirm');
        // Keep an accidental double-click on the first step from committing a batch.
        $('apply').disabled = true;
        setTimeout(() => { if (dialog.open && mode === 'confirm' && !working) footer(); },600);
      }
      else if (mode === 'confirm' || mode === 'restore') load(true);
    };
  }
  return {mount};
})();
