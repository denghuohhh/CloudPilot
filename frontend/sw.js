const CACHE_NAME = 'cloudpilot-shell-mp-plugin-controls-bridge-20260619';
const SHELL_ASSETS = [
  '/',
  '/index.html',
  '/assets/style.css?v=mp-plugin-controls-bridge-20260619',
  '/assets/app.js?v=mp-plugin-controls-bridge-20260619',
  '/manifest.webmanifest?v=pwa-1',
  '/assets/icons/cloudpilot.svg?v=pwa-1',
  '/assets/icons/cloudpilot-180.png?v=pwa-1',
  '/assets/icons/cloudpilot-192.png?v=pwa-1',
  '/assets/icons/cloudpilot-512.png?v=pwa-1'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_ASSETS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  const url = new URL(request.url);

  if (request.method !== 'GET' || url.pathname.startsWith('/api/')) {
    return;
  }

  event.respondWith(
    fetch(request)
      .then((response) => {
        const copy = response.clone();
        if (response.ok && url.origin === location.origin) {
          caches.open(CACHE_NAME).then((cache) => cache.put(request, copy));
        }
        return response;
      })
      .catch(() => caches.match(request).then((cached) => cached || caches.match('/index.html')))
  );
});
