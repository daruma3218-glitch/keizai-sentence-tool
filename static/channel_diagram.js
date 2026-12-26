'use strict';
(() => {
  const search = document.querySelector('#diagram-search');
  search?.addEventListener('input', () => {
    let matches = 0;
    const terms = search.value.normalize('NFKC').toLowerCase().trim().split(/\s+/);
    document.querySelectorAll('[data-entry]').forEach(row => {
      const text = row.dataset.entry.normalize('NFKC').toLowerCase();
      row.hidden = !terms.every(term => text.includes(term));
      if (!row.hidden) matches++;
    });
    document.querySelector('#diagram-empty').hidden = !!matches;
  });
  const form = document.getElementById('diagram-form');
  if (!form) return;
  const count = form.elements.target_count;
  const estimate = document.getElementById('estimate');
  const errorBox = document.getElementById('diagram-error');
  const button = form.querySelector('button[type=submit]');
  const text = form.elements.manuscript_text;
  const file = form.elements.manuscript_file;
  const clear = document.getElementById('diagram-clear');
  const source = document.getElementById('diagram-source');
  const chooseText = document.getElementById('choose-text');
  const chooseFile = document.getElementById('choose-file');
  const step = document.getElementById('diagram-step');
  const remaining = document.getElementById('diagram-remaining');
  const next = document.getElementById('checkOptions');
  let selectedSource = '';
  // 両方に原稿があれば本人が選ぶ。使わない欄は値を残したまま送信から外す。
  function updateSource() {
    const hasFile = file.files.length > 0;
    const chars = Array.from(text.value.trim()).length;
    const both = hasFile && chars > 0;
    if (!both) selectedSource = '';
    file.disabled = selectedSource === 'text';
    text.disabled = selectedSource === 'file';
    clear.hidden = !hasFile;
    source.hidden = !both;
    chooseText.setAttribute('aria-pressed', String(file.disabled));
    chooseFile.setAttribute('aria-pressed', String(text.disabled));
    const undecided = both && !selectedSource;
    const missing = hasFile && !file.disabled ? 0 : Math.max(0, 100 - chars);
    text.setCustomValidity(undecided ? '本文かファイルを選んでください。'
      : missing ? '100文字以上の原稿かファイルが必要です。' : '');
    step.hidden = undecided || (!hasFile && !chars);
    remaining.textContent = missing && chars ? 'あと' + missing + '文字' : '';
    next.hidden = undecided || missing > 0;
  }
  clear.addEventListener('click', () => {
    file.value = '';
    updateSource();
    text.focus();
  });
  chooseText.addEventListener('click', () => { selectedSource = 'text'; updateSource(); });
  chooseFile.addEventListener('click', () => { selectedSource = 'file'; updateSource(); });
  const read = document.getElementById('read-card');
  read?.addEventListener('click', async () => {
    const choice = document.getElementById('card-choice');
    const status = document.getElementById('card-status');
    if (text.value.trim() || file.files.length) {
      status.textContent = '入力済みの原稿を残しました。カードから入れ直すには原稿欄を空にしてください。';
      return;
    }
    read.disabled = true;
    status.textContent = '原稿を確認中…';
    try {
      // 案件がまだ無いカードは、チャンネルとカードの番号で読む
      const project = form.elements.project_id?.value, query = new URLSearchParams(
        project ? {} : {channel:form.elements.channel_id.value, card:form.elements.card.value});
      if (!choice.hidden) query.set('resource', choice.value);
      const response = await Studio.api((project ? '/api/material-projects/' + project + '/trello-source' : '/api/material-trello-source') + '?' + query);
      if (!response.ok) throw new Error(response.error);
      if (response.manuscript && response.text) {
        if (text.value.trim() || file.files.length) throw new Error('入力した原稿を残しました。');
        text.value = response.text;
        status.textContent = '原稿を読み込みました。内容を確認してから生成してください。';
        update();
      } else if (response.choices?.length) {
        choice.replaceChildren(...response.choices.map(c => new Option(c.label, c.url)));
        choice.hidden = false;
        status.textContent = '原稿を選んで、もう一度「案件カードから原稿を読む」を押してください。';
      } else status.textContent = '原稿が見つかりませんでした。本文を貼り付けてください。';
    } catch (error) {
      status.textContent = error.message;
    } finally {
      read.disabled = false;
    }
  });
  // 前回の画像の指示（このブラウザー・チャンネルごと。素材をまとめて作る画面と同じ置き場所・使えない環境では何もしない）
  const hint = form.elements.extra_instructions, lastHint = document.getElementById('last-hint');
  const hintKey = 'sozai.lastInstructions.v1.' + form.elements.channel_id?.value;
  const last = () => { try { return localStorage.getItem(hintKey) || ''; } catch (_) { return ''; } };
  const offerHint = () => {
    if (!lastHint) return;
    lastHint.hidden = !last() || last() === hint.value.trim();
    lastHint.title = last();
  };
  document.getElementById('restore-hint')?.addEventListener('click', () => { hint.value = last(); offerHint(); hint.focus(); });
  // 1か所あたりの最大の枚数。型違いは、チャンネルによって2案か、2〜3案
  const modes = form.elements.candidate_mode;
  const perPlace = () => Number(Array.from(modes).find(item => item.checked).dataset.images);
  const update = () => {
    const n = perPlace();
    offerHint();
    count.max = Math.floor(Number(form.dataset.limit) / n);
    estimate.textContent = count.validity.valid
      ? '最大 ' + (Number(count.value) * n) + ' 枚（' + count.value + 'か所 × ' + (n === 3 ? '2〜3' : n) + '案）'
      : '箇所数を1〜' + count.max + 'の範囲で指定してください。';
    updateSource();
  };
  let wanted = 0;  // 上限に合わせて減らす前の箇所数。案の出し方を戻したら、この数へ戻す（数を打ち直したら忘れる）
  form.addEventListener('input', event => {
    if (event.target === count) wanted = 0;
    update();
  });
  form.addEventListener('change', event => {
    update();
    if (event.target.name !== 'candidate_mode') return;
    if (count.validity.rangeOverflow) wanted ||= Number(count.value);
    if (!wanted) return;
    count.value = Math.min(wanted, Number(count.max));
    if (wanted <= Number(count.max)) wanted = 0;
    update();
  });
  update();
  if (read?.dataset.auto && !text.value.trim() && !file.files.length) read.click();  // 図解スタジオと同じ：カードから開いたら、原稿を入れておく
  // 同じ内容のまま押し直しても、同じ回が2つできないようにする番号。部品が届かなかった時は、番号なしで今までどおり送る
  const startKeys = window.StartKey ? StartKey.create() : {of: () => '', clear() {}};
  window.addEventListener('pageshow', event => {
    if (event.persisted) {  // 「戻る」で送った時のままの画面が戻ったら、また押せるようにする（次に押した時は、新しい回として始める）
      startKeys.clear();
      button.disabled = false;
      button.textContent = '図解の生成を開始';
    }
    update();  // 読み直して戻った時は、ブラウザーが後から原稿と設定を欄へ戻す。押せるかと枚数を、欄の中身に合わせ直す
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (button.disabled || !form.reportValidity()) return;
    button.disabled = true;
    button.textContent = '原稿と設定を確認中…';
    errorBox.hidden = true;
    try {
      const body = new FormData(form);
      body.set('start_key', startKeys.of(body));
      const data = await Studio.api('/start', {method:'POST', body});
      if (hint?.value.trim()) {
        try { localStorage.setItem(hintKey, hint.value.trim()); } catch (_) { /* 覚えられなくても生成は続ける */ }
      }
      location.assign(data.redirect);
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
      button.disabled = false;
      button.textContent = '図解の生成を開始';
    }
  });
})();
