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
      const resource = choice.hidden ? '' : '?resource=' + encodeURIComponent(choice.value);
      const response = await Studio.api('/api/material-projects/' + form.elements.project_id.value + '/trello-source' + resource);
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
  const update = () => {
    const n = form.elements.candidate_mode.value === 'single' ? 1 : 2;
    count.max = Math.floor(Number(form.dataset.limit) / n);
    estimate.textContent = count.validity.valid
      ? '最大 ' + (Number(count.value) * n) + ' 枚（' + count.value + 'か所 × ' + n + '案）'
      : '箇所数を1〜' + count.max + 'の範囲で指定してください。';
    text.setCustomValidity(file.files.length && text.value.trim() ? '貼り付けとファイルのどちらか一方を選んでください。'
      : !file.files.length && text.value.trim().length < 100 ? '100文字以上の原稿かファイルが必要です。' : '');
  };
  form.addEventListener('input', update);
  form.addEventListener('change', event => {
    update();
    if (event.target.name === 'candidate_mode' && count.validity.rangeOverflow) {
      count.value = count.max;
      update();
    }
  });
  update();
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
      location.assign(data.redirect);
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
      button.disabled = false;
      button.textContent = '図解の生成を開始';
    }
  });
})();
