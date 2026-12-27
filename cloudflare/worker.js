// Servidor de avisos del Monitor de altura del río - CJNE (Cloudflare Workers, plan gratuito).
//
// Qué hace:
//  - Guarda qué celulares activaron los avisos en la app (solo la dirección de envío que da el navegador; ningún dato personal).
//  - Cada 5 minutos mira data/estado.json de la app. Si el robot de GitHub emitió un aviso nuevo, despierta a esos celulares.
//  - La notificación no lleva el texto adentro: el celular, al despertarse, le pide el texto a este servidor (/mensaje).
//    Así no hace falta cifrar nada y la única clave (VAPID) la genera y guarda el propio servidor.
//
// Configuración en Cloudflare (ver INSTRUCCIONES en el README del repositorio):
//  - Un espacio KV vinculado con el nombre SUBS.
//  - Un disparador programado (Cron Trigger) "*/5 * * * *".
//  - Variable opcional APP_URL (por defecto la app en GitHub Pages).

const DEFAULT_APP = "https://maberben-design.github.io/monitor-mareas/";
const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET,POST,OPTIONS", "Access-Control-Allow-Headers": "Content-Type" };

const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...CORS } });
const b64u = buf => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const b64uStr = s => b64u(new TextEncoder().encode(s));
async function hash(s) { const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s)); return [...new Uint8Array(d)].map(b => b.toString(16).padStart(2, "0")).join("").slice(0, 32); }
const appUrl = env => (env.APP_URL || DEFAULT_APP).replace(/\/?$/, "/");

// ---------- clave VAPID: se crea sola la primera vez y queda guardada en KV ----------
async function vapid(env) {
  let v = await env.SUBS.get("vapid", "json");
  if (!v) {
    const k = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
    v = { priv: await crypto.subtle.exportKey("jwk", k.privateKey), pub: b64u(await crypto.subtle.exportKey("raw", k.publicKey)) };
    await env.SUBS.put("vapid", JSON.stringify(v));
  }
  return v;
}

async function vapidHeader(env, endpoint) {
  const v = await vapid(env);
  const key = await crypto.subtle.importKey("jwk", v.priv, { name: "ECDSA", namedCurve: "P-256" }, false, ["sign"]);
  const head = b64uStr(JSON.stringify({ typ: "JWT", alg: "ES256" }));
  const body = b64uStr(JSON.stringify({ aud: new URL(endpoint).origin, exp: Math.floor(Date.now() / 1000) + 12 * 3600, sub: appUrl(env) }));
  const sig = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, key, new TextEncoder().encode(head + "." + body));
  return `vapid t=${head}.${body}.${b64u(sig)}, k=${v.pub}`;
}

// Despierta un celular (push sin contenido). Devuelve false si la suscripción ya no existe.
async function push(env, endpoint) {
  const r = await fetch(endpoint, { method: "POST", headers: { Authorization: await vapidHeader(env, endpoint), TTL: "43200", Urgency: "high", "Content-Length": "0" } });
  return !(r.status === 404 || r.status === 410);
}

async function allSubs(env) {
  const out = []; let cursor;
  do {
    const page = await env.SUBS.list({ prefix: "sub:", cursor });
    for (const k of page.keys) if (k.metadata && k.metadata.e) out.push({ key: k.name, e: k.metadata.e });
    cursor = page.list_complete ? null : page.cursor;
  } while (cursor);
  return out;
}

async function estado(env) {
  const r = await fetch(appUrl(env) + "data/estado.json?t=" + Date.now(), { cf: { cacheTtl: 0 } });
  if (!r.ok) throw new Error("estado.json: HTTP " + r.status);
  return r.json();
}

// Revisión: si hay un aviso nuevo del robot, se despierta a todos los suscriptos.
async function check(env) {
  const E = await estado(env), ua = E.ultimo_aviso;
  if (!ua || !ua.emitido) return { enviado: 0, motivo: "sin avisos emitidos" };
  const last = await env.SUBS.get("last");
  if (!last) { await env.SUBS.put("last", ua.emitido); return { enviado: 0, motivo: "primera revisión: se toma el último aviso como ya enviado" }; }
  if (Date.parse(ua.emitido) <= Date.parse(last)) return { enviado: 0, motivo: "sin aviso nuevo" };
  await env.SUBS.put("last", ua.emitido);
  const subs = await allSubs(env); let ok = 0, gone = 0;
  await Promise.all(subs.map(async s => {
    try { if (await push(env, s.e)) ok++; else { gone++; await env.SUBS.delete(s.key); } } catch (e) { /* se reintenta en el próximo aviso */ }
  }));
  return { enviado: ok, borrados: gone, aviso: ua.texto };
}

async function mensaje(env, h) {
  if (h) {
    const t = await env.SUBS.get("test:" + h);
    if (t) { await env.SUBS.delete("test:" + h); return { title: "✅ Avisos funcionando", body: "Así te va a llegar cada aviso de crecida en CJNE.", tag: "mareas-test" }; }
  }
  try {
    const E = await estado(env), ua = E.ultimo_aviso;
    if (ua && ua.texto) return { title: ua.texto, body: (ua.cuerpo ? ua.cuerpo + " " : "") + "Tocá para ver el detalle.", tag: "mareas" };
  } catch (e) { }
  return { title: "Monitor de altura del río - CJNE", body: "Hay novedades sobre la altura del río en CJNE. Tocá para ver el detalle.", tag: "mareas" };
}

async function endpointFrom(req) {
  const b = await req.json().catch(() => ({}));
  const e = (b && (b.endpoint || (b.subscription && b.subscription.endpoint))) || "";
  if (!/^https:\/\/[^\s]+$/.test(e) || e.length > 1000) throw new Error("suscripción inválida");
  // Solo servicios de notificaciones de los navegadores (Chrome/Android, Firefox, Safari/iPhone, Edge).
  const host = new URL(e).hostname;
  if (!/(^|\.)(fcm\.googleapis\.com|push\.services\.mozilla\.com|push\.apple\.com|notify\.windows\.com)$/.test(host)) throw new Error("servicio de notificaciones no reconocido");
  return e;
}

export default {
  async fetch(req, env) {
    if (req.method === "OPTIONS") return new Response(null, { headers: CORS });
    const u = new URL(req.url);
    try {
      if (u.pathname === "/vapid") return json({ key: (await vapid(env)).pub });
      if (u.pathname === "/subscribe" && req.method === "POST") {
        const e = await endpointFrom(req);
        await env.SUBS.put("sub:" + await hash(e), "", { metadata: { e } });
        return json({ ok: true });
      }
      if (u.pathname === "/unsubscribe" && req.method === "POST") {
        const e = await endpointFrom(req);
        await env.SUBS.delete("sub:" + await hash(e));
        return json({ ok: true });
      }
      if (u.pathname === "/test" && req.method === "POST") {
        const e = await endpointFrom(req), h = await hash(e);
        if (!(await env.SUBS.getWithMetadata("sub:" + h)).metadata) return json({ ok: false, error: "este celular no tiene los avisos activados" }, 404);
        await env.SUBS.put("test:" + h, "1", { expirationTtl: 300 });
        const alive = await push(env, e);
        if (!alive) await env.SUBS.delete("sub:" + h);
        return json({ ok: alive });
      }
      if (u.pathname === "/mensaje") return json(await mensaje(env, u.searchParams.get("h")));
      if (u.pathname === "/check" && req.method === "POST") return json(await check(env));
      if (u.pathname === "/") {
        const n = (await allSubs(env)).length;
        return json({ servicio: "Avisos del Monitor de altura del río - CJNE", suscriptos: n, ultimo_enviado: await env.SUBS.get("last") });
      }
      return json({ error: "no existe" }, 404);
    } catch (e) {
      return json({ error: String(e && e.message || e) }, 400);
    }
  },
  async scheduled(event, env, ctx) {
    ctx.waitUntil(check(env).catch(e => console.error(e)));
  },
};
