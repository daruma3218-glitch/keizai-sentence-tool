'use strict';
// 届かなかった時の知らせ（ブラウザーの英語の文を、そのまま見せない）
const unreachable = error => error?.name === 'AbortError' ? error :
  new Error(error?.name === 'TimeoutError' ? '時間内に返事が届きませんでした。' : '通信できませんでした。つながりを確かめて、もう一度お試しください。');
window.Studio = {
  // 送って返事を受け取る。通信切れとログイン切れは、次にすることの分かる日本語の誤りにする
  async reach(send) {
    let response;
    try { response = await send(); } catch (error) { throw unreachable(error); }
    if (response.type === 'opaqueredirect') {
      // 入口（Cloudflare）のログインが切れると、ログインの画面へ転送される。そのまま追うと「通信できません」としか分からない
      const error = new Error('ログインが切れました。別のタブで素材スタジオを開いてログインし直すと、この画面のまま続けられます。');
      error.status = 401;
      throw error;
    }
    return response;
  },
  async api(url, options = {}) {
    const {poll, timeout, ...init} = options;
    if (timeout && window.AbortSignal?.timeout) init.signal = AbortSignal.timeout(timeout);  // 返事の来ない回線で待ち続けない
    const headers = {'X-Material-CSRF':document.querySelector('meta[name="material-csrf"]').content, ...(init.headers || {})};
    if (typeof init.body === 'string') headers['Content-Type'] = 'application/json';
    // poll: 時間のかかる操作は「受け付け → 問い合わせ」で待つ（新しい入口は応答を約100秒しか待たないため・studio_operation.js）
    const response = await this.reach(() => poll && window.StudioOperation
      ? StudioOperation.fetch(url, {...init, headers})
      : fetch(url, {...init, headers, credentials:'same-origin', redirect:'manual'}));
    const data = await response.json().catch(error => {
      if (error?.name === 'SyntaxError') return {};  // JSON ではない返事（中継のエラー画面など）
      throw unreachable(error);
    });
    if (!response.ok) {
      const error = new Error(data.error || (response.status === 503 ? 'サーバーを更新しています。少し待って読み込み直してください。' : '読み込みに失敗しました。再読み込みしてください。'));
      error.status = response.status;
      error.code = data.code;
      error.current = data.current;
      error.operationFinished = response.operationFinished === true ||
        (response.status === 507 && data.code === 'material_storage_full');
      throw error;
    }
    return data;
  },
  // 少し待てば通る失敗か（スタジオの入れ替え中・通信切れ・ログイン切れ）。保存を自動で送り直してよい
  willRecover(error) {
    return !error.status || [401, 408, 429, 502, 503, 504].includes(error.status) || error.status >= 520 && error.status <= 530;
  },
  showStorage(storage) {
    const banner = document.getElementById('storage-notice');
    if (!banner || !storage || typeof storage.message !== 'string') return;
    banner.dataset.level = storage.level;
    if (banner.textContent !== storage.message) banner.textContent = storage.message;
    banner.hidden = !storage.message;
  },
  notice(message, error = false) {
    const element = document.getElementById('notice');
    element.textContent = message;
    element.classList.toggle('error', error);
    element.hidden = false;
    clearTimeout(this.noticeTimer);
    this.noticeTimer = setTimeout(() => { element.hidden = true; }, error ? 12000 : 5000);
  },
  escape(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  }
};
// 数の欄を選んだまま輪を回しても、数を変えない（画面を送るつもりで、箇所数や最初の番号が変わってしまう）
document.addEventListener('wheel', event => {
  if (event.target === document.activeElement && event.target.type === 'number') event.target.blur();
}, {passive:true});
document.querySelectorAll('[data-studio-status]').forEach(element => StudioStatus.apply(element, element.dataset.studioStatus));
