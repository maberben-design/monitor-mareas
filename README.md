# Monitor de altura del río - CJNE

App para el celular que muestra el nivel del río en CJNE: semáforo de crecida, pronóstico del INA, pleamares de las próximas 72 horas, avisos oficiales (SHN y SMN) y viento. Se instala desde el navegador y la puede usar cualquiera, sin cuenta.

**App:** https://maberben-design.github.io/monitor-mareas/
En Android: abrila en Chrome y tocá "Instalar app" (o ⋮ → "Instalar app").
En iPhone: abrila en Safari, Compartir → "Agregar a inicio".

## Cómo funciona

- **La app** (`index.html`) muestra los datos. Funciona sin señal con la última lectura guardada.
- **El robot** (`monitor/monitor.py`) corre en GitHub cada 30 minutos (`.github/workflows/monitor.yml`). Lee INA, SHN, SMN y viento, aplica las reglas del monitor y deja todo en `data/estado.json`, que la app lee. Si hay que avisar, publica en el canal de Telegram.
- **El servidor de avisos** (`cloudflare/worker.js`, opcional) manda la notificación a los celulares que tocaron "Activar avisos" en la app.

Reglas (las mismas de la tarea programada "Monitor de altura del río - CJNE"):
- Altura en CJNE = el mayor entre 1,17 + 0,68 × San Fernando y San Fernando + 0,40 m, 1 hora después.
- Rojo: el pico central del INA en 72 h supera 3,50 m en CJNE.
- Amarillo: aviso o alerta de crecida del SHN; alerta del SMN por crecida, sudestada o viento en la zona; pico central sobre 3,00 m; escenario alto (p95) sobre 3,50 m; o el río medido sobre la banda en dos lecturas seguidas (3 horas de diferencia) y todavía subiendo.
- Amarillo por bajante (desde el 27/12/2026): aviso o alerta de bajante del SHN o del SMN; el río medido por debajo de lo previsto en dos lecturas seguidas (3 horas de diferencia) y todavía bajando; o una bajada de 80 cm o más en 3 horas en San Fernando. La bajante nunca da rojo.
- Un aviso por corrida del INA, más los avisos oficiales nuevos, los cambios de nivel, las actualizaciones si el río viene 10 cm o más sobre lo previsto con aviso oficial vigente, y el aviso cuando el SHN levanta la alerta.

Es una estimación práctica, no un dato oficial.

## Configurar el canal de Telegram

1. En Telegram, abrí **@BotFather**, mandá `/newbot`, poné un nombre (por ejemplo "Altura río CJNE") y un usuario que termine en `bot`. Te da un **token**: guardalo.
2. Creá un canal: menú → Nuevo canal → "Altura río CJNE" → **Público**, con un link como `t.me/mareas_cjne`.
3. En el canal: Administradores → Agregar administrador → buscá tu bot → dejale el permiso de publicar mensajes.
4. En GitHub, en este repositorio: **Settings → Secrets and variables → Actions**.
   - Pestaña **Secrets** → New repository secret: nombre `TELEGRAM_TOKEN`, valor el token del paso 1.
   - Pestaña **Variables** → New repository variable: `TELEGRAM_CHAT` = `@mareas_cjne` (el usuario del canal) y `TELEGRAM_LINK` = `https://t.me/mareas_cjne`.

Listo: el robot publica ahí los avisos y la app muestra el botón "Unirme al canal de Telegram".

## Configurar los avisos dentro de la app (Cloudflare, gratis)

1. Creá una cuenta en https://dash.cloudflare.com (plan gratuito).
2. **Storage & Databases → KV → Create**: nombre `mareas-subs`.
3. **Compute (Workers) → Workers & Pages → Create → Worker** ("Start with Hello World"): nombre `mareas-avisos` → **Deploy**.
4. **Edit code**: borrá todo, pegá el contenido de [`cloudflare/worker.js`](cloudflare/worker.js) (botón "Raw" y copiar todo) y tocá **Deploy**.
5. En el Worker: **Settings → Bindings → Add → KV namespace**: Variable name `SUBS`, namespace `mareas-subs` → Save.
6. **Settings → Trigger events → Add → Cron Triggers**: cada 5 minutos (`*/5 * * * *`) → Add.
7. Copiá la dirección del Worker (algo como `https://mareas-avisos.tu-usuario.workers.dev`) y ponela en `config.json`, en `"push"`.

No hay claves para copiar: el servidor crea la suya la primera vez. Abriendo la dirección del Worker se ve cuántos celulares tienen los avisos activados.
