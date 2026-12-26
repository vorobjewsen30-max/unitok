// Cache only public visual assets. Personal pages, credentials and media stay off disk here.
const CACHE = "unitok-visuals-1";
self.addEventListener("install", (e) =>
  e.waitUntil(
    caches
      .open(CACHE)
      .then((c) => c.addAll(["/static/icon.svg", "/static/manrope.ttf"]))
      .then(() => self.skipWaiting()),
  ),
);
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (e) => {
  const u = new URL(e.request.url);
  if (u.origin === location.origin && ["/static/icon.svg", "/static/manrope.ttf"].includes(u.pathname)) {
    e.respondWith(caches.match(e.request).then((found) => found || fetch(e.request)));
  }
});
