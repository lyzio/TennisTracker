// Only an offline notice is cached. Scores and pages always come from the server.
const CACHE = "tennis-v2";
const FILES = ["/static/offline.html", "/static/style.css"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(FILES)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))));
});

self.addEventListener("fetch", (e) => {
  if (e.request.mode === "navigate") {
    e.respondWith(fetch(e.request).catch(() => caches.match("/static/offline.html")));
  } else if (e.request.url.endsWith("/static/style.css")) {
    e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
  }
});
