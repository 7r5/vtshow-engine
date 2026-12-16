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
| Cocina | `cocina` | `/v1/cocina/tomar`, `/v1/cocina/{id}/latido`, `/v1/cocina/{id}/resultado` |

Una escritura que rompe una regla responde `409 {"codigo": "<regla>"}`.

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
