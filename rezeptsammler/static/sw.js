// Minimaler Service Worker: macht die App installierbar (Android-Teilen-Menü).
// Er speichert absichtlich nichts zwischen, damit immer die aktuelle Version geladen wird.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
