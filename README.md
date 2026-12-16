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
| El motor no conoce a ningún personaje | — | `test_el_motor_no_menciona_a_ningun_personaje` |

## Estructura

```text
vtshow/            el motor (genérico, sin nombres de personaje)
  db/              conexión, migraciones (SQL versionado con SHA-256)
  nucleo/          fila, comunidad, saludos, pedidos, cerebro, filtro, comandos,
                   anfitrión (turnos, autorizaciones, cocina), Programador, salud
  recetas/         intérprete de recetas Markdown → pasos con texto ya escrito
  conductor/       consumidor de referencia + clientes local y HTTP
  adaptadores/     falsos (OBS, voz, avatar, LLM); los reales llegan en hitos 2–5
  api/             FastAPI con tokens por cliente y personaje
  simulacion.py    shows completos sobre un reloj falso
personajes/
  _plantilla/      base para una VTuber nueva
  pixela/            personaje.yaml, frases, límites, escenas, avatar, recetas/
despliegue/        Dockerfile, compose.yaml para el NAS
pruebas/           invariantes, fila, caos, saludos, privacidad, comandos, API, aceptación
datos/             (fuera del repo) anfitrion.db, personajes/<slug>/nucleo.db, secretos/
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
| Ingesta | `eventos` | `eventos`, `latido` |
| Cerebro | `cerebro` | `contexto`, `propuestas` |
| Muse | `comandos`, `comunidad`, `observar` | `comandos`, `comandos/{id}/confirmar`, `interacciones`, `personas`, `vinculos`, `fila`, `alarmas` |
| Cocina | `cocina` | `/v1/cocina/tomar`, `/v1/cocina/{id}/latido`, `/v1/cocina/{id}/resultado` |

Una escritura que rompe una regla responde `409 {"codigo": "<regla>"}`.

## Siguiente

- **Hito 2:** pod de stream en contenedor (Chromium + FFmpeg + PulseAudio) contra RTMP local; decide si el video vive en Docker en la PC.
- **Hito 3:** avatar web (respiración, boca, balanceo al BPM) y voz de ElevenLabs con caché.
- **Hito 4:** escenas como rutas web y canción completa en el pod.
- **Hito 5:** ingesta real de Twitch/YouTube, Cerebro con OpenAI, importar `fans.json`.
- **Hito 6:** asistente de setup y segundo personaje. **Hito 7:** primer stream real.

Decisiones y diferencias con el documento de diseño: `docs/decisiones.md`.
