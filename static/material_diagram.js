'use strict';
(() => {
  const origin = 'https://zukai.apprendre.jp';
  const root = '/materials/diagram';
  const jobPattern = /^[a-zA-Z0-9_-]{1,128}$/;
  const editor = document.getElementById('diagram-editor');
  const help = document.getElementById('diagram-help');
  const recovery = document.getElementById('diagram-recovery');
  const create = document.getElementById('diagram-new');
  const archive = document.getElementById('diagram-history');
  const status = document.getElementById('diagram-status');
  const direct = document.getElementById('diagram-direct');
  const signin = document.getElementById('diagram-signin');
  let timer;

  function waitForView() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      help.hidden = false;
      recovery.hidden = false;
      status.textContent = '図解との接続を確認できませんでした。';
    }, 12000);
  }
  function selected(link, current) {
    if (current) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  function showView(path, search) {
    const url = path + (search.size ? '?' + search.toString() : '');
    direct.href = signin.href = origin + url;
    selected(create, path === root);
    selected(archive, path === root + '/history');
    create.href = root + (search.has('card') ? '?card=' + search.get('card') : '');
    document.title = (path === root ? '新しい図解' : path === root + '/history' ? '過去の図解' : '図解を編集') + '｜素材スタジオ';
    if (location.pathname + location.search !== url) history.replaceState(null, '', url);
  }
  // The child navigates its own history. The top-level URL mirrors only the
  // current view, never a redirect target or any content from the editor.
  window.addEventListener('message', event => {
    if (event.origin !== origin || event.source !== editor.contentWindow) return;
    const msg = event.data;
    if (!msg || msg.type !== 'diagram-view-v1' || typeof msg.path !== 'string') return;
    const path = msg.path;
    // The history page opens for a cleaned-up job and from the link in the editor. It is in view, so nothing is wrong.
    if (path === '/production-history' || path.startsWith('/production-history/')) {
      clearTimeout(timer);
      help.hidden = recovery.hidden = true;
      return;
    }
    const isJob = path.startsWith(root + '/jobs/') && jobPattern.test(path.slice((root + '/jobs/').length));
    if (!isJob && path !== root && path !== root + '/history') return;
    const search = new URLSearchParams();
    if (path === root && !msg.retry && document.body.dataset.newHere) {
      // 切り替えた後は、枠の中で「新しく作る」を選んだ時も、素材スタジオの画面で作る
      location.assign(root + (/^[a-zA-Z0-9]{8}$/.test(msg.card || '') ? '?card=' + msg.card : ''));
      return;
    }
    if (isJob) {
      if (msg.photo === true) search.set('photo', 'full');
    } else if (path === root && typeof msg.retry === 'string' && jobPattern.test(msg.retry)) {
      search.set('retry', msg.retry);
    } else if (typeof msg.card === 'string' && /^[a-zA-Z0-9]{8}$/.test(msg.card)) {
      search.set('card', msg.card);
    }
    clearTimeout(timer);
    help.hidden = true;
    recovery.hidden = true;
    showView(path, search);
  });
  editor.addEventListener('load', () => {
    waitForView();
    editor.contentWindow.postMessage('diagram-view-request-v1', origin);
  });
  // Never replay POSTs on a timeout. Only a user action can reload the GET.
  document.getElementById('diagram-reload').addEventListener('click', () => location.reload());
  const initial = new URL(editor.dataset.src);
  showView(initial.pathname, initial.searchParams);
  waitForView();
  editor.src = initial.href;
})();
