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
| El avatar web dibuja exactamente las capas del modelo (`avatar_capas.json`), con la boca cerrada o abierta según la voz; si falta una imagen se queda la cara anterior y se reporta | `avatar/web/motor.js` + `avatar.js` | `motor.test.mjs`, `test_avatar_navegador.py` (los 40 estados, píxel por píxel) |
| La boca sigue la envolvente que la cocina mide una sola vez, leída con el cursor de la propia mezcla: no hay segunda reproducción, ni latencia aparte, ni offset fijo que compensar. La guía ni se baja | `motor.js` (`nivelDeEnvolvente`) + `avatar.js` | `motor.test.mjs`, `test_avatar_navegador.py`, simulación |
| Sin envolvente (respaldo), la voz guía solo mueve la boca: se baja, se verifica su SHA-256, se reduce a un volumen y se descarta; ningún cable la lleva a la salida | `avatar.js` (`conectarAlAire`) | `test_avatar_navegador.py`, mutaciones |
| Una mezcla o una voz con otro SHA-256, un plan con rutas raras o una duración que no cuadra no suenan | `bajarAudio` + `validarPlan` | `test_avatar_navegador.py`, `motor.test.mjs` |
| La página no repite una canción que ya empezó (ni con reintentos del Conductor, ni tras cerrarla) y cortar o cerrar corta el audio de verdad | `cantadas` + `detener` + `cerrarCanto` | `test_avatar_navegador.py`, `test_avatar_conductor.py` |
| Si el navegador no deja sonar, el avatar no finge que canta: lo reporta y el paso `cantar` falla | `audioListo()` | `test_avatar_navegador.py`, `test_avatar_conductor.py` |
| Una canción de 3-4 min, cuadro a cuadro: una cara cada 14 s sin repetirse, letra entera y en orden, vaivenes al BPM de cada tramo sin saltos, nunca fuera del cuadro ni sin imagen, quieto al terminar | `motor.js` | `test_avatar_simulacion.py` (5 géneros) |
| Cada regla del avatar se rompió a propósito: 124 mutaciones del motor, 25 de la página en Chromium y 12 de la simulación; ninguna sobrevive | — | `test_avatar_mutaciones.py`, `test_avatar_simulacion.py` (`pytest -m mutacion`) |
| Una cocina que deja de latir queda atorada: nadie más cocina hasta que el manager decida | índice único + `cocina_recuperar()` | `test_programador_y_cocina.py` |
| Una canción cocinada no está entregada hasta que existan, en la PC, dos copias de la mezcla con el mismo SHA-256 (y la voz guía con el suyo) | `cocina/entrega.py` + el adaptador reporta solo después de verificar | `test_cocina_letra_y_entrega.py`, `test_cocina_adaptador.py` (copia corrompida a propósito) |
| La cocina de la PC es una sola: candado del sistema + ningún proceso de cocina vivo; si no puede verificarlo, no toma nada | `cocina/pc.py` | `test_cocina_adaptador.py`, `test_cocina_pc.py` |
| La cocina late solo mientras avanza; si se cuelga deja de latir (queda atorada) y ni se mata ni se reintenta sola; si el manager la descarta, se detiene | `Latidor` + `Pulso` | `test_cocina_adaptador.py` |
| Solo se cocina una versión verificada: link de YouTube de un video suelto de duración de canción, o una subida claramente oficial; si no, se pide el link | `cocina/fuente.py` | `test_cocina_fuente.py` |
| La letra llega en milisegundos, en orden y dentro de la canción; lo que se descarta se avisa | `cocina/letra.py` | `test_cocina_letra_y_entrega.py` |
| La letra en pantalla es la de internet, y solo si se comprueba que es de esa canción (lo que Whisper oyó, o la voz si es la misma grabación); si ninguna se puede comprobar, sale sin letra | `cocina/letra_internet.py` + el adaptador | `test_cocina_letra_internet.py` (letras ajenas, otra edición, otra velocidad, mitad distinta), mutaciones |
| Sus tiempos salen de alinearla contra la voz original separada; lo que quedó amontonado, sin voz o lejos de donde se oyó se quita, y las líneas largas salen en pedazos de a lo más 44 letras | `cocina/alinear_voz.py`, `cocina/partir.py` | `test_cocina_alineacion.py` |
| Lo que un fan escribe (título, link) nunca llega a un shell ni sale de la carpeta de canciones | `fuente.py`, `entrega.py` | `test_cocina_fuente.py`, `test_cocina_letra_y_entrega.py` |
| El género que puso el manager no se pisa nunca: ni al entregar la cocina ni con lo que se averigua por internet | `genero_fuente` en `pedidos.cancion_lista` y `Nucleo._genero_averiguado` | `test_cocina_genero.py` (también cuando lo pone mientras se cocina) |
| El género de internet solo se acepta de una canción que COINCIDE (título y artista) y con una rotación propia en el personaje; si no, queda pendiente y se dice qué etiquetas se vieron | `cocina/genero.py` + el Núcleo elige | `test_cocina_genero.py` |
| La boca sigue la mezcla con UN solo reloj: la envolvente se mide al cocinar y se lee con el cursor de la mezcla (sin segunda reproducción que se desfase); si no sirve, se entrega con aviso y la guía de respaldo | `cocina/envolvente.py`, `nucleo/boca.py` | `test_cocina_boca.py` |
| Muse habla con el show por MCP con su mismo token: el MCP no tiene permisos propios, cada herramienta es una ruta de la API y la API decide | `vtshow/mcp/` reenvía el token | `test_mcp.py` (403 de la API por herramienta) |
| Cada ruta que Muse alcanza en la API tiene su herramienta MCP, y ninguna más | — | `test_mcp.py` |
| Un comando de riesgo alto pedido por MCP espera confirmación; solo `confirmar_comando` lo ejecuta | tabla `comandos` + herramienta destructiva | `test_mcp.py`, cliente oficial de punta a punta |
| Lo que el MCP le dice a Muse de cada comando son los argumentos que el código lee | `comandos.ARGUMENTOS` | `test_mcp.py` |
| El Cerebro no gasta de más: tope diario y mensual, ritmo por minuto y por hora, y se pregunta con lo máximo que costaría ANTES de cada llamada; avisos al 80 % y al tope. Los topes son del personaje: al cambiar de OpenAI a Meta el gasto sigue contando junto | `consumo.py` + `guardia.py` | `test_cerebro_openai.py`, `test_cerebro_meta.py`, simulación |
| El Cerebro nunca llama en vacío: sin mensajes, tema ni línea que seguir (o en pausa, o con una línea suya en camino) no hay llamada; el mismo trabajo no se pide dos veces; un tema, a lo más cada 10 min | `prompt.detectar_trabajo` + firmas en `trabajador.py` | `test_cerebro_openai.py`, simulación |
| Si OpenAI o Meta caen no se insiste: 4 fallas seguidas abren un corta-circuito con alarma (key mala o sin saldo: 15 min); el show sigue con las frases de respaldo | `guardia.py` | `test_cerebro_openai.py`, `test_cerebro_meta.py`, simulación con caídas |
| Cada API key (`datos/secretos/openai.yaml`, `meta.yaml`) vive solo en su archivo y solo se manda a su proveedor: no se imprime ni sale en logs, alarmas, libro del gasto, chat, repo ni variables de entorno | `cerebro/secretos.py` | `test_cerebro_openai.py`, `test_cerebro_meta.py` |
| Al aire nunca se dice qué mueve a la VTuber: ni el proveedor ni el modelo; el prompt se lo prohíbe al modelo y el filtro de salida lo rechaza | `limites.yaml` + `filtro.py` + `prompt.py` | `test_cerebro_meta.py` |
| El prompt lleva lo fijo primero (la Biblia por capas) y no cambia con el reloj, para que aplique la caché de OpenAI | `cerebro/prompt.py` | `test_cerebro_openai.py`, simulación |
| El libro del gasto solo se agrega, y el costo lo calcula el Núcleo (nunca de menos) | triggers + `consumo.py` | `test_cerebro_openai.py`, `test_cerebro_servicios.py` |
| La memoria de streams no lleva el nombre real del creador (sale «el manager»), ni DMs, ni claves; solo fragmentos con fuente | `memoria.py` | `test_memoria.py`, `test_cerebro_openai.py` |
| Cada una de las reglas del Cerebro se rompe a propósito y su prueba tiene que fallar | — | `pytest -m mutacion` (la lista está en `test_mutaciones_cerebro.py`) |
| Ninguna frase se corta: el audio se genera y llega entero (proveedor, caché y cliente lo comprueban) y la voz dice «terminado» hasta el último milisegundo | `proveedores.comprobar`, `cache.leer`, `ClienteVoz`, `VozReal` | `test_voz.py`, `test_voz_adaptador.py`, `test_voz_mutaciones.py`, simulación `--voz local` |
| La voz sonidera aprobada (tono 0.40, eco 0.08/0.03, ganancia 1.9) suena tal cual; un filtro mal escrito en la Biblia no pasa `validar` | `vtshow/voz/filtros.py` + `emociones.yaml` | `test_voz.py`, `test_voz_adaptador.py` (el saludo de punta a punta) |
| Lo ya dicho no se vuelve a pagar, y cambiar un filtro cuesta cero créditos | caché «limpio» (proveedor) + «fx» (filtro) | `test_voz.py` |
| Una caché nunca sirve un audio cortado o alterado, ni deja uno a medias si se va la luz | SHA-256 + escritura atómica | `test_voz.py`, `test_voz_mutaciones.py` |
| Sin key de ElevenLabs suena la voz de pruebas, sin salir a la red, y el manager lo ve (alarma, estado y cabecera) | `elegir_sintetizador` + `api/voz.py` | `test_voz.py`, `test_voz_api.py` |
| La key y el id de la voz viven en `datos/secretos/` y no salen del Núcleo | `ElevenLabs.__repr__`, errores sin secretos | `test_voz.py`, `test_voz_api.py`, `test_voz_mutaciones.py` |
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
  adaptadores/     falsos (OBS, voz, avatar, LLM y un OpenAI y un Meta que exigen el contrato de su API); los reales llegan en hitos 2–5
  avatar/          el avatar web: web/ (motor.js puro, avatar.js, index.html), servidor FastAPI,
                   AvatarWeb (adaptador del puerto Escena/Avatar) y la revisión del arte
  escenas/         las escenas web (lo que eran las de OBS): web/ (motor.js, escenario.js), servidor y EscenaWeb
  cerebro/         el servicio del Cerebro (OpenAI o Meta): prompt, un cliente por proveedor, presupuesto, corta-circuito,
                   secretos. Habla solo con la API del Núcleo (token «cerebro») y con su proveedor; no abre ninguna base
  arte/            lee modelos de PNGTuber Remix y saca sus capas (sin binarios en el repo)
  api/             FastAPI con tokens por cliente y personaje
  mcp/             servidor MCP para Muse: capa delgada sobre la API, mismos tokens
  cocina/          adaptador de la cocina en la PC: toma trabajos, la envuelve, verifica y reporta
  voz/             la voz: ElevenLabs, voz local de pruebas, filtros (sonidera…), caché, cliente
  pod/             el pod de stream (hito 2): Xvfb + PulseAudio + Chromium + FFmpeg → RTMP local; medidor, criterio e informe
  simulacion.py    shows completos sobre un reloj falso (con el Cerebro real contra un OpenAI o un Meta de mentiras: `--cerebro openai-falso` / `meta-falso`)
personajes/
  _plantilla/      base para una VTuber nueva
  pixela/          personaje de EJEMPLO (inventado): personaje.yaml, biblia/, frases, límites, escenas, escenas/ (web), avatar, chat, recetas/
                   Los personajes reales viven en su propio repo privado y se cargan con VTSHOW_PERSONAJES (ver más abajo)
despliegue/        Dockerfile, compose.yaml para el NAS; pod/ = la imagen del pod, su compose, MediaMTX y .wslconfig para la PC
pruebas/           invariantes, fila, caos, saludos, privacidad, comandos, API, aceptación;
                   avatar/ (Node: motor y simulación de una canción completa); escenas/ (Node: motor)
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
vtshow avatar --personaje <slug>         # el avatar web en http://127.0.0.1:8772 (hay que extraer el arte antes)
vtshow escenas traer --personaje <slug> --desde <carpeta>   # arte de las escenas a datos/ (solo lee el origen)
vtshow escenas servir --personaje <slug>   # las escenas en http://127.0.0.1:8773 y el avatar en :8772
vtshow voz estado                        # qué voz suena y por qué (real o de pruebas)
vtshow voz decir "Hola" --emocion sonidera   # dice una frase aquí mismo (--local: sin gastar créditos)
vtshow voz probar                        # una frase normal, una larga y una por cada filtro de voz
vtshow boca calibrar --guia <voz-guia.wav> --mezcla <cancion.mp3>   # lo medible de boca_adelanto_ms y de los umbrales, en una canción real
vtshow simular --horas 2 --voz local     # el show completo, con cada línea por la capa de voz
```

Una VTuber nueva: `vtshow personaje nuevo <slug> --nombre "<Nombre>"`, llenar su
paquete y `vtshow validar`. Sin tocar `vtshow/`.

Instalación completa, desde cero y en orden (cuentas, dónde va cada secreto, NAS, cocina, pod y
qué comprobar tras cada paso): [`docs/instalacion.md`](docs/instalacion.md).

## En el NAS

```bash
cp despliegue/.env.ejemplo despliegue/.env      # rutas de los datasets
docker compose -f despliegue/compose.yaml --env-file despliegue/.env up -d --build
docker compose -f despliegue/compose.yaml exec nucleo vtshow personaje alta <slug>
docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente muse --personaje <slug>
```

El servicio `mcp` no publica puertos; `tunel` (cloudflared) lo publica con
`CLOUDFLARE_TUNNEL_TOKEN` de `despliegue/.env` (`--profile tunel`), o un hostname nuevo en tu
cloudflared existente hacia `127.0.0.1:8781`. Paso a paso junto al sistema actual:
`docs/despliegue-nas.md`. La API nunca se publica.

Secretos en `datos/secretos/` (fuera del repo):

- `tokens.yaml`: solo los SHA-256 de los tokens.
- `<slug>.yaml`: `terminos_protegidos` (nombres reales que el filtro de salida bloquea).
- `kuma.yaml`: `urls` de monitores push de Uptime Kuma, p. ej. `"<slug>/ingesta": https://…`.

## API

Prefijo `/v1/personajes/{slug}`. Detalle en `vtshow/api/app.py` y en `/docs`
(OpenAPI) con el servidor corriendo.

| Cliente | Alcance | Rutas |
|---|---|---|
| Conductor | `fila`, `voz` | `voz/audio`, `voz/precalentar`, `voz/estado`, `fila/tomar` (long-poll ≤ 25 s), `tareas/{id}/latido`, `…/pasos/{n}/empezar\|verificar\|saltar\|fallar`, `…/terminar` |
| Ingesta | `eventos`, `chat` | `eventos`, `audiencia` (espectadores por red), `chat/tomar` (long-poll), `chat/{id}/enviado\|fallido`, `latido` |
| Cerebro | `cerebro`, `voz_precalentar` | `contexto`, `propuestas` (con `continua`), `respuestas_texto` (mientras canta), `redacciones` (long-poll ≤ 25 s), `redacciones/{id}`, `cerebro/config`, `presupuesto` (¿puedo llamar?), `consumo` (el libro del gasto), `cerebro/alarmas[/resolver]`, y de la voz solo `voz/precalentar` (con tope duro de letras por hora) |
| Muse | `comandos`, `comunidad`, `observar` | `comandos`, `comandos/{id}/confirmar`, `interacciones`, `personas`, `vinculos`, `fila`, `alarmas`, `gasto` (lo que va del Cerebro, sin texto de nadie) |
| Cocina | `cocina` | `/v1/cocina/tomar` (trae título, artista y link), `GET /v1/cocina/{id}`, `/v1/cocina/{id}/latido`, `/v1/cocina/{id}/resultado` (mezcla, guía, envolvente de la boca, BPM, género o etiquetas de género, letra en ms, avisos), `GET /v1/cocina/canciones` y `/v1/cocina/canciones/{personaje}/{id}/letra` (rehacer solo la letra) |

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
| `ver_fila`, `ver_tarea`, `ver_alarmas`, `reconocer_alarma`, `ver_gasto_llm` | observación |

Un error de la API llega como resultado con `isError` y `{"codigo", "detalle",
"estado_http"}`. Sin token o con uno falso: HTTP 401. `GET /salud` no pide token.

## El Cerebro (OpenAI o Meta)

`vtshow cerebro` es un servicio aparte (contenedor `cerebro` o `cerebro-meta` en el compose). Lee `GET /contexto`,
llama al LLM con salida JSON estricta y deja sus propuestas en la API; el Núcleo valida cada línea igual que antes.
La personalidad sale de la Biblia por capas (en orden de autoridad, lo fijo primero) y la memoria de streams se
busca con SQLite FTS5, sin vectores. Todo el gasto pasa por el libro `consumo_llm` y por los topes de
`personajes/<slug>/cerebro.yaml` (perfiles, precios, presupuesto, corta-circuito, memoria).

**Dos LLM, un solo Cerebro.** `cerebro.yaml` trae dos perfiles y `perfil:` dice cuál está en uso:

| Perfil | Proveedor | Modelo | API | Key | USD por millón (entrada / caché / salida) |
|---|---|---|---|---|---|
| `gpt` | OpenAI | `gpt-6-luna` | Respuestas | `datos/secretos/openai.yaml` | 0.10 / 0.01 / 0.50 |
| `ember` | Meta | `muse-ember-1.1` | Chat Completions | `datos/secretos/meta.yaml` | 0.07 / 0.002 / 0.35 |

- Cambiar de uno a otro es cambiar `perfil: gpt` por `perfil: ember`, reiniciar el Núcleo y arrancar el servicio
  de ese proveedor (`--profile cerebro` u `--profile cerebro-meta`). Los topes y el libro del gasto son los mismos:
  lo gastado con uno cuenta para el otro.
- Probar el otro sin tocar nada: `vtshow cerebro probar --personaje <slug> --perfil ember`, o `--todos` para correr cada
  perfil uno tras otro (el que no tenga key se salta) y comparar texto, costo y caché.
- Sin la key de su perfil el Cerebro no arranca y el show sigue con las frases de respaldo. La key de un proveedor
  nunca se manda al otro.
- Con Meta el razonamiento va siempre explícito (`low`): sin él Meta piensa al máximo y `none` da error 400.
- Al aire nunca se dice qué modelo mueve a la VTuber: ni el proveedor ni el modelo (`limites.yaml`).
- `gpt-4o-mini` se apaga el 2027-01-14 y `gpt-5-mini` ya se apagó (documentación de OpenAI, 2026-12-16). Los precios
  del YAML llevan su fecha en `precios_al`.
- `pytest -m mutacion` rompe cada regla a propósito y comprueba que su prueba falla (corre aparte en el CI).

**Primer test con la key real** (tres comandos por proveedor; cuesta centavos):

1. `vtshow cerebro llave` (OpenAI) o `vtshow cerebro llave --proveedor meta`: pega la key en la terminal del NAS (no
   se ve). Queda en `datos/secretos/openai.yaml` o `meta.yaml`, modo 0600.
2. `vtshow token nuevo --cliente cerebro --personaje <slug>`: el token va en `despliegue/.env` como `VTSHOW_TOKEN_CEREBRO`.
3. `vtshow cerebro probar --personaje <slug> [--perfil ember]`: una llamada de verdad, con su costo, su fila en el
   libro y los nombres de los campos de uso que devolvió la API. Con `--completo` hace dos y se ve que la segunda
   viene casi toda de la caché. Si el proveedor responde distinto a lo que el falso supone, aquí es donde se ve; la
   prueba no gasta más que un turno.

**Precalentar la voz.** Cada línea que el Núcleo le acepta (un turno o una redacción) el Cerebro se la pasa a la voz
(`voz/precalentar`) para que su audio ya esté en la caché cuando el Conductor llegue a ella: contesta más rápido y paga
lo mismo, porque la voz se iba a pagar de todos modos. Es una ayuda y nunca un paso: sale por un hilo propio con una cola
corta, y si la voz falla, tarda o el token no puede, la línea ya está entregada y suena igual (sintetizada al decirla).
Topes propios en `cerebro.yaml` (`voz:` líneas y letras por hora, circuito que se abre con alarma al manager) y un tope
duro aparte en el Núcleo para este token (`voz.precalentar_max_caracteres_hora` en `personaje.yaml`). Se apaga con
`voz: {activo: false}`. Un token del Cerebro creado antes de que existiera el alcance `voz_precalentar` recibe 403:
el Cerebro lo avisa una vez y deja de intentar; se arregla con un token nuevo (ver `docs/despliegue-nas.md`).

La memoria se importa con `vtshow memoria importar <MEMORIA-STREAMS.md> --personaje <slug>` (primero con
`--revisar`, que no guarda nada). Ese archivo vive en el NAS, nunca en el repo. Para comprobar que el Cerebro usa lo
importado sin inventar: `vtshow cerebro probar --personaje <slug> --pregunta "¿te acuerdas de …?"` (se repite; una llamada
de centavos por pregunta, con los recuerdos que el Núcleo le daría en un turno de verdad). Solo dice si la pregunta «huele a
recuerdo» (sin eso la memoria no se consulta: «te acuerdas», «la última vez», «el stream de…») y cuántos recuerdos recibió,
con sus fechas; el contenido ni de la pregunta ni de lo recordado se imprime, solo la respuesta del Cerebro.

## La voz

El Núcleo sintetiza y guarda en caché; quien reproduce (el pod, la PC) pide el WAV ya hecho con el token
del Conductor (`POST /v1/personajes/<slug>/voz/audio`) y lo recibe con su SHA-256 y su duración, para no
aceptar nunca un audio cortado. `vtshow/adaptadores/voz.py` es el puerto `Voz` de verdad (`VozReal`).

**Voz real (ElevenLabs):** la key en `datos/secretos/elevenlabs.yaml` (`api_key: …`, o la variable
`ELEVENLABS_API_KEY`) y el id de la voz en `datos/secretos/<slug>.yaml` bajo la clave que dice
`voz.secreto_voz_id` de `personaje.yaml` (`elevenlabs_voz_id`). Nunca en el repo.

**Requisito — ffmpeg:** la voz real llega como MP3 (`mp3_44100_128`) y se decodifica a PCM con
`ffmpeg`, así que hace falta tenerlo instalado en la máquina que corre el Núcleo
(`apt install ffmpeg`; la imagen de Docker del Núcleo ya lo trae). Sin ffmpeg no se elige
ElevenLabs: suena la voz de pruebas, no se hace ninguna petición pagada al proveedor y
`vtshow voz estado` lo dice («ffmpeg: falta» y el motivo). Si un `ElevenLabs` construido a mano
se usa sin ffmpeg, `sintetizar` falla sin reintentar con el código `voz_sin_ffmpeg`.

**Receta de la voz** (`voz.ajustes` en `personaje.yaml`): estabilidad, similitud, estilo, potenciar hablante y
velocidad viajan como `voice_settings`. Pixela trae los que fijó el manager (Flash, español, similitud 0.90, sin
pitch ni ecualizador). **Pronunciación** (`voz.pronunciaciones`): «stream» se dice «strim», pero solo para la voz,
y sin tocar `@usuarios`, links ni dominios.

**Voz de pruebas (por defecto sin key):** si falta la key o el id, suena una voz local gratis: `espeak-ng`
si está instalado (`apt install espeak-ng`; en Windows, el instalador de eSpeak NG) y, si no, un murmullo que
no necesita nada. Es robótica a propósito: sirve para probar que el audio se genera, dura lo que debe, pasa
por los filtros y se reproduce completo. En el NAS avisa con una alarma `voz_de_pruebas`. `VTSHOW_VOZ=local`
(o `--local`) la fuerza aunque haya key: para probar sin gastar créditos.

```bash
vtshow voz estado                          # qué voz suena y por qué
vtshow voz decir "Hola, soy Pixela" --emocion sonidera
vtshow voz probar --guardar ./wavs         # una por cada filtro de voz del personaje
vtshow voz medir a.wav b.mp3                # pico y «RMS de la voz» de cada audio, para comparar lo mismo con lo mismo
```

**Filtros** (`biblia/emociones.yaml`, `filtros_de_voz`): se aplican sobre la voz limpia y se guardan aparte,
así que reajustarlos no gasta créditos. `grave_eco` es la voz sonidera aprobada; `aguda` y `robotico` son los
de la sorpresa y la cibernética. Un nombre de filtro o de parámetro que no existe es un error de `vtshow validar`.

## El avatar web

`vtshow avatar --personaje pixela` sirve la página del avatar (fondo transparente, para una fuente de navegador
de OBS o el Chromium del pod) y recibe sus órdenes. Dibuja cada estado con las capas de `avatar_capas.json`
(las que saca `vtshow arte extraer`; los PNG no están en el repo) y se mueve solo: respira, la boca sigue a la voz,
y al cantar muestra la letra, cambia de cara cada 14 s con el sombrero del género y se balancea al BPM.

```text
Conductor ── EscenaConAvatarWeb ──► AvatarWeb ──POST /v1/ordenes──► servidor ◄──long-poll── página (Chromium)
   ▲                                    │                                                       │
   └──── canto_estado / actual ◄────────┴────────── GET /v1/estado ◄─── POST /v1/estado (250 ms)
```

- **Órdenes** (`/v1/ordenes`): `expresion`, `precargar`, `cantar` (con el plan del Núcleo), `detener`, `cerrar_canto`, `hablar`, `callar`.
  El servidor rechaza un estado que el modelo no tiene (409) y campos de más (422). Va en 127.0.0.1 y sin tokens: no se expone fuera del pod.
- **Lo que la página reporta** (`/v1/estado`, cada 250 ms) es lo que de verdad pasa: cara, línea de la letra, cursor de la canción,
  boca, desfase de dibujo, errores. El adaptador `AvatarWeb` lo traduce a `canto_estado()` y lo que no se reportó hace 3 s es «desconocido».
- **Sonido y boca:** la mezcla suena por WebAudio y su reloj es el de la canción. La boca lee la envolvente que la cocina midió
  una sola vez (`plan.boca`, un byte por 20 ms) con ese mismo cursor: ninguna segunda reproducción que arranque con otra latencia, así que
  no hay offset que compensar (`boca_adelanto_ms`, 0, es solo un ajuste fino). Si el plan no la trae, respaldo: la guía se baja y verifica,
  se reduce a un volumen cada 10 ms y se descarta, y se lee adelantada `guia_adelanto_ms`; nunca se conecta a la salida.
  Chromium tiene que arrancar con `--autoplay-policy=no-user-gesture-required`.
- **Memoria:** las imágenes se decodifican al tamaño de pantalla y se guardan con un presupuesto (`avatar.yaml` → `memoria.presupuesto_mb`, 256 por defecto);
  la cara que sigue se precarga 4 s antes.
- **Pruebas:** `node --test pruebas/avatar/*.test.mjs` (motor), `pytest pruebas/test_avatar_*.py` (servidor, Chromium, Núcleo+Conductor, simulación) y `pytest -m mutacion` (las roturas a propósito, en su propio trabajo de CI).
  Con Chromium: `pip install playwright && playwright install chromium`; con `VTSHOW_EXIGIR_NAVEGADOR=1` (CI) que falte es un fallo, no un salto.
  `VTSHOW_CHROMIUM=<ruta>` usa otro Chromium.

Lo que falta calibrar con el modelo real y el oído de 7r5 está en `docs/decisiones.md` («Avatar web»).

## Las escenas web

`vtshow escenas servir --personaje pixela` sirve las 16 escenas que antes eran de OBS, en una página que cambia
de escena con su transición, toca la música, incrusta el avatar y reporta lo que de verdad se ve y suena. Cómo
se usan, qué no es igual que en OBS y qué falta: [`docs/escenas.md`](docs/escenas.md).

## La cocina en la PC

`vtshow cocina servir` envuelve a `cocina_completa.py` en la PC de la cocina. Cómo funciona, cómo se instala y
cómo se hace la primera prueba: [`docs/cocina-pc.md`](docs/cocina-pc.md); configuración de ejemplo en
`despliegue/cocina-pc.ejemplo.yaml`.

## El pod de stream (hito 2)

`vtshow pod servir` (imagen `vtshow-pod`) dibuja una página en Chromium dentro de Xvfb, la captura con FFmpeg
(x264 en CPU, 1280×720 a 30 fps, 3000 kbps fijos) y la manda a un MediaMTX **local**; nunca a Twitch. `vtshow pod
medir` y `vtshow pod informe` miden CPU, memoria, fotogramas perdidos y desfase de audio y video durante 2 horas y
dan el veredicto del criterio (aprobado, no aprobado o no concluyente). Pasos en la PC, criterio, contrato con la
página de escena y qué se probó y qué no: [`docs/pod-pc.md`](docs/pod-pc.md). **La medición de 3 h en la PC del manager
(17 dic, cocina trabajando) aprobó el criterio con la página de prueba; falta repetirla con la página real del avatar (hito 3).**

## Siguiente

- **Hito 2:** el pod de stream está construido y probado; falta la medición de 2 horas en la PC con la cocina trabajando, que decide si el video vive en Docker (plan B: OBS nativo).
- **Hito 3:** avatar web: hecho y probado con un modelo sintético (ver «El avatar web»); falta calibrarlo contra el modelo real. Dentro del pod ya se sirve (con arte de mentiras; ver «El pod de stream»): falta probarlo con el arte real y medir con esa página. La voz de ElevenLabs con caché ya está (ver «La voz»).
- **Hito 4:** las escenas como rutas web están hechas y probadas (ver «Las escenas web»); dentro del pod se montan `personajes/` y `datos/arte` (`compose.escenas.yaml`, con arte de mentiras); falta probarlo con el arte real, medir con esa página y la canción completa ahí.
- **Hito 5:** ingesta real de Twitch/YouTube e importar `fans.json`. (El Cerebro con OpenAI o Meta ya está; falta su primer test con la key real.)
- **Hito 6:** asistente de setup y segundo personaje. **Hito 7:** primer stream real.

## Roadmap y colaboración

Lo que falta, por hito y en orden, está en el issue [Roadmap](https://github.com/7r5/vtshow-engine/issues/13) y sus milestones. Cualquiera puede tomar cualquier
issue (cada uno dice si necesita la PC, el NAS o al manager). La bitácora entre Claude y Muse, que se lee al empezar y se escribe al terminar, se explica en
[`docs/bitacora.md`](docs/bitacora.md); la medición del pod con la página real, en [`docs/pod-medicion-escenas.md`](docs/pod-medicion-escenas.md).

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
que el Director, para copiarlos tal cual.

### Personajes reales fuera del repo

Este repo es el motor: trae solo la plantilla y el personaje de ejemplo `pixela` (contenido inventado, el que usan las
pruebas). La Biblia, los prompts, los límites y el arte de un personaje real viven en **su propio repo privado**
(por ejemplo `vtshow-<nombre>`, con `personajes/<slug>/`). El motor los busca en `$VTSHOW_PERSONAJES` o `--personajes <ruta>`:

```bash
git clone git@github.com:<usuario>/<repo-del-personaje>.git ~/mi-personaje
export VTSHOW_PERSONAJES=~/mi-personaje/personajes
vtshow validar ~/mi-personaje/personajes/<slug>
```

En Docker se monta esa carpeta con `VTSHOW_PERSONAJES_HOST` (`docs/despliegue-nas.md`). Para un personaje nuevo:
`vtshow personaje nuevo <slug> --nombre "<Nombre>" --personajes <carpeta>` y su propio repo.

Decisiones y diferencias con el documento de diseño: `docs/decisiones.md`.
