// 앱 화면 파일만 저장합니다. 새 파일을 먼저 받고, 인터넷이 없을 때 저장해 둔 화면을 씁니다.
// 일정앱에서 받은 자료는 다른 주소라서 여기에 저장되지 않습니다.
const NAME = 'work-viewer-6';
const FILES = ['./', 'index.html', 'app.js', 'issues.js', 'safety.js', 'notes.js', 'manifest.json', 'icon-192.png', 'icon-512.png'];

self.addEventListener('install', event => {
  event.waitUntil(caches.open(NAME).then(cache => cache.addAll(FILES)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k.startsWith('work-viewer-') && k !== NAME).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET' || new URL(request.url).origin !== self.location.origin) return;
  event.respondWith(fetch(request, { cache: 'no-cache' }).then(response => {
    if (response.ok) {
      const copy = response.clone();
      caches.open(NAME).then(cache => cache.put(request, copy));
    }
    return response;
  }).catch(() => caches.match(request, { ignoreSearch: true }).then(found => found || Response.error())));
});
