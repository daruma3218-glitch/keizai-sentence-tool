(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const player = byId('player');
  const play = byId('play');
  const topics = Array.from(document.querySelectorAll('.choices button'));
  const base = document.querySelector('link[rel=canonical]').href;
  const frame = byId('frame');
  const scrub = byId('scrub');
  let clip = null;
  let stop = Infinity;
  let completed = false;
  let animation;
  let current;
  let pending = null;
  let timer;
  const format = seconds => [Math.floor(seconds / 60), Math.floor(seconds % 60)]
    .map(n => String(n).padStart(2, '0')).join(':');
  const keyedTopic = () => topics.find(item => '#' + item.dataset.key === location.hash);

  function show(item) {
    if (current === item) return;
    if (current) current.removeAttribute('aria-current');
    current = item;
    item.setAttribute('aria-current', 'step');
    const {key, page, time, title, tip} = item.dataset;
    byId('stamp').textContent = format(Number(time));
    byId('title').textContent = title;
    byId('tip').textContent = tip;
    byId('page').textContent = 'PDF ' + page + 'ページ ↗';
    byId('page').href = '/howto/manual.pdf#page=' + page;
    byId('practice').href = '/howto/practice#' + key;
  }

  function refresh() {
    const pos = pending ?? player.currentTime;
    scrub.value = pos;
    scrub.setAttribute('aria-valuetext', format(pos));
    byId('elapsed').textContent = format(pos);
    play.textContent = !player.paused ? 'Ⅱ 一時停止'
      : completed || player.ended ? '▶ もう一度'
      : pos > (clip ? Number(clip.dataset.time) : 0) + 0.15 ? '▶ 続きから'
      : clip ? '▶ 手順再生' : '▶ 全編再生';
    byId('play-mode').textContent = !clip ? '全編' : completed ? '手順終了' : 'この手順だけ';
  }

  function seek() {
    if (pending !== null && player.readyState >= 1) {
      const seconds = pending;
      pending = null;
      player.currentTime = seconds;
    }
  }

  function sync() {
    if (pending !== null || player.seeking) return;
    const pos = player.currentTime;
    if (!clip) {
      const active = topics.filter(b => Number(b.dataset.time) <= pos);
      show(active[active.length - 1] || topics[0]);
    } else if (!completed && (pos >= stop || player.ended)) {
      completed = true;
      player.pause();
      // Keep the last frame of the requested step for note taking.
      if (pos >= stop) player.currentTime = stop;
    }
    refresh();
  }

  function watchEnd() {
    cancelAnimationFrame(animation);
    if (clip && !player.paused && !completed) {
      if (player.currentTime >= stop) sync();
      if (!player.paused) animation = requestAnimationFrame(watchEnd);
    }
  }

  function startPlaying() {
    player.play().catch(refresh);
  }

  function visit(item, start) {
    player.pause();
    clip = item || null;
    const next = clip && topics[topics.indexOf(clip) + 1];
    stop = next ? Number(next.dataset.time) - 0.08 : Infinity;
    completed = false;
    show(clip || topics[0]);
    pending = Number(current.dataset.time);
    seek();
    refresh();
    if (start) {
      if (matchMedia('(max-width:850px)').matches) byId('movie').scrollIntoView({block:'start'});
      startPlaying();
    }
  }

  topics.forEach(item => {
    item.dataset.label = item.textContent;
    const time = document.createElement('time');
    time.textContent = format(Number(item.dataset.time));
    item.appendChild(time);
    item.addEventListener('click', () => {
      // Copyable addresses never include account details or a project query.
      history.replaceState(null, '', '/howto#' + item.dataset.key);
      visit(item, true);
    });
  });
  byId('all').addEventListener('click', () => {
    history.replaceState(null, '', '/howto');
    visit(null, true);
  });
  function toggle() {
    if (!player.paused) player.pause();
    else if (completed || player.ended) visit(clip, true);
    else startPlaying();
  }
  play.addEventListener('click', toggle);
  player.addEventListener('click', toggle);
  player.addEventListener('loadedmetadata', () => {
    if (Number.isFinite(player.duration)) scrub.max = player.duration;
    seek();
  });
  player.addEventListener('play', () => { refresh(); watchEnd(); });
  player.addEventListener('pause', refresh);
  ['timeupdate', 'seeked', 'ended'].forEach(e => player.addEventListener(e, sync));
  scrub.addEventListener('input', () => {
    if (clip) history.replaceState(null, '', '/howto');
    clip = null;
    stop = Infinity;
    completed = false;
    pending = scrub.valueAsNumber;
    seek();
    refresh();
  });

  const full = byId('full');
  if (!(document.fullscreenEnabled && frame.requestFullscreen) && !player.webkitEnterFullscreen) {
    full.hidden = true;
  }
  full.addEventListener('click', async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else if (document.fullscreenEnabled && frame.requestFullscreen) await frame.requestFullscreen();
      else player.webkitEnterFullscreen();
    } catch (_) {
      full.hidden = true;
    }
  });
  document.addEventListener('fullscreenchange', () => {
    full.textContent = document.fullscreenElement ? '元に戻す' : '全画面';
  });
  const unavailable = () => {
    byId('controls').hidden = true;
    byId('video-error').hidden = false;
  };
  player.addEventListener('error', unavailable);
  window.addEventListener('hashchange', () => {
    if (location.hash !== '#topics') visit(keyedTopic(), false);
  });
  byId('jump').addEventListener('click', event => {
    event.preventDefault();
    byId('topics').scrollIntoView({block:'start'});
    current.focus({preventScroll:true});
  });

  async function copy(link, label) {
    clearTimeout(timer);
    byId('fallback').hidden = true;
    byId('result').hidden = true;
    try {
      await navigator.clipboard.writeText(link);
      byId('result').textContent = label + 'のURLをコピーしました';
      byId('result').hidden = false;
      timer = setTimeout(() => { byId('result').hidden = true; }, 2600);
    } catch (_) {
      byId('fallback').hidden = false;
      const field = byId('address');
      field.value = link;
      field.focus();
      field.select();
      field.setSelectionRange(0, link.length);
    }
  }
  byId('copy-all').addEventListener('click', () => copy(base, '使い方ページ'));
  byId('copy-step').addEventListener('click', () =>
    copy(base + '#' + current.dataset.key, '「' + current.dataset.label + '」'));
  byId('dismiss').addEventListener('click', () => { byId('fallback').hidden = true; });
  player.controls = false;
  frame.classList.add('ready');
  ['controls', 'copy-all', 'topics', 'step', 'jump'].forEach(id => { byId(id).hidden = false; });
  visit(keyedTopic(), false);
  if (player.error) unavailable();
})();
