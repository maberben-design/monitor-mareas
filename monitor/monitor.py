#!/usr/bin/env python3
"""Robot del Monitor de altura del río - CJNE.

Corre en GitHub Actions cada 30 minutos. Lee el INA (pronóstico y medido en San Fernando),
el SHN (avisos de crecida del Río de la Plata), el SMN (feed oficial de alertas CAP) y el viento
(Open-Meteo); aplica las mismas reglas que la tarea programada "Monitor de altura del río - CJNE";
deja todo en data/estado.json para la app y, si hay que avisar, manda el aviso al canal de Telegram.

Solo usa la biblioteca estándar de Python.
Variables de entorno (secretos del repositorio):
  TELEGRAM_TOKEN  token del bot que publica en el canal
  TELEGRAM_CHAT   el canal, por ejemplo @mareas_cjne
  TELEGRAM_LINK   (opcional) link para unirse, por ejemplo https://t.me/mareas_cjne
  APP_URL         (opcional) dirección de la app, se agrega al pie de cada aviso
"""
import json, math, os, re, sys, time, html
import urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

# ---------------- reglas (las mismas de la tarea programada y de la app) ----------------
OFF, FA, FB = 0.40, 1.17, 0.68          # CJNE = máx(SF + 0,40 ; 1,17 + 0,68 × SF)
THR, RED = 3.00, 3.50                   # umbral del usuario y rojo, en CJNE
LAG = timedelta(hours=1)                # CJNE llega 1 hora después que San Fernando
BAJA_BRUSCA = 0.80                      # m en 3 h en San Fernando: bajada brusca (la marea normal llegó a bajar 0,54 m en 3 h)
H = timedelta(hours=1)
ART = timezone(timedelta(hours=-3))
DIAS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]

def cj(v): return max(v + OFF, FA + FB * v)
def es_regla(v): return v + OFF >= FA + FB * v

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
ESTADO = os.path.join(DATA, "estado.json")
AVISO = os.path.join(DATA, "ultimo_aviso.json")

UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36 MonitorMareasCJNE"

def get(url, timeout=30, tries=2):
    err = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode(r.headers.get_content_charset() or "utf-8", "replace")
        except Exception as e:
            err = e
            if i + 1 < tries: time.sleep(5)
    raise err

def get_json(url, **k): return json.loads(get(url, **k))

def iso(t): return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def ut(s): return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None
def loc(t): return t.astimezone(ART)
def dia(t): t = loc(t); return f"{DIAS[t.weekday()]} {t:%d/%m}"
def hm(t): return f"{loc(t):%H:%M}"
def m(v): return f"{v:.2f}".replace(".", ",") + " m"
def cm(v): return f"{round(abs(v) * 100)} cm"

def at(arr, t):
    """Interpola una serie [(t, v)]; fuera de la serie no hay valor."""
    if not arr or t < arr[0][0] or t > arr[-1][0]: return float("nan")
    for i in range(1, len(arr)):
        if arr[i][0] >= t:
            (ta, a), (tb, b) = arr[i - 1], arr[i]
            f = 0 if tb == ta else (t - ta) / (tb - ta)
            return a + (b - a) * max(0, min(1, f))
    return float("nan")

# ---------------- fuentes ----------------
INA = "https://alerta.ina.gob.ar/a5"

def ina_prono(now):
    t1 = now.replace(minute=0, second=0, microsecond=0) - 3 * H
    url = f"{INA}/sim/calibrados/432/corridas/last?series_id=26202&includeProno=true&group_by_qualifier=true&timestart={iso(t1)}&timeend={iso(t1 + 76 * H)}"
    raw = get_json(url, timeout=45)
    S = {}
    for s in raw.get("series") or []:
        q = s.get("qualifier") or "main"
        pts = []
        for p in s.get("pronosticos") or []:
            t, v = (p[0], p[2]) if isinstance(p, list) else (p.get("timestart"), p.get("valor"))
            try:
                v = float(v)
                if math.isfinite(v): pts.append((ut(t), v))
            except (TypeError, ValueError):
                pass
        S[q] = sorted(pts)
    if not S.get("main"): raise RuntimeError("la corrida no trae la serie central")
    return ut(raw["forecast_date"]), S

def ina_medido(now):
    url = f"{INA}/getObservaciones?tipo=puntual&series_id=52&timestart={iso(now - 24 * H)}&timeend={iso(now)}"
    out = []
    for o in get_json(url, timeout=45):
        try:
            v = float(o["valor"])
            if math.isfinite(v): out.append((ut(o["timestart"]), v))
        except (TypeError, ValueError, KeyError):
            pass
    return sorted(out)

def texto(h):
    h = re.sub(r"<br\s*/?>|</p>|</tr>", " ", h or "", flags=re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h))).strip()

def shn_parse(title, desc_html, sent, src):
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", desc_html or "", flags=re.I | re.S):
        cells = [texto(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.I | re.S)]
        if len(cells) >= 4 and not re.match(r"^Puerto$", cells[0], re.I): rows.append(cells)
    sf = next((r for r in rows if re.search(r"San Fernando", r[0], re.I)), None)
    body = texto(desc_html)
    none = (not title) or bool(re.search(r"NO HAY NING", f"{title} {body}", re.I))
    cese = (not none) and bool(re.search(r"\bCESE\b", title, re.I))
    vig = (not none) and (not cese) and bool(re.search(r"AVISO|ALERTA", title, re.I))
    sfo = None
    if sf:
        try: sfo = {"h": float(sf[1].replace(",", ".")), "hora": sf[2], "fecha": sf[3]}
        except ValueError: sfo = None
    # Avisos por bajante (regla del usuario del 27/12/2026): se distinguen de los de crecida por el título.
    tipo = "bajante" if re.search(r"BAJANTE", title or "", re.I) else "crecida"
    return {"estado": "hay" if vig else "sin", "vigente": vig, "none": none, "cese": cese, "tipo": tipo,
            "title": title, "desc": body[:900], "sf": sfo, "sent": sent, "src": src}

def shn():
    fails = []
    for url in ("https://www.hidro.gob.ar/RSS/AACrioplarss.asp", "https://www.hidro.gov.ar/RSS/AACrioplarss.asp"):
        try:
            t = get(url, timeout=30)
            if not re.search(r"<rss|<channel", t, re.I): raise RuntimeError("respuesta inesperada")
            x = ET.fromstring(t.encode("utf-8"))
            it = x.find(".//item")
            if it is None: return shn_parse("", "", "", "RSS del SHN")
            title = re.sub(r"^SHN\s*-\s*Avisos, Alertas y Ceses del Río de la Plata\s*-\s*", "", (it.findtext("title") or "").strip(), flags=re.I)
            return shn_parse(title, it.findtext("description") or "", it.findtext("pubDate") or "", "RSS del SHN")
        except Exception as e:
            fails.append(f"{url.split('/')[2]}: {e}")
    for url in ("https://www.hidro.gov.ar/oceanografia/AACRIOPLA.asp", "https://www.hidro.gob.ar/oceanografia/AACRIOPLA.asp"):
        try:
            t = get(url, timeout=30)
            art = re.search(r"<article.*?</article>", t, re.I | re.S)
            if not art: raise RuntimeError("respuesta inesperada")
            a = art.group(0)
            hd = next((h for h in re.findall(r"<h[23][^>]*>(.*?)</h[23]>", a, re.I | re.S) if re.search(r"AVISO|ALERTA|CESE|NO HAY", texto(h), re.I)), "")
            return shn_parse(texto(hd), a, "", "página del SHN")
        except Exception as e:
            fails.append(f"página {url.split('/')[2]}: {e}")
    raise RuntimeError("; ".join(fails))

PTS = [(-34.60, -58.38, "Ciudad de Buenos Aires"), (-34.44, -58.56, "San Fernando"), (-34.42, -58.58, "Tigre"),
       (-34.35, -58.79, "Escobar"), (-34.30, -58.62, "islas frente a CJNE")]

def in_poly(lat, lon, poly):
    c = False; j = len(poly) - 1
    for i in range(len(poly)):
        yi, xi = poly[i]; yj, xj = poly[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi: c = not c
        j = i
    return c

def local(tag): return tag.rsplit("}", 1)[-1]

def smn(now):
    for intento in range(3):
        t = get("https://ssl.smn.gob.ar/CAP/AR.php", timeout=30)
        if re.search(r"<rss|<channel", t, re.I): break
        time.sleep(10)
    else:
        raise RuntimeError("respuesta inesperada (" + re.sub(r"\s+", " ", texto(t))[:80] + ")")
    links = [l.strip() for l in re.findall(r"<item>.*?<link>(.*?)</link>", t, re.S)]
    out, bad = [], 0
    def one(u):
        x = ET.fromstring(get(u, timeout=20).encode("utf-8"))
        res = []
        for info in [e for e in x.iter() if local(e.tag) == "info"]:
            g = lambda n: next((e.text or "" for e in info.iter() if local(e.tag) == n), "")
            polys = []
            for pg in [e for e in info.iter() if local(e.tag) == "polygon"]:
                try: polys.append([tuple(map(float, q.split(","))) for q in (pg.text or "").split()])
                except ValueError: pass
            hit = [p[2] for p in PTS if any(in_poly(p[0], p[1], pl) for pl in polys)]
            ex = ut(g("expires")) if g("expires") else None
            if hit and ex and ex > now:
                res.append({"ev": g("event"), "hd": g("headline"), "on": iso(ut(g("onset"))) if g("onset") else iso(now),
                            "ex": iso(ex), "sev": g("severity"), "where": ", ".join(hit), "desc": g("description")[:400]})
        return res
    with ThreadPoolExecutor(8) as ex:
        for f in [ex.submit(one, u) for u in links]:
            try: out += f.result()
            except Exception: bad += 1
    if bad and not out and bad == len(links): raise RuntimeError(f"no se pudo leer ninguna de las {len(links)} alertas")
    return {"items": out, "n": len(links), "bad": bad}

DIRS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSO", "SO", "OSO", "O", "ONO", "NO", "NNO"]
NOMBRE = {"N": "Norte", "NNE": "Norte-noreste", "NE": "Noreste", "ENE": "Este-noreste", "E": "Este", "ESE": "Este-sudeste",
          "SE": "Sudeste", "SSE": "Sur-sudeste", "S": "Sur", "SSO": "Sur-sudoeste", "SO": "Sudoeste", "OSO": "Oeste-sudoeste",
          "O": "Oeste", "ONO": "Oeste-noroeste", "NO": "Noroeste", "NNO": "Norte-noroeste"}
def dir_name(g): return DIRS[round(((g % 360) + 360) % 360 / 22.5) % 16]

def viento(now):
    j = get_json("https://api.open-meteo.com/v1/forecast?latitude=-34.32&longitude=-58.74&hourly=wind_speed_10m,wind_direction_10m,wind_gusts_10m"
                 "&current=wind_speed_10m,wind_direction_10m,wind_gusts_10m&wind_speed_unit=kmh&timezone=UTC&forecast_days=4")
    h = j["hourly"]; days = {}
    for i, t in enumerate(h["time"]):
        tt = ut(t + ":00Z" if len(t) == 16 else t + "Z")
        if tt < now - 3 * H: continue
        days.setdefault(dia(tt), []).append((h["wind_speed_10m"][i], h["wind_direction_10m"][i], h["wind_gusts_10m"][i]))
    out = []
    for k, a in list(days.items())[:4]:
        s, d, _ = max(a, key=lambda x: x[0] or 0)
        out.append({"dia": k, "dir": NOMBRE[dir_name(d)], "vel": round(s), "raf": round(max(x[2] or 0 for x in a)), "ojo": 112.5 <= d % 360 <= 247.5})
    c = j.get("current") or {}
    ahora = {"vel": round(c["wind_speed_10m"]), "raf": round(c["wind_gusts_10m"]), "dir": dir_name(c["wind_direction_10m"]), "t": c["time"] + ":00Z"} if c else None
    return {"fuente": "Open-Meteo (modelo), punto frente a CJNE", "dias": out, "ahora": ahora}

# ---------------- análisis (igual que la DECISIÓN de la tarea) ----------------
def analizar(now, run, S, obs, sh, al):
    mn, p05, p95 = S.get("main", []), S.get("p05", []), S.get("p95", [])
    end = now + 72 * H
    peaks = []
    for i in range(1, len(mn) - 1):
        t, v = mn[i]
        if t < now or t > end: continue
        if v >= mn[i - 1][1] and v > mn[i + 1][1]:
            peaks.append({"t": t, "v": v, "lo": at(p05, t), "hi": at(p95, t)})
    top = max(peaks, key=lambda p: p["v"]) if peaks else None
    pico = cj(top["v"]) if top else None
    hi_pk = max([p for p in peaks if math.isfinite(p["hi"]) and cj(p["hi"]) > RED], key=lambda p: p["hi"], default=None)

    o = o3 = None; exceso = None
    if obs:
        t, v = obs[-1]
        prev = next((x for x in reversed(obs) if x[0] <= t - timedelta(minutes=25)), None)
        o = {"t": t, "v": v, "trend": (v - prev[1]) if prev else 0, "main": at(mn, t), "lo": at(p05, t), "hi": at(p95, t)}
        if math.isfinite(o["main"]): exceso = round((v - o["main"]) * 100)
        c = next((x for x in reversed(obs) if x[0] <= t - 3 * H + timedelta(minutes=15)), None)
        if c and t - c[0] <= timedelta(hours=3.5): o3 = {"t": c[0], "v": c[1], "lo": at(p05, c[0]), "hi": at(p95, c[0])}

    al = al or []
    crec = [a for a in al if re.search(r"crecida|sudestada", f"{a['ev']} {a['hd']} {a['desc']}", re.I)]
    bajal = [a for a in al if re.search(r"bajante", f"{a['ev']} {a['hd']} {a['desc']}", re.I)]
    sh_c = bool(sh and sh.get("vigente") and sh.get("tipo") != "bajante")
    sh_b = bool(sh and sh.get("vigente") and sh.get("tipo") == "bajante")
    vto = [a for a in al if re.search(r"viento", f"{a['ev']} {a['hd']}", re.I)]
    tc = lambda p: p["t"] + LAG
    why, info, level = [], [], "ok"
    if pico is not None and pico > RED:
        level = "bad"; why.append(f"El pronóstico central del INA supera 3,50 m en CJNE: ≈{m(pico)} el {dia(tc(top))} a las {hm(tc(top))}.")
    w = []
    if sh_c: w.append("Hidrografía Naval (SHN) tiene un aviso o alerta de crecida vigente para el Río de la Plata.")
    if crec: w.append(f"El SMN tiene una alerta por crecida o sudestada para la zona ({crec[0]['where']}).")
    if pico is not None and THR < pico <= RED: w.append(f"El pronóstico central supera el umbral de 3,00 m en CJNE: ≈{m(pico)} el {dia(tc(top))} a las {hm(tc(top))}.")
    if hi_pk: w.append(f"En el escenario más alto del INA se superarían 3,50 m en CJNE: ≈{m(cj(hi_pk['hi']))} el {dia(tc(hi_pk))} a las {hm(tc(hi_pk))}.")
    sobre = bool(o and math.isfinite(o["hi"]) and o["v"] > o["hi"])
    sobre3 = bool(o3 and math.isfinite(o3["hi"]) and o3["v"] > o3["hi"])
    sube = bool(o and o["trend"] > 0)
    dos = sobre and sobre3 and sube
    if dos: w.append(f"El río medido viene por encima de lo previsto en dos lecturas seguidas y sigue subiendo ({hm(o3['t'])} y {hm(o['t'])}, {cm(o['v'] - o['hi'])} por encima de lo más alto previsto).")
    elif sobre and sobre3: info.append(f"Río medido por encima de lo previsto en dos lecturas seguidas ({hm(o3['t'])} y {hm(o['t'])}), pero ya no sube: sin aviso.")
    elif sobre: info.append(f"Río medido {cm(o['v'] - o['hi'])} por encima de lo más alto previsto a las {hm(o['t'])}, primera lectura: se confirma o no en 3 horas.")
    if vto: w.append(f"El SMN tiene una alerta por viento para la zona ({vto[0]['where']}).")
    # ---- Bajante (reglas del usuario del 27/12/2026): avisos oficiales y bajada brusca medida. Amarillo, nunca rojo.
    b = []
    if sh_b: b.append("Hidrografía Naval (SHN) tiene un aviso o alerta de bajante vigente para el Río de la Plata.")
    if bajal: b.append(f"El SMN tiene una alerta por bajante para la zona ({bajal[0]['where']}).")
    bajo = bool(o and math.isfinite(o["lo"]) and o["v"] < o["lo"])
    bajo3 = bool(o3 and math.isfinite(o3["lo"]) and o3["v"] < o3["lo"])
    baja = bool(o and o["trend"] < 0)
    if bajo and bajo3 and baja: b.append(f"El río medido viene por debajo de lo previsto en dos lecturas seguidas y sigue bajando ({hm(o3['t'])} y {hm(o['t'])}, {cm(o['lo'] - o['v'])} por debajo de lo más bajo previsto).")
    elif bajo and bajo3: info.append(f"Río medido por debajo de lo previsto en dos lecturas seguidas ({hm(o3['t'])} y {hm(o['t'])}), pero ya no baja: sin aviso.")
    elif bajo: info.append(f"Río medido {cm(o['lo'] - o['v'])} por debajo de lo más bajo previsto a las {hm(o['t'])}, primera lectura: se confirma o no en 3 horas.")
    brusca = bool(o and o3 and o3["v"] - o["v"] >= BAJA_BRUSCA)
    if brusca: b.append(f"Bajada brusca: el río bajó {cm(o3['v'] - o['v'])} en 3 horas en San Fernando ({hm(o3['t'])} a {hm(o['t'])}).")
    kind = "crecida" if (w or level == "bad") else ("bajante" if b else None)
    w += b
    if w and level != "bad": level = "warn"
    why += w
    viejo = now - run > timedelta(hours=30)
    if viejo: info.append(f"Ojo: el INA no publica lecturas nuevas desde el {dia(run)} {hm(run)}.")
    oficial = bool(sh_c or crec)
    # Bajamar más baja de las próximas 72 h (para los avisos de bajante)
    lows = [{"t": mn[i][0], "v": mn[i][1]} for i in range(1, len(mn) - 1) if now <= mn[i][0] <= end and mn[i][1] <= mn[i - 1][1] and mn[i][1] < mn[i + 1][1]]
    low = min(lows, key=lambda p: p["v"]) if lows else None
    return {"peaks": peaks, "top": top, "pico": pico, "o": o, "o3": o3, "exceso": exceso, "level": level,
            "why": why, "info": info, "oficial": oficial, "viejo": viejo, "dos": dos, "kind": kind, "low": low}

# ---------------- aviso ----------------
def mensaje(now, run, A, sh, smn_d, V, tipo, cual="crecida"):
    top, o = A["top"], A["o"]
    lines = []
    if tipo == "cese":
        t = f"✅ El SHN levantó el aviso de {cual} para el Río de la Plata."
        if top: t += f" Pico previsto en CJNE: ≈{m(cj(top['v']))} el {dia(top['t'] + LAG)} a las {hm(top['t'] + LAG)}."
        return t + f"\n{(sh or {}).get('title', '')}".rstrip()
    if tipo == "viejo":
        return f"⚠️ El INA no publica pronóstico nuevo desde el {dia(run)} {hm(run)}: el monitoreo se basa en datos viejos."
    # primera línea (lo que se ve en la notificación)
    if tipo == "actualizacion" and o:
        first = f"🟡 Actualización: ahora ≈{m(cj(o['v']))} en CJNE, {A['exceso']} cm por encima de lo previsto"
        if A["level"] == "bad": first = first.replace("🟡", "🔴")
    elif A.get("kind") == "bajante":
        if sh and sh.get("vigente") and sh.get("tipo") == "bajante" and sh.get("sf"):
            f = sh["sf"]
            first = f"🟡 Aviso de bajante del SHN: ≈{m(cj(f['h']))} en CJNE hacia las {sumar_hora(f['hora'])} del {f['fecha']}"
        else:
            first = "🟡 Atención: bajante en CJNE"
            if o and A["o3"] and A["o3"]["v"] - o["v"] >= BAJA_BRUSCA: first += f": el río bajó {cm(A['o3']['v'] - o['v'])} en 3 horas"
            elif A.get("low"): first += f": bajamar de ≈{m(cj(A['low']['v']))} el {dia(A['low']['t'] + LAG)} a las {hm(A['low']['t'] + LAG)}"
    elif sh and sh.get("vigente") and sh.get("sf"):
        f = sh["sf"]
        first = f"{'🔴' if A['level'] == 'bad' else '🟡'} Aviso de crecida del SHN: ≈{m(cj(f['h']))} en CJNE hacia las {sumar_hora(f['hora'])} del {f['fecha']}"
        if top and cj(top["v"]) > cj(f["h"]): first += f"; el INA prevé ≈{m(cj(top['v']))} el {dia(top['t'] + LAG)} {hm(top['t'] + LAG)}"
    elif A["level"] == "bad":
        first = f"🔴 Crecida en CJNE: se prevén ≈{m(A['pico'])} el {dia(A['top']['t'] + LAG)} a las {hm(A['top']['t'] + LAG)}"
    else:
        first = "🟡 Atención: posible crecida en CJNE"
        if top: first += f": pico de ≈{m(cj(top['v']))} el {dia(top['t'] + LAG)} a las {hm(top['t'] + LAG)}"
    lines.append(first)
    lines.append("")
    if A.get("kind") == "bajante" and A.get("low"):
        lw = A["low"]
        lines.append("🌊 BAJAMAR MÁS BAJA PREVISTA (72 h)")
        lines.append(f"• San Fernando: {m(lw['v'])} – {dia(lw['t'])} {hm(lw['t'])}")
        lines.append(f"• CJNE (1 h después): ≈{m(cj(lw['v']))} – {hm(lw['t'] + LAG)}")
        lines.append("")
    elif top:
        lines.append("🌊 PRÓXIMO PICO")
        band = f" (rango {m(top['lo'])}–{m(top['hi'])})" if math.isfinite(top["lo"]) and math.isfinite(top["hi"]) else ""
        lines.append(f"• San Fernando: {m(top['v'])} – {dia(top['t'])} {hm(top['t'])}{band}")
        c = cj(top["v"])
        lines.append(f"• CJNE (1 h después): ≈{m(c)} – {hm(top['t'] + LAG)}")
        d3 = (f"lo supera por {cm(c - THR)}" if c > THR else f"faltan {cm(THR - c)}")
        d5 = (f"lo supera por {cm(c - RED)}" if c > RED else f"faltan {cm(RED - c)}")
        lines.append(f"• Umbral 3,00 m → {d3}. Rojo 3,50 m → {d5}")
        lines.append("")
    lines.append("🚨 AVISOS OFICIALES")
    if sh is None: lines.append("• SHN: no se pudo leer (el sitio suele caerse); no se sabe si hay aviso vigente.")
    elif sh.get("vigente"):
        t = f"• SHN: {sh['title']}"
        if sh.get("sf"): t += f". San Fernando {m(sh['sf']['h'])} a las {sh['sf']['hora']} del {sh['sf']['fecha']}"
        lines.append(t)
    elif sh.get("cese"): lines.append(f"• SHN: {sh['title']} (sin aviso vigente).")
    else: lines.append("• SHN: sin avisos vigentes.")
    if smn_d is None: lines.append("• SMN: no se pudo leer el feed de alertas.")
    elif smn_d["items"]: lines.append("• SMN: " + "; ".join(f"{a['ev'] or a['hd']} ({a['where']}) hasta el {dia(ut(a['ex']))} {hm(ut(a['ex']))}" for a in smn_d["items"][:3]))
    else: lines.append("• SMN: sin alertas vigentes para la zona.")
    lines.append("")
    if o:
        tr = "subiendo" if o["trend"] > 0.005 else "bajando" if o["trend"] < -0.005 else "estable"
        lines.append("📏 AHORA EN SAN FERNANDO")
        lines.append(f"• Última lectura: {m(o['v'])} ({hm(o['t'])}), {tr} → en CJNE ≈{m(cj(o['v']))} a las {hm(o['t'] + LAG)}")
        if A["exceso"] is not None:
            lines.append(f"• Frente al pronóstico: {abs(A['exceso'])} cm {'por encima' if A['exceso'] >= 0 else 'por debajo'}")
        lines.append("")
    if A["why"]:
        lines.append("ℹ️ POR QUÉ: " + " ".join(A["why"] + A["info"]))
        lines.append("")
    if V and V.get("dias"):
        lines.append("💨 VIENTO (Open-Meteo)")
        for w in V["dias"][:2]: lines.append(f"• {w['dia']}: {w['dir']}, {w['vel']} km/h, ráfagas {w['raf']} km/h")
        lines.append("")
    if A["viejo"]: lines.append(f"⚠️ El INA no publica lecturas nuevas desde el {dia(run)} {hm(run)}"); lines.append("")
    lines.append(f"📡 INA, lectura del {dia(run)} {hm(run)} (hora argentina): https://www.ina.gob.ar/delta/index.php?seccion=12")
    if sh and sh.get("vigente"): lines.append("SHN: https://www.hidro.gov.ar/oceanografia/AACRIOPLA.asp")
    app = os.environ.get("APP_URL", "").strip()
    if app: lines.append(f"📱 App: {app}")
    lines.append("")
    vals = [v for p in A["peaks"] for v in (p["v"], p["hi"]) if math.isfinite(v)] + ([o["v"]] if o else [])
    lines.append("Fórmula para el cálculo de la altura en CJNE: " + (
        "San Fernando + 0,40 m para las alturas de crecida (más de 2,81 m en CJNE) y 1,17 + 0,68 × San Fernando para el resto"
        if any(es_regla(v) for v in vals) else "1,17 + 0,68 × San Fernando") + ", 1 hora después.")
    lines.append("Estimación práctica, no es un dato oficial.")
    return "\n".join(lines)

def sumar_hora(h):
    mt = re.match(r"^(\d{1,2}):(\d{2})$", h or "")
    if not mt: return h
    mm = (int(mt.group(1)) * 60 + int(mt.group(2)) + 60) % 1440
    return f"{mm // 60:02d}:{mm % 60:02d}"

def telegram(text):
    tok, chat = os.environ.get("TELEGRAM_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT", "").strip()
    if not tok or not chat:
        print("Telegram sin configurar: el aviso no se envía.\n" + text); return False
    body = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=body)
    with urllib.request.urlopen(req, timeout=30) as r:
        ok = json.load(r).get("ok")
    print("Telegram:", "enviado" if ok else "falló"); return bool(ok)

# ---------------- principal ----------------
def load(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except Exception: return default

def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False, indent=1)

def main():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    fuentes = []
    def tomar(nombre, fn, ok_txt):
        try:
            r = fn(); fuentes.append({"nombre": nombre, "ok": True, "txt": ok_txt(r)}); return r
        except Exception as e:
            fuentes.append({"nombre": nombre, "ok": False, "txt": str(e)[:300]}); return None

    with ThreadPoolExecutor(5) as ex:
        f_fc, f_ob = ex.submit(lambda: tomar("INA, pronóstico San Fernando", lambda: ina_prono(now), lambda r: f"lectura {dia(r[0])} {hm(r[0])}")), \
                     ex.submit(lambda: tomar("INA, altura medida San Fernando", lambda: ina_medido(now), lambda r: f"{len(r)} lecturas en 24 h"))
        f_sh = ex.submit(lambda: tomar("SHN, avisos de crecida", shn, lambda r: ("AVISO/ALERTA VIGENTE" if r["vigente"] else "cese" if r["cese"] else "sin avisos vigentes") + f" ({r['src']})"))
        f_sm = ex.submit(lambda: tomar("SMN, alertas (feed CAP)", lambda: smn(now), lambda r: f"{len(r['items'])} alerta(s) para la zona, {r['n']} en el país"))
        f_wi = ex.submit(lambda: tomar("Viento, Open-Meteo", lambda: viento(now), lambda r: f"{len(r['dias'])} días"))
        fc, obs, sh, smn_d, V = f_fc.result(), f_ob.result(), f_sh.result(), f_sm.result(), f_wi.result()

    prev_estado = load(ESTADO, {})
    if fc is None:
        # Sin pronóstico no hay semáforo: se deja constancia y no se avisa.
        prev_estado.update({"revisado": iso(now), "fuentes": fuentes, "error": "El INA no respondió en esta revisión."})
        save(ESTADO, prev_estado); print("INA sin respuesta; no se analiza."); return
    run, S = fc
    obs = obs or []
    al = smn_d["items"] if smn_d else None
    al_dt = [{**a} for a in (al or [])]
    A = analizar(now, run, S, obs, sh, al_dt)

    # ---- estado para la app ----
    t0 = S["main"][0][0]
    def serie(q):
        d = dict(S.get(q, []))
        return [round(d[t0 + i * H], 3) if (t0 + i * H) in d else None for i in range(len(S["main"]))]
    estado = {
        "version": 1, "leido": iso(now), "revisado": iso(now), "corrida": iso(run), "nivel": A["level"],
        "motivo": A["why"], "info": A["info"], "exceso": A["exceso"],
        "serie": {"t0": iso(t0), "main": serie("main"), "p05": serie("p05"), "p95": serie("p95")},
        "medido": [[iso(t), round(v, 3)] for t, v in obs],
        "shn": ({k: sh[k] for k in ("estado", "vigente", "none", "cese", "title", "desc", "sf", "sent", "src")} if sh else {"estado": "nd"}),
        "smn": ({"estado": "hay" if al else "sin", "items": al, "n": smn_d["n"]} if smn_d else {"estado": "nd", "items": None}),
        "viento": V, "fuentes": fuentes,
        "suscribir": os.environ.get("TELEGRAM_LINK", "").strip() or None,
    }

    # ---- REPETICIÓN: un aviso por corrida del INA, más novedades oficiales y actualizaciones ----
    last = load(AVISO, {})
    envio, tipo = False, None
    l_run = ut(last.get("corrida")) if last.get("corrida") else None
    l_emit = ut(last.get("emitido")) if last.get("emitido") else None
    # Para decidir si avisar solo cuentan las alertas del SMN por crecida, sudestada, viento o bajante (las de tormenta no).
    al_rel = [a for a in (al or []) if re.search(r"crecida|sudestada|viento|bajante", f"{a['ev']} {a['hd']} {a['desc']}", re.I)]
    smn_rel = ("hay" if al_rel else "sin") if smn_d else last.get("smn", "nd")
    shn_id = (sh["title"] + "|" + (sh.get("sent") or "") + "|" + json.dumps(sh.get("sf"))) if sh and sh.get("vigente") else ""
    if A["level"] in ("warn", "bad"):
        c1 = l_run is None or run > l_run
        c2 = (sh and sh.get("vigente") and last.get("shn") != "hay") or (al_rel and last.get("smn") != "hay") \
             or (shn_id and last.get("shn_id") and shn_id != last.get("shn_id")) or (last.get("nivel") in ("warn", "bad") and last.get("nivel") != A["level"]) \
             or last.get("nivel") not in ("warn", "bad")
        ex_ = A["exceso"]
        sobre_shn = bool(sh and sh.get("vigente") and sh.get("sf") and A["o"] and A["o"]["v"] > sh["sf"]["h"])
        c3 = A.get("kind") != "bajante" and A["oficial"] and ((ex_ is not None and ex_ >= 10) or sobre_shn) and (
            last.get("exceso") is None or last.get("exceso") < 10 or (ex_ is not None and ex_ - last.get("exceso") >= 10)
            or (l_emit is not None and now - l_emit >= 3 * H))
        if c1 or c2: envio, tipo = True, "aviso"
        elif c3: envio, tipo = True, "actualizacion"
    elif last.get("shn") == "hay" and sh is not None and not sh.get("vigente"):
        envio, tipo = True, "cese"

    if envio:
        cual = last.get("shn_tipo", "crecida")
        txt = mensaje(now, run, A, sh, smn_d, V, tipo, cual)
        sent = False
        try: sent = telegram(txt)
        except Exception as e: print("Telegram falló:", e)
        if tipo == "cese":
            last.update({"shn": "sin", "shn_id": "", "cese": iso(now), "cese_texto": txt.split("\n")[0]})
        else:
            last.update({"corrida": iso(run), "emitido": iso(now), "nivel": A["level"], "exceso": A["exceso"],
                         "shn": (sh or {}).get("estado", "nd") if sh else last.get("shn", "nd"), "shn_id": shn_id,
                         "shn_tipo": (sh or {}).get("tipo", last.get("shn_tipo", "crecida")) if sh and sh.get("vigente") else last.get("shn_tipo", "crecida"),
                         "smn": smn_rel, "texto": txt.split("\n")[0]})
        last["enviado"] = sent
        save(AVISO, last)
        cuerpo = "" if tipo == "cese" else " ".join(A["why"])[:300]
        last["cuerpo"] = cuerpo; save(AVISO, last)
        estado["ultimo_aviso"] = {"emitido": iso(now), "texto": txt.split("\n")[0], "cuerpo": cuerpo, "tipo": tipo}
    else:
        # Pronóstico viejo y sin novedad: aviso corto, a lo sumo dos veces por día (08 y 20 h).
        lt = loc(now)
        if A["viejo"] and A["level"] == "ok" and lt.hour in (8, 20) and last.get("viejo_aviso", "")[:13] != lt.strftime("%Y-%m-%dT%H"):
            try: telegram(mensaje(now, run, A, sh, smn_d, V, "viejo"))
            except Exception as e: print("Telegram falló:", e)
            last["viejo_aviso"] = lt.strftime("%Y-%m-%dT%H"); save(AVISO, last)
        if last.get("emitido"):
            em = max([x for x in (last.get("emitido"), last.get("cese")) if x])
            estado["ultimo_aviso"] = {"emitido": em, "texto": last.get("texto", "") if em == last.get("emitido") else last.get("cese_texto", "✅ El SHN levantó el aviso para el Río de la Plata."), "cuerpo": last.get("cuerpo", "") if em == last.get("emitido") else ""}
        top = A["top"]
        print("Sin aviso nuevo:", A["level"], "| pico", m(cj(top["v"])) if top else "–", "en CJNE | corrida", dia(run), hm(run), "|", " ".join(A["info"]))
    save(ESTADO, estado)
    for f in fuentes: print(("OK  " if f["ok"] else "MAL ") + f["nombre"] + ": " + f["txt"])

if __name__ == "__main__":
    main()
