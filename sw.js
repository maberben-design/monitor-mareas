// Guarda la app en el teléfono para que abra aunque no haya señal.
// Los datos (INA, viento, avisos) no se guardan acá: siempre se piden nuevos, y la app guarda la última lectura buena por su cuenta.
const VERSION = 'mareas-v20';
const SHELL = ['./', 'index.html', 'config.json', 'html-to-image.js', 'manifest.webmanifest', 'icons/rio-icon-192.png', 'icons/rio-icon-512.png', 'icons/rio-maskable-512.png', 'icons/rio-icon-180.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(VERSION).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k.startsWith('mareas-v') && k !== VERSION).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  // Página y archivos propios: primero la red (para tener siempre la última versión), si no hay señal, la copia guardada.
  if (url.origin === location.origin) {
    e.respondWith(
      // no-cache: siempre se pregunta al servidor si hay una versión nueva (GitHub deja guardar 10 minutos).
      fetch(req, { cache: 'no-cache' }).then(res => {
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
    let msg = { title: 'Monitor de altura del río - CJNE', body: 'Hay novedades sobre la altura del río en CJNE. Tocá para ver el detalle.', tag: 'mareas' };
    let emitido = null;
    try {
      const cfg = await (await fetch('config.json?t=' + Date.now(), { cache: 'no-store' })).json();
      const [m, E] = await Promise.all([
        cfg.push ? fetch(cfg.push.replace(/\/$/, '') + '/mensaje?h=' + await endpointHash(), { cache: 'no-store' }).then(r => r.ok ? r.json() : null).catch(() => null) : null,
        fetch('data/estado.json?t=' + Date.now(), { cache: 'no-store' }).then(r => r.ok ? r.json() : null).catch(() => null)
      ]);
      if (m) msg = { ...msg, ...m };
      if (E && E.ultimo_aviso) emitido = E.ultimo_aviso.emitido || null;
    } catch (err) { }
    if (msg.tag === 'mareas-test') {
      await self.registration.showNotification(msg.title, { body: msg.body, tag: msg.tag, renotify: true, icon: 'icons/rio-icon-192.png', badge: 'icons/rio-icon-192.png', vibrate: [200, 100, 200], data: { url: './' } });
      return;
    }
    await avisar(emitido, msg.title, msg.body);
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

// ---------- Monitoreo en este celular ----------
// Chrome despierta la app cada tantas horas (sincronización periódica). Se leen los datos del robot
// (data/estado.json) y, si hay un aviso nuevo, se muestra la notificación.
async function prefs(p) {
  const c = await caches.open('mareas-prefs');
  if (p) { await c.put('prefs', new Response(JSON.stringify(p))); return p; }
  const r = await c.match('prefs'); return r ? r.json() : {};
}
// Muestra un aviso una sola vez: el aviso al instante y la revisión del celular pueden traer el mismo.
// Si ya se mostró, se reemplaza en silencio (Chrome exige mostrar algo por cada aviso al instante).
let cola = Promise.resolve();
function avisar(emitido, title, body) {
  cola = cola.then(async () => {
    const P = await prefs();
    const visto = emitido && P.visto && Date.parse(emitido) <= Date.parse(P.visto);
    if (emitido && !visto) await prefs({ ...P, visto: emitido });
    await self.registration.showNotification(title, {
      body, tag: 'mareas', renotify: !visto, silent: !!visto,
      icon: 'icons/rio-icon-192.png', badge: 'icons/rio-icon-192.png', vibrate: visto ? undefined : [200, 100, 200], data: { url: './' }
    });
  }).catch(() => {});
  return cola;
}
async function revisar(fondo) {
  const P = await prefs();
  if (!P.on) return;
  const ahora = new Date();
  if (fondo) {
    P.ultimaFondo = ahora.toISOString();
    // Prueba pedida desde la app: confirma que Android despertó la app con la app cerrada.
    if (P.prueba) {
      const hh = new Intl.DateTimeFormat('es-AR', { timeZone: 'America/Argentina/Buenos_Aires', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(ahora);
      await self.registration.showNotification('🧪 Prueba: la revisión automática funciona', {
        body: 'Android revisó el río a las ' + hh + ' con la app cerrada. Así te va a llegar un aviso de crecida.',
        tag: 'mareas-test', icon: 'icons/rio-icon-192.png', badge: 'icons/rio-icon-192.png', vibrate: [200, 100, 200], data: { url: './' }
      });
      P.prueba = null; P.pruebaOk = ahora.toISOString();
    }
    await prefs(P);
  }
  let E = null;
  try { const r = await fetch('data/estado.json?t=' + Date.now(), { cache: 'no-store' }); if (r.ok) E = await r.json(); } catch (e) { }
  const now = new Date().toISOString();
  if (!E) { await prefs({ ...P, ultima: now }); return; }
  const ua = E.ultimo_aviso;
  const nuevo = ua && ua.emitido && (!P.visto || Date.parse(ua.emitido) > Date.parse(P.visto));
  const viejo = Date.now() - Date.parse(E.revisado || E.leido) > 12 * 3600e3;
  if (nuevo) {
    // Se vuelve a mirar dentro de avisar(): quizás el aviso al instante lo mostró recién.
    const P2 = await prefs();
    if (!P2.visto || Date.parse(ua.emitido) > Date.parse(P2.visto))
      await avisar(ua.emitido, ua.texto || 'Monitor de altura del río - CJNE', (ua.cuerpo ? ua.cuerpo + ' ' : '') + 'Tocá para ver el detalle.');
  } else if (viejo && !(P.avisoViejo && Date.now() - Date.parse(P.avisoViejo) < 24 * 3600e3)) {
    await self.registration.showNotification('Monitor de altura del río - CJNE', {
      body: 'El monitor en la nube no actualiza los datos desde hace más de 12 horas. Abrí la app para ver el pronóstico directo del INA.',
      tag: 'mareas-viejo', icon: 'icons/rio-icon-192.png', badge: 'icons/rio-icon-192.png', data: { url: './' }
    });
    P.avisoViejo = now;
  }
  const P3 = await prefs();
  await prefs({ ...P3, ultima: now, avisoViejo: P.avisoViejo || P3.avisoViejo, visto: nuevo && !(P3.visto && Date.parse(P3.visto) >= Date.parse(ua.emitido)) ? ua.emitido : P3.visto });
}
self.addEventListener('periodicsync', e => { if (e.tag === 'mareas') e.waitUntil(revisar(true)); });
self.addEventListener('message', e => { if (e.data === 'revisar') e.waitUntil(revisar()); });
