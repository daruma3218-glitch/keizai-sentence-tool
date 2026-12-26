'use strict';

// サーバーの再起動と重なった、入口2か所の画面遷移だけ。同じURLの閲覧であってもAPIや認証は対象外。
// ブラウザーの通常の認証・転送を維持し、画面・応答・ログイン情報を保存しない。
self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET' || request.mode !== 'navigate' || request.destination !== 'document') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin || url.search || !['/', '/materials'].includes(url.pathname)) return;
  event.respondWith(openEntry(request));
});

async function openEntry(request) {
  const deadline = performance.now() + 45000;
  let response = await fetch(request);
  for (const delay of [3000, 9000, 18000]) {
    if (![502, 504].includes(response.status) || response.redirected || response.headers.has('Retry-After')) break;
    if (request.signal.aborted || performance.now() + delay > deadline) break;
    await new Promise(resolve => setTimeout(resolve, delay + Math.random() * 500));
    if (request.signal.aborted || performance.now() > deadline) break;
    let next;
    try {
      next = await fetch(request);
    } catch (_) {
      break;
    }
    response.body?.cancel().catch(() => {});
    response = next;
  }
  return response;
}
