// Keeps a copy of the app on the device, so it opens without a connection. FILES and VERSION are filled in by the build.
// It only ever holds the app itself. The journal is kept elsewhere (IndexedDB) and isn't touched here.
// A page that is open keeps running as it is. The new version is used from the next time the app is opened or refreshed.
const CACHE = `journal-${VERSION}`;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then(async (c) => {
    await c.addAll(FILES.map((f) => new Request(f, { cache: "reload" })));
    const page = await (await c.match("/")).text();
    if ([...page.matchAll(/"(\/assets\/[^"]+)"/g)].some(([, f]) => !FILES.includes(f))) throw new Error("The website is being updated. The new version is tried again next time.");
    await self.skipWaiting();
  }));
});
self.addEventListener("activate", (e) => {                // the version before stays, for pages that are still open on it
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k.startsWith("journal-") && k !== CACHE).slice(0, -1).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  if (e.request.method !== "GET" || new URL(e.request.url).origin !== location.origin) return;
  const wanted = e.request.mode === "navigate" ? "/" : e.request, how = { ignoreVary: true };
  e.respondWith(caches.open(CACHE).then((c) => c.match(wanted, how)).then((r) => r ?? caches.match(wanted, how)).then((r) => r ?? fetch(e.request)));
});
