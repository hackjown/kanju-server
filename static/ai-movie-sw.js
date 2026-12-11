// Self-cleaning Service Worker (j8v3): purges all stale SW caches and unregisters itself
// so desktop & mobile browsers always receive the latest cache-busted player bundles.
self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.map((key) => caches.delete(key))))
      .then(() => self.registration.unregister())
      .then(() => self.clients.matchAll({ type: "window" }))
      .then((clients) => {
        clients.forEach((client) => {
          try {
            if (client && "navigate" in client) client.navigate(client.url);
          } catch (_) {}
        });
      })
      .catch(() => undefined),
  );
});
