// Guarda la app en el teléfono para que abra aunque no haya señal.
// Los datos (INA, viento, avisos) no se guardan acá: siempre se piden nuevos, y la app guarda la última lectura buena por su cuenta.
const VERSION = 'mareas-v4';
const SHELL = ['./', 'index.html', 'config.json', 'html-to-image.js', 'manifest.webmanifest', 'icons/icon-192.png', 'icons/icon-512.png', 'icons/maskable-512.png', 'icons/icon-180.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(VERSION).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== VERSION).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  // Página y archivos propios: primero la red (para tener siempre la última versión), si no hay señal, la copia guardada.
  if (url.origin === location.origin) {
    e.respondWith(
      fetch(req).then(res => {
        if (res.ok) { const copy = res.clone(); caches.open(VERSION).then(c => c.put(req, copy)); }
        return res;
      }).catch(() => caches.match(req, { ignoreSearch: true }).then(r => r || caches.match('index.html')))
    );
    return;
  }
  // Tipografías de Google: se guardan la primera vez.
  if (url.hostname === 'fonts.googleapis.com' || url.hostname === 'fonts.gstatic.com') {
    e.respondWith(
      caches.match(req).then(hit => hit || fetch(req).then(res => {
        const copy = res.clone(); caches.open(VERSION).then(c => c.put(req, copy)); return res;
      }))
    );
  }
  // Todo lo demás (datos del INA, viento, SHN, SMN, Windguru) va directo a la red.
});

// ---------- Avisos al celular ----------
// El servidor de avisos despierta al celular sin mandar texto; acá se pide el texto del aviso y se muestra.
async function endpointHash() {
  const sub = await self.registration.pushManager.getSubscription();
  if (!sub) return '';
  const d = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(sub.endpoint));
  return [...new Uint8Array(d)].map(b => b.toString(16).padStart(2, '0')).join('').slice(0, 32);
}
self.addEventListener('push', e => {
  e.waitUntil((async () => {
    let msg = { title: 'Monitor de mareas - CJNE', body: 'Hay novedades sobre la marea en CJNE. Tocá para ver el detalle.', tag: 'mareas' };
    try {
      const cfg = await (await fetch('config.json?t=' + Date.now(), { cache: 'no-store' })).json();
      if (cfg.push) {
        const r = await fetch(cfg.push.replace(/\/$/, '') + '/mensaje?h=' + await endpointHash(), { cache: 'no-store' });
        if (r.ok) msg = { ...msg, ...(await r.json()) };
      }
    } catch (err) { }
    await self.registration.showNotification(msg.title, {
      body: msg.body, tag: msg.tag, renotify: true, icon: 'icons/icon-192.png', badge: 'icons/icon-192.png',
      vibrate: [200, 100, 200], data: { url: './' }
    });
  })());
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil((async () => {
    const list = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const c of list) { if ('focus' in c) { c.navigate && c.navigate('./'); return c.focus(); } }
    return self.clients.openWindow('./');
  })());
});
