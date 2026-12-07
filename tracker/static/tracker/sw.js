// Network first, so data is never stale while online; the last copy is the offline fallback.
const CACHE = "slowtide-v10";
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil((async () => {
  for (const name of await caches.keys()) if (name !== CACHE) await caches.delete(name);
  await self.clients.claim();
})()));
const PAGES = [/^\/$/, /^\/day\/[\d-]+\/$/, /^\/trends\//, /^\/calendar\//, /^\/plan\/$/, /^\/more\/$/, /^\/more\/tour\/$/];
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || e.request.headers.has("HX-Request")) return;
  if (!url.pathname.startsWith("/static/") && !PAGES.some((p) => p.test(url.pathname))) return;
  e.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const fresh = await fetch(e.request);
      // A redirect means the login page: never store that as if it were the real one.
      if (fresh.ok && !fresh.redirected) e.waitUntil(cache.put(e.request, fresh.clone()));
      return fresh;
    } catch {
      return (await cache.match(e.request)) ?? (e.request.mode === "navigate" ? await cache.match("/") : undefined)
        ?? new Response("You're offline and this page isn't saved on this phone yet.", { status: 503, headers: { "Content-Type": "text/plain" } });
    }
  })());
});
