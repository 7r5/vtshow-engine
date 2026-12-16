# vtshow v2

Motor para shows en vivo de VTubers de IA: recibe lo que pasa en el stream, lo
pone en **una sola fila por prioridad** y lo ejecuta **de uno en uno**,
verificando cada paso contra el estado real. Muse es solo el puente entre el
manager y el sistema.

Este repo es el **hito 1**: el Núcleo v2 completo y probado contra adaptadores
falsos. No toca el sistema que hoy transmite.

## Lo que garantiza (y prueba)

| Regla | Dónde se fuerza | Prueba |
|---|---|---|
| Una voz: una tarea en curso por sesión | índice único en `tareas` | `test_fila.py` |
| Subs, saludos y órdenes antes que el chat | `ORDER BY prioridad` al tomar | `test_fila.py`, simulación |
| A cada quien se le saluda una vez por sesión, aunque cambie de red o se reinicie todo | `UNIQUE (sesion, persona)` en `llegadas` | `test_saludos.py` |
| La canción cumple su receta: pasos en orden, verificados, con regreso a EN VIVO | triggers en `pasos` y `tareas` + Conductor | `test_conductor_y_caos.py` |
| Un Conductor que muere a media canción no pierde ni repite nada | leases + verificación del mundo real al retomar | 14 caídas parametrizadas |
| Una sola cocina viva en la máquina | índice único en `trabajos_cocina` | `test_programador_y_cocina.py` |
| Nada de temas inventados | `proponer()` exige mensaje real o tema del manager | `test_cerebro_y_privacidad.py` |
| Ningún DM llega al Cerebro ni al aire | visibilidad calculada del tipo + vistas públicas | canario en la simulación |
| Ningún freno eterno ni olvidado | caducidad obligatoria (≤ 24 h) + preflight los revoca | `test_programador_y_cocina.py` |
| El stream no abre sin autorización del manager | trigger en `turnos` | `test_programador_y_cocina.py` |
| Si la ingesta muere, hay alarma en < 2 min | latidos por actividad + Kuma | `test_aceptacion.py` |
| La personalidad viene de la Biblia por capas, en orden de autoridad | `biblia/` del paquete + `contexto()` | `test_biblia.py` |
| Cada línea del Cerebro: ≤ 220 caracteres, sin markdown ni emojis, sin parecerse a lo dicho, emoción válida | `proponer()` | `test_biblia.py` |
| Relleno, plantillas, slang, tercera pregunta seguida, chiste en ambiente serio: se regenera una vez | `proponer(intento=…)` | `test_biblia.py` |
| Frecuencias por tarjeta y candado de filtros de voz en código, no en palabras | `proponer()` | `test_biblia.py` |
| Bits y follows son eventos que se agradecen por nombre; los emotes no son texto | `eventos.py` | `test_biblia.py` |
| Saludo sonidero: la música baja al 70 % cuando habla y sube al terminar, verificado; si algo falla se apaga y regresa a EN VIVO | receta `sonidero.md` + Conductor | `test_sonidero.py` |
| Con poca gente responde cada mensaje y desarrolla cada cosa; con mucha, elige a quién responder y deja ir lo que esperó demasiado (nunca lo serio ni al manager) | `ritmo.py` + `contexto()` + Programador | `test_ritmo_y_redacciones.py` |
| Nada de frases exactas: las recetas describen y el Cerebro escribe; si no llega a tiempo suena el respaldo, nunca silencio | `improvisar` + `redacciones.py` + fila | `test_ritmo_y_redacciones.py`, simulación sin Cerebro |
| «Gracias por la sub, Pedrito»: lo improvisado tiene que decir el nombre | `redacciones.cumplir()` | `test_ritmo_y_redacciones.py` |
| Las canciones se piden en lenguaje natural («quiero que cantes X de Y»); sin duplicados, 5 min entre pedidos y 2 pendientes por fan | `pedidos.py` | `test_pedidos_naturales.py` |
| Un saludo por persona por stream; un «hola» a secas no se contesta dos veces | `saludos.py` + `UNIQUE` en `llegadas` | `test_chat.py`, simulación |
| Si habla de su Instagram, el link se pega en el chat al terminar la frase; un link cada 3 min; nada de links ajenos ni al aire apagado | `chat.py` + triggers en `mensajes_chat` | `test_chat.py`, simulación |
| Canta con letra en pantalla, caras por género cada 14 s y balanceo al BPM; la voz guía nunca sale al aire; la canción nunca vuelve a empezar; cierra con la cara feliz verificada | `canto.py` + paso `cantar` del Conductor | `test_canto.py`, mutaciones, simulación |
| Mientras canta, el chat se contesta por texto y no se repite en voz | `cerebro.responder_por_texto()` | `test_canto.py` |
| Al avatar solo le llegan estados reales del modelo | `avatar.yaml` (`estado_de`) | `test_biblia.py`, `test_arte.py` |
| Una cocina que deja de latir queda atorada: nadie más cocina hasta que el manager decida | índice único + `cocina_recuperar()` | `test_programador_y_cocina.py` |
| Una canción cocinada no está entregada hasta que existan, en la PC, dos copias de la mezcla con el mismo SHA-256 (y la voz guía con el suyo) | `cocina/entrega.py` + el adaptador reporta solo después de verificar | `test_cocina_letra_y_entrega.py`, `test_cocina_adaptador.py` (copia corrompida a propósito) |
| La cocina de la PC es una sola: candado del sistema + ningún proceso de cocina vivo; si no puede verificarlo, no toma nada | `cocina/pc.py` | `test_cocina_adaptador.py`, `test_cocina_pc.py` |
| La cocina late solo mientras avanza; si se cuelga deja de latir (queda atorada) y ni se mata ni se reintenta sola; si el manager la descarta, se detiene | `Latidor` + `Pulso` | `test_cocina_adaptador.py` |
| Solo se cocina una versión verificada: link de YouTube de un video suelto de duración de canción, o una subida claramente oficial; si no, se pide el link | `cocina/fuente.py` | `test_cocina_fuente.py` |
| La letra llega en milisegundos, en orden y dentro de la canción; lo que se descarta se avisa | `cocina/letra.py` | `test_cocina_letra_y_entrega.py` |
| Lo que un fan escribe (título, link) nunca llega a un shell ni sale de la carpeta de canciones | `fuente.py`, `entrega.py` | `test_cocina_fuente.py`, `test_cocina_letra_y_entrega.py` |
| El género que puso el manager no se pisa nunca: ni al entregar la cocina ni con lo que se averigua por internet | `genero_fuente` en `pedidos.cancion_lista` y `Nucleo._genero_averiguado` | `test_cocina_genero.py` (también cuando lo pone mientras se cocina) |
| El género de internet solo se acepta de una canción que COINCIDE (título y artista) y con una rotación propia en el personaje; si no, queda pendiente y se dice qué etiquetas se vieron | `cocina/genero.py` + el Núcleo elige | `test_cocina_genero.py` |
| La boca sigue la mezcla con UN solo reloj: la envolvente se mide al cocinar y se lee con el cursor de la mezcla (sin segunda reproducción que se desfase); si no sirve, se entrega con aviso y la guía de respaldo | `cocina/envolvente.py`, `nucleo/boca.py` | `test_cocina_boca.py` |
| Muse habla con el show por MCP con su mismo token: el MCP no tiene permisos propios, cada herramienta es una ruta de la API y la API decide | `vtshow/mcp/` reenvía el token | `test_mcp.py` (403 de la API por herramienta) |
| Cada ruta que Muse alcanza en la API tiene su herramienta MCP, y ninguna más | — | `test_mcp.py` |
| Un comando de riesgo alto pedido por MCP espera confirmación; solo `confirmar_comando` lo ejecuta | tabla `comandos` + herramienta destructiva | `test_mcp.py`, cliente oficial de punta a punta |
| Lo que el MCP le dice a Muse de cada comando son los argumentos que el código lee | `comandos.ARGUMENTOS` | `test_mcp.py` |
| El motor no conoce a ningún personaje | — | `test_el_motor_no_menciona_a_ningun_personaje` |

## Estructura

```text
vtshow/            el motor (genérico, sin nombres de personaje)
  db/              conexión, migraciones (SQL versionado con SHA-256)
  nucleo/          fila, comunidad, saludos, pedidos, canto, cerebro, ritmo, redacciones,
                   chat, filtro, comandos, anfitrión (turnos, autorizaciones,
                   cocina), Programador, salud
  recetas/         intérprete de recetas Markdown → pasos (lo improvisado, con su respaldo)
  conductor/       consumidor de referencia + clientes local y HTTP
  adaptadores/     falsos (OBS, voz, avatar, LLM); los reales llegan en hitos 2–5
  arte/            lee modelos de PNGTuber Remix y saca sus capas (sin binarios en el repo)
  api/             FastAPI con tokens por cliente y personaje
  mcp/             servidor MCP para Muse: capa delgada sobre la API, mismos tokens
  cocina/          adaptador de la cocina en la PC: toma trabajos, la envuelve, verifica y reporta
  simulacion.py    shows completos sobre un reloj falso
personajes/
  _plantilla/      base para una VTuber nueva
  pixela/            personaje.yaml, biblia/, frases, límites, escenas, avatar, chat, recetas/
despliegue/        Dockerfile, compose.yaml para el NAS
pruebas/           invariantes, fila, caos, saludos, privacidad, comandos, API, aceptación
datos/             (fuera del repo) anfitrion.db, personajes/<slug>/nucleo.db, secretos/, arte/
```

## Uso rápido

```bash
pip install -e ".[dev]"
pytest                                   # toda la batería
vtshow simular --horas 2                 # un show completo simulado, en segundos
vtshow validar personajes/<slug>         # revisa un paquete de personaje

vtshow personaje alta <slug>             # crea su base y lo registra
vtshow token nuevo --cliente muse --personaje <slug>   # se muestra una sola vez
vtshow servir --puerto 8770              # API + Programador
vtshow mcp --api http://127.0.0.1:8770 --puerto 8771   # MCP para Muse (POST /mcp)
vtshow cocina revisar --config cocina-pc.yaml           # en la PC de la cocina: ¿está todo para cocinar?
vtshow cocina probar --config cocina-pc.yaml --titulo "…"   # cocina UNA canción de verdad, sin el NAS
vtshow cocina servir --config cocina-pc.yaml            # toma trabajos de la API y los cocina, uno a la vez
vtshow arte extraer Modelo.pngRemix --personaje <slug>   # capas del avatar a datos/, SHA-256 al repo
vtshow arte verificar --personaje <slug>                 # que datos/ tenga exactamente esas capas
```

Una VTuber nueva: `vtshow personaje nuevo <slug> --nombre "<Nombre>"`, llenar su
paquete y `vtshow validar`. Sin tocar `vtshow/`.

## En el NAS

```bash
cp despliegue/.env.ejemplo despliegue/.env      # rutas de los datasets
docker compose -f despliegue/compose.yaml --env-file despliegue/.env up -d --build
docker compose -f despliegue/compose.yaml exec nucleo vtshow personaje alta <slug>
docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente muse --personaje <slug>
```

El servicio `mcp` no publica puertos; `tunel` (cloudflared) lo publica con
`CLOUDFLARE_TUNNEL_TOKEN` de `despliegue/.env`. En Cloudflare, el «Public
hostname» del túnel apunta a `http://mcp:8771`. La API nunca se publica.

Secretos en `datos/secretos/` (fuera del repo):

- `tokens.yaml`: solo los SHA-256 de los tokens.
- `<slug>.yaml`: `terminos_protegidos` (nombres reales que el filtro de salida bloquea).
- `kuma.yaml`: `urls` de monitores push de Uptime Kuma, p. ej. `"<slug>/ingesta": https://…`.

## API

Prefijo `/v1/personajes/{slug}`. Detalle en `vtshow/api/app.py` y en `/docs`
(OpenAPI) con el servidor corriendo.

| Cliente | Alcance | Rutas |
|---|---|---|
| Conductor | `fila` | `fila/tomar` (long-poll ≤ 25 s), `tareas/{id}/latido`, `…/pasos/{n}/empezar\|verificar\|saltar\|fallar`, `…/terminar` |
| Ingesta | `eventos`, `chat` | `eventos`, `audiencia` (espectadores por red), `chat/tomar` (long-poll), `chat/{id}/enviado\|fallido`, `latido` |
| Cerebro | `cerebro` | `contexto`, `propuestas` (con `continua`), `respuestas_texto` (mientras canta), `redacciones` (long-poll ≤ 25 s), `redacciones/{id}` |
| Muse | `comandos`, `comunidad`, `observar` | `comandos`, `comandos/{id}/confirmar`, `interacciones`, `personas`, `vinculos`, `fila`, `alarmas` |
| Cocina | `cocina` | `/v1/cocina/tomar` (trae título, artista y link), `GET /v1/cocina/{id}`, `/v1/cocina/{id}/latido`, `/v1/cocina/{id}/resultado` (mezcla, guía, envolvente de la boca, BPM, género o etiquetas de género, letra en ms, avisos) |

Una escritura que rompe una regla responde `409 {"codigo": "<regla>"}`.

`GET /v1/yo` (cualquier token) dice de quién es: cliente, alcances y personajes.

## MCP para Muse

`vtshow mcp` sirve `POST /mcp` (HTTP streamable sin estado, respuestas JSON, SDK
oficial de MCP; protocolos de 2024-11 a 2026-07). Muse se conecta a
`https://<host del túnel>/mcp` con `Authorization: Bearer <token de muse>`. Cada
herramienta es una ruta de la API llamada con ese mismo token:

| Herramienta | Ruta |
|---|---|
| `comando`, `ver_comando`, `confirmar_comando` | `comandos`, `comandos/{id}`, `comandos/{id}/confirmar` |
| `registrar_interaccion`, `buscar_personas`, `ver_persona`, `poner_regla_persona`, `poner_cumpleanos`, `agregar_tema_fan`, `vincular_identidades` | comunidad |
| `ver_fila`, `ver_tarea`, `ver_alarmas`, `reconocer_alarma` | observación |

Un error de la API llega como resultado con `isError` y `{"codigo", "detalle",
"estado_http"}`. Sin token o con uno falso: HTTP 401. `GET /salud` no pide token.

## La cocina en la PC

`vtshow cocina servir` envuelve a `cocina_completa.py` en la PC de la cocina. Cómo funciona, cómo se instala y
cómo se hace la primera prueba: [`docs/cocina-pc.md`](docs/cocina-pc.md); configuración de ejemplo en
`despliegue/cocina-pc.ejemplo.yaml`.

## Siguiente

- **Hito 2:** pod de stream en contenedor (Chromium + FFmpeg + PulseAudio) contra RTMP local; decide si el video vive en Docker en la PC.
- **Hito 3:** avatar web (respiración, boca, balanceo al BPM) y voz de ElevenLabs con caché.
- **Hito 4:** escenas como rutas web y canción completa en el pod.
- **Hito 5:** ingesta real de Twitch/YouTube, Cerebro con OpenAI, importar `fans.json`.
- **Hito 6:** asistente de setup y segundo personaje. **Hito 7:** primer stream real.

## La Biblia

Cada personaje trae su personalidad en `personajes/<slug>/biblia/`, por capas
(detalle en `vtshow/personajes/biblia.py`). El Cerebro recibe en cada turno:
las capas fijas en orden de autoridad (personalidad pública, núcleo), y para el
mensaje que va a atender su tarjeta de situación, hasta 2 módulos y hasta 3
ejemplos de oro elegidos por etiquetas, más el contexto de la persona y el hilo
vivo (tema del manager, últimas líneas, lo que sigue en la fila), el ritmo
del chat (tranquilo, normal o concurrido, con su pauta) y las redacciones que
esperan su texto. La Biblia dice *cómo* se dice; la fila decide *qué va
primero*.

Las recetas no dictan frases: `improvisar: haz un comentario corto sobre la
canción que acabas de cantar [largo: 90] [respaldo: @comentario_cancion]`
describe qué decir, y el Cerebro lo escribe mientras ella canta. Las frases de
`frases.yaml` son el respaldo por si el Cerebro no llega a tiempo.

Los módulos (`<!-- tags: … -->`) y `ejemplos_oro.json` usan el mismo formato
que el Director, para copiarlos tal cual. Qué falta copiar de Pixela:
`personajes/pixela/biblia/LEEME.md`.

Decisiones y diferencias con el documento de diseño: `docs/decisiones.md`.
