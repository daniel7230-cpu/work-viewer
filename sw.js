// 앱 파일만 저장합니다(자료는 여기에 들어가지 않음). 새 파일을 먼저 받고, 인터넷이 없으면 저장해 둔 것을 씁니다.
const NAME = 'ops-tab-737d0c007d';
const FILES = ['./', 'index.html', 'tablet.js', 'worker.js', 'boot.py', 'app.py', 'manifest.json', 'icon-192.png', 'icon-512.png', 'Pretendard-Regular.woff2', 'Pretendard-Bold.woff2'];
const PYTHON = 'https://cdn.jsdelivr.net/pyodide/';
self.addEventListener('install', event => {
  event.waitUntil(caches.open(NAME).then(cache => cache.addAll(FILES)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k.startsWith('ops-tab-') && k !== NAME).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
const keep = (request, response) => {
  if (response.ok) { const copy = response.clone(); caches.open(NAME).then(cache => cache.put(request, copy)); }
  return response;
};
self.addEventListener('fetch', event => {
  const request = event.request, url = new URL(request.url);
  if (request.method !== 'GET') return;
  if (request.url.startsWith(PYTHON)) {   // 판이 고정돼 있어 한 번 받으면 다시 받지 않음
    event.respondWith(caches.match(request).then(found => found || fetch(request).then(r => keep(request, r))));
  } else if (url.origin === self.location.origin) {
    event.respondWith(fetch(request, {cache: 'no-cache'}).then(r => keep(request, r))
      .catch(() => caches.match(request, {ignoreSearch: true}).then(found => found || Response.error())));
  }
});
