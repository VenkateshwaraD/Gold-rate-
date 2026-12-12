// Network-first: always try for fresh rates; fall back to the last saved copy when offline.
const CACHE = "gold-rate-v3";
const SHELL = ["./", "index.html", "manifest.webmanifest", "thresholds.json"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET" || new URL(req.url).origin !== location.origin) return;
  e.respondWith(
    fetch(req)
      .then(res => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then(c => c.put(req.url.split("?")[0], copy));
        }
        return res;
      })
      .catch(() => caches.match(req, {ignoreSearch: true}))
  );
});
