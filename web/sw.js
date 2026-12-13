// Minimal service worker: makes Briefy installable. It caches nothing, so updates and live data stay fresh.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', () => { /* network as usual */ });
