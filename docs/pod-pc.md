# El pod de stream en la PC (hito 2)

Un contenedor que dibuja una página web, la captura y la manda como video + audio a un servidor RTMP **local**
(MediaMTX). **No transmite a Twitch**: si el destino no es local el pod se niega a arrancar. Sirve para una sola
cosa: medir en la PC del manager si el video puede vivir en Docker (criterio del hito 2). **La medición de 3 h del
2026-12-17, en la PC y con la cocina trabajando, aprobó el criterio con la página de prueba** (CPU 12.4 % de la máquina
en la peor ventana de 5 min, 0.007 % de fotogramas perdidos, desfase final −48 ms, memoria estable, cocina activa en el
100 % de las ventanas de 10 min). Esa página es mínima. **Con la página real del avatar (17 dic, 3 h) también aprobó el criterio, con una salvedad**: la
página dejó de reportar su estado hacia los 57 min y la corrida no lo vigila (CPU 17.5 %, desfase final −25 ms, memoria +10 MB/h; ver `docs/decisiones.md`
y el issue #65). **Repetida con la página corregida (21-22 dic, 3 h, issue #19): aprobó y la página reportó fresca en todas las muestras** (CPU 18.2 %, desfase final −26 ms, memoria +1.1 MB/h; ver `docs/decisiones.md`). **Con las escenas pesadas del personaje real (issue #30, 22 dic): cambios de escena de ~2.1–2.3 s, 30 min en la escena de video con todas las medidas en verde y 30 min en la de canto con todo en verde salvo la memoria (+143.9 MB/h, sobre todo de Chromium), cuyo arreglo vive en el issue #183** (ver «Las escenas y el avatar de un personaje dentro del pod»). Lo demás que aquí se probó fue en un sandbox de 4 hilos (ver «Qué se probó y qué no»).

```text
 ┌──────────────────────────── contenedor `pod` ─────────────────────────────┐        ┌── `mediamtx` ──┐
 │ Xvfb 1280×720 → Chromium (kiosco) ─┐                                       │  RTMP  │ rtmp://…/escena│
 │ escena (HTML) ─────────────────────┤→ FFmpeg x264 (CPU) + AAC ───────────────────────→│  (solo local)  │
 │ PulseAudio, sumidero «escena» ─────┘   1280×720 · 30 fps · 3000 kbps fijos │        └────────────────┘
 └────────────────────────────────────────────────────────────────────────────┘
```

## Pasos en la PC

Una vez (Windows + Docker Desktop con WSL 2):

1. **Límites de WSL.** Copia `despliegue/pod/wslconfig.ejemplo` a `C:\Users\<tú>\.wslconfig`, ajusta `memory` y
   `processors` a tu PC, y corre `wsl --shutdown`. Esto limita a **toda** la máquina virtual de Docker, no solo al pod:
   que no sea tan bajo que ahogue al pod (el pod no lleva límite propio a propósito: un tope haría que la medición
   saliera «bien» porque lo ahogaron).
2. **Hilos de tu PC.** El criterio dice «≤ 25 % de la máquina (unos 4 de 16 hilos)». Si tu CPU no tiene 16 hilos,
   crea `despliegue/pod/.env` con `VTSHOW_POD_HILOS_MAQUINA=<tus hilos lógicos>`.
3. **psutil en Windows** (para el registro de que la cocina corría): `pip install ".[pc]"` desde la raíz del repo.

**Calibrar el desfase de audio (5 min, antes de la medición de 2 h).** El audio llega unos 100–150 ms antes que
la imagen en los dos entornos donde se probó (un sandbox y el runner del CI: −120 y −150 ms, con el audio antes).
Es un desfase **constante** (no crece con el tiempo) que depende de la máquina, y con el umbral de 100 ms bastaría
para no aprobar un pod sano. Antes de las 2 h: levanta el pod (paso 1 de abajo), corre
`docker compose -f despliegue/pod/compose.yaml exec pod vtshow pod medir --minutos 5 --carpeta /medicion/calibrar --desfase-min 1`
y lee en `informe.md` el «desfase al final» (negativo = el audio llega antes). Pon en `despliegue/pod/.env`
`VTSHOW_POD_AUDIO_RETARDO_MS=<ese número sin el signo>` (p. ej. −150 → `150`), recrea el pod
(`docker compose … up -d`) y vuelve a medir 5 min: el desfase debe quedar entre −50 y +50 ms. Si cambia entre
medidas más de ±40 ms no es constante: no lo corrijas con esto, dilo.

*Calibrado en la PC del manager (2026-12-16):* `VTSHOW_POD_AUDIO_RETARDO_MS=115`. Sin retardo, la primera corrida de
5 min con el pod recién levantado fue de −76 a −115 ms; con 115 puesto, la segunda salió plana (−24, +3, −2, −10, −2,
+2 ms; final +2 ms), con CPU 6.5 % de la máquina y 0 fotogramas perdidos de 4,954. Se lee como un arranque en frío
que se asienta, **no como una deriva**, pero eso solo lo confirma la medición de 2 h (mide el desfase al inicio,
cada 30 min y al final). Si calibras de nuevo, deja que el pod lleve unos minutos arriba antes de la corrida de 5 min.

Cada medición:

```powershell
# 1) Levantar el pod y el servidor local
docker compose -f despliegue/pod/compose.yaml up -d --build
docker compose -f despliegue/pod/compose.yaml ps          # el pod debe pasar a «healthy» (1–2 min)
# opcional, para verlo: ffplay rtmp://127.0.0.1:1935/escena

# 2) Poner a la cocina a trabajar durante TODA la medición (encola canciones de sobra para 3 h) y,
#    en otra terminal de Windows, registrar la CPU de la PC. El archivo va en la carpeta de la medición:
mkdir despliegue\pod\medicion\2026-12-17
vtshow pod anfitrion --salida despliegue\pod\medicion\2026-12-17\anfitrion.csv --cocina-patron cocina_completa

# 3) Medir 3 horas, de las cuales la primera es calentamiento y no cuenta (queda corriendo aunque cierres la terminal).
#    El calentamiento se declara AQUÍ, antes de medir: queda en meta.json y el informe lo usa. Para una medición sin
#    calentamiento (como la primera, de 2 h) se omite --calentamiento-min y se mide con --horas 2.
docker compose -f despliegue/pod/compose.yaml exec -d pod sh -c "vtshow pod medir --horas 3 --calentamiento-min 60 --carpeta /medicion/2026-12-17 --cocina /medicion/2026-12-17/anfitrion.csv > /medicion/2026-12-17/medir.log 2>&1"

# 4) Ver cómo va (cada 10 s se agrega una muestra) y, al terminar, leer el veredicto
docker compose -f despliegue/pod/compose.yaml exec pod tail -n 3 /medicion/2026-12-17/medir.log
type despliegue\pod\medicion\2026-12-17\informe.md
```

Reglas de la medición: no reiniciar el pod ni Docker (si se reinicia, el informe lo dice y no se puede aprobar),
no dormir la PC, y dejar el `anfitrion` corriendo hasta que `medir` termine. Al terminar `medir` escribe
`informe.md` e `informe.json` junto a los datos crudos (`muestras.jsonl`, `sondas.jsonl`, `desfases.jsonl`,
`capturas/NNNN.jpg`, una por minuto). Se puede volver a evaluar con otros umbrales sin medir de nuevo:
`docker compose … exec pod vtshow pod informe /medicion/2026-12-17 --cocina /medicion/2026-12-17/anfitrion.csv --cpu-max 30`.

La salida de `medir` e `informe` termina con **0 = aprobado**, **1 = no aprobado**, **2 = no concluyente**.

Además del veredicto, `informe.md` trae secciones **informativas** que no lo cambian: la memoria por tramos de 15 min y el
crecimiento de la primera y la segunda mitad (para ver si se asienta o sigue creciendo), cuánto crece cada programa y cada
componente de la memoria del contenedor, y la cocina activa por tramos de 15 min (para ver *cuándo* se paró). El desglose
por componente solo existe en mediciones hechas con esta versión. Se puede volver a generar el informe de una medición
vieja con `vtshow pod informe` y se obtiene lo que sus datos permitan.

La sección «Páginas enormes (THP) y el escalón de FFmpeg» dice el mayor salto de memoria de FFmpeg (+MB en 6 min) y cuánto de él
son páginas enormes del kernel (`AnonHugePages`). Sirve para saber si el escalón único que FFmpeg dio en las corridas largas
(~+135 MB, una vez, hacia la hora de vida) es de ahí; si lo es, se verá que casi todo el salto es THP y que `khugepaged` juntó
páginas a la vez. Los datos crudos están en `muestras.jsonl` (`procesos.<programa>.thp_bytes`, `cgroup.detalle.anon_thp`, `thp`)
y `meta.json` (`thp`: modo del kernel y ritmo de `khugepaged`).

Para mirarlo en un pod que ya está corriendo, sin cambiar nada (solo lectura; da el modo de THP, los contadores del kernel y lo que
tiene en páginas enormes cada programa): `docker compose -f despliegue/pod/compose.yaml exec -T pod sh -s < despliegue/pod/diagnostico-thp.sh`
(con los mismos `-f` con que se levantó). Si `AnonHugePages` de FFmpeg ronda los 130 MB o más con ~500 MB residentes, el escalón es de ahí.

**FFmpeg arranca sin páginas enormes (issue #15).** El pod lanza FFmpeg con `python -m vtshow.pod.sin_thp -- ffmpeg …`, que le pone
`PR_SET_THP_DISABLE` y luego se reemplaza por FFmpeg (mismo pid, mismas señales). El diagnóstico de arriba lo muestra: la línea de
`ffmpeg` trae `THP_enabled: 0` y `AnonHugePages` cerca de 0. Si el kernel no deja poner la marca, el registro de FFmpeg dice
«no se pudieron apagar las páginas enormes» y FFmpeg arranca igual. Para medir el «antes» a propósito, `VTSHOW_POD_FFMPEG_THP=1`
en el `.env` del pod deja a FFmpeg con THP. **Cómo se confirma:** en la medición larga del issue #19 (o una de ~90 min con
`vtshow pod medir --minutos 90`) la sección de THP del informe debe dar FFmpeg con casi 0 MB en páginas enormes y sin el escalón de
~+135 MB después del minuto 50. **Confirmado en la medición de 3 h del 21-22 dic (#19):** FFmpeg con 0 MB en páginas enormes
al empezar y al terminar, y ningún salto de 20 MB o más en 6 min (ver `docs/decisiones.md`).

## El criterio y el veredicto

| Medida (umbral del documento de diseño) | Cómo se calcula aquí |
|---|---|
| CPU sostenida ≤ 25 % de la máquina | CPU del contenedor entero (cgroup) menos la de la propia medición, en la **peor ventana de 5 min**, entre `VTSHOW_POD_HILOS_MAQUINA` (16). Se salta el calentamiento (2 min) |
| Fotogramas perdidos < 0.5 % | (duplicados + descartados que cuenta FFmpeg) / fotogramas totales, tras el calentamiento |
| Desfase de audio y video < 100 ms **al final** | Destello y pitido simultáneos de la página, leídos en el stream; mediana de unos 6 pares (la lectura final, la que decide, lee 26 s: unos 12 pares); resolución ±20 ms. Se mide al inicio, cada 30 min y al terminar. Si la lectura final se dispersa más de lo que explica la resolución (más de 40 ms entre pares) el informe lo dice y se exige además que la mediana de las últimas 3 lecturas pase (nunca afloja: la final sola ya tiene que pasar) |
| Memoria estable | Memoria de trabajo del contenedor (como `docker stats`); pendiente por mínimos cuadrados tras 10 min de calentamiento (o tras el calentamiento declarado, si es más largo); pasa si crece ≤ 5 % por hora |

Condiciones sin las cuales ningún número vale (si faltan, el resultado es **no concluyente**, nunca «aprobado»):
lo que cuenta dura ≥ 2 h (sin el calentamiento declarado, si lo hay); el pod no se reinició; la cocina estuvo activa
(≥ 5 % de CPU de la máquina, de promedio, en ≥ 50 % de las ventanas de 10 min, según el registro de la PC: la cocina baja
a casi cero entre etapas y eso no es «parada»); y el stream tiene el perfil pedido (1280×720, ~30 fps, AAC 48 kHz,
fotograma clave cada 2 s). Si **alguna medida falla** el resultado es **no aprobado**, falten o no otras cosas.

- **Aprobado →** hito 3: el avatar web y la voz dentro del pod. Antes, repetir la medición con la página real del
  avatar (carga distinta de la de prueba).
- **No aprobado →** plan B del documento de diseño, sin tocar el Núcleo: OBS nativo detrás del mismo puerto
  Escena (adaptador `obs_ws`), o mover el pod a otra máquina. Antes de decidir, mirar la tabla «Por programa» del
  informe (quién gasta) y si basta bajar el preset (`VTSHOW_POD_PRESET=superfast`) o los fps.

## Las escenas y el avatar de un personaje dentro del pod (hito 3)

Con `despliegue/pod/compose.escenas.yaml` el pod deja de mostrar la página de prueba y transmite el **show de un personaje**:
las escenas web ([`escenas.md`](escenas.md)) con el avatar incrustado, la música y la marca para medir el desfase. Se suma al
compose del hito 2 (no lo reemplaza) y el motor sigue sin saber de personajes: el pod recibe sus carpetas montadas.

| Qué | De dónde | Dónde queda en el pod |
|---|---|---|
| `personajes/` (páginas, escenas, `avatar.yaml`, manifiestos) | `VTSHOW_PERSONAJES_HOST`: la carpeta `personajes/` del repo del personaje. Sin ella, la de este repo (plantilla y el personaje de ejemplo `pixela`) | `/app/personajes`, solo lectura |
| El arte: el avatar extraído y los archivos de las escenas | `VTSHOW_ARTE_HOST`: la carpeta `datos/arte` de esta máquina (obligatoria) | `/datos/arte`, solo lectura |
| Las canciones cocinadas (mezcla, guía, envolvente, letra) | `VTSHOW_CANCIONES_HOST`: la carpeta `datos/personajes/<slug>/canciones` de esta máquina (obligatoria) | `/datos/personajes/<slug>/canciones`, solo lectura |

De `datos/` entran **solo `arte/` y la carpeta de canciones del personaje**: ahí también van las bases, la voz y los secretos del resto del sistema y el pod, que muestra
páginas web, no los necesita. Las canciones entran por su carpeta porque ahí las deja la cocina y la `ref` de la fila es relativa a la
carpeta del personaje (`canciones/…`): el servidor del avatar las sirve en `/audio/<ref>` y la página verifica el SHA-256 de cada una antes de tocar. Las dos rutas tienen que existir: si no, Docker no arranca el pod (no crea una carpeta vacía
en su lugar) y, si falta o cambió un archivo del arte, el pod **no sale al aire** y su motivo dice cuál (el show verifica cada archivo
contra su manifiesto de SHA-256 antes de servir). No se publica ningún puerto: el show (`127.0.0.1:8773`) y el avatar
(`127.0.0.1:8772`) viven dentro del pod, como Chromium.

**Poner en marcha** (en `despliegue/pod/.env`; en Windows, rutas con `/`, p. ej. `C:/ruta/datos/arte`; opcional
`VTSHOW_POD_ESPERA_ARRANQUE_S`: súbela si el pod sale con «escena no quedó listo en 60 s»):

```text
VTSHOW_PERSONAJE=<slug del personaje>
VTSHOW_PERSONAJES_HOST=<carpeta personajes/ del repo del personaje>
VTSHOW_ARTE_HOST=<carpeta datos/arte de esta máquina>
VTSHOW_CANCIONES_HOST=<carpeta datos/personajes/<slug>/canciones de esta máquina>
```

```powershell
docker compose -f despliegue/pod/compose.yaml -f despliegue/pod/compose.escenas.yaml up -d --build
docker compose -f despliegue/pod/compose.yaml -f despliegue/pod/compose.escenas.yaml ps      # «healthy»: el arranque verifica el arte, puede tardar más que el de prueba
docker compose -f despliegue/pod/compose.yaml -f despliegue/pod/compose.escenas.yaml exec pod vtshow escenas ir "EN VIVO"
```

Los dos `-f` van en **cada** comando (`up`, `ps`, `exec`, `down`). Con el compose del hito 2 solo, el pod vuelve a la página de prueba.

- **Cambiar de escena para revisarla en el stream:** `vtshow escenas ir "<NOMBRE>"` dentro del pod. Manda la orden y **espera a que la
  página diga que ya la muestra** (0 = sí, 1 = no la aceptó o no lo confirmó, 2 = no hay servidor). El show abre en la escena `inicial` del
  personaje, que puede no tener avatar (YA COMENZAMOS): antes de medir con el avatar en pantalla, `escenas ir "EN VIVO"`. Tras un reinicio
  del pod vuelve a la inicial.
- **Medir con la página real:** igual que antes (pasos de «Cada medición»), con los dos `-f` y `escenas ir "EN VIVO"` antes de `medir`. Guía paso a paso, con la comprobación previa y la calibración: [`pod-medicion-escenas.md`](pod-medicion-escenas.md). Por defecto
  `VTSHOW_POD_ESCENA_URL` es `http://127.0.0.1:8773/?medir=1`: el show agrega el destello y el pitido de cada 2 s que `medir` necesita para el
  desfase. Para verlo sin la marca (p. ej. con `ffplay`), ponla sin `?medir=1` en el `.env`.
- **Qué se prueba aquí (con arte de mentiras):** el pod entero transmite la escena con sus cinco capas (fondo, imagen, video, avatar y página)
  y la música sin silencios; el desfase se puede medir con la marca del show; `escenas ir` cambia la escena y se ve en el stream; si el
  servidor del show muere el pod cae (código 1); si falta o cambió un archivo del arte no sale al aire y dice cuál (código 2); y el avatar
  canta una canción de mentira servida desde la carpeta de canciones montada aparte (mezcla sin silencios, SHA-256 válido), mientras que
  una mezcla alterada en el disco no suena porque su SHA ya no es el del plan.
  Corre en `pruebas/test_pod_escenas_e2e.py` y, con la imagen construida y Docker, en `.github/workflows/pod.yml`.

**Qué se probó con el arte real (issue #30, 2026-12-22, PC del manager, carpetas `/medicion/2026-12-22-reaccion` y `/medicion/2026-12-22-canto30`):**

- **Cambios de escena** con `escenas ir` (el comando espera a que la página confirme): EN VIVO → REACCION **2,283 ms**, EN VIVO → CANTO **2,143 ms** y CANTO → EN VIVO **2,193 ms**. Casi todo ese tiempo es lanzar el comando (`docker compose exec` y arrancar `vtshow`), no el cambio: en una corrida anterior del mismo día, EN VIVO → EN VIVO, que no cambia nada, tardó 2,026 ms contra 2,039–2,092 ms de los cambios reales. No hace falta precarga ni copiar el arte a un volumen por el cambio en sí. La escena de reacción de este personaje se llama «REACCION», sin acento, en su `escenas.yaml` (con acento la página responde 409 `escena_desconocida`).
- **30 min en la escena de video (REACCION):** CPU sostenida **9.27 %** de la máquina (peor ventana de 5 min: 9.3 %; umbral 25 %), fotogramas perdidos **0.002 %** (1 de 49,997), desfase **−20.5 ms**, memoria **estable** (−2.7 MB/h; 1713 → 1713 MB), sin reinicios, perfil 1280×720 · 30.3 fps. El informe sale «no concluyente» solo en lo formal (30 min < 2 h del criterio largo y sin el registro de cocina de la PC), como el propio issue #30 anticipa; las medidas de la escena son las de arriba.
- **30 min en la escena de canto (CANTO), con canciones reales cantando:** informe **NO APROBADO** por una sola medida: la memoria creció **+143.9 MB/h (+7.3 %/h; umbral ≤ 5 %/h)**, 1972 → 2015 MB (máx 2131 MB), y el que crece es **Chromium (+165 MB/h)**. El crecimiento se concentró en la primera mitad (+48.9 %/h) y en la segunda fue −8.1 %/h, patrón de caché/calentamiento más que de fuga franca, pero con el umbral actual no aprueba. Todo lo demás en verde: CPU sostenida 16.74 %, fotogramas perdidos 0.002 %, desfase −25 ms, sin reinicios. El manager decidió no aceptar el riesgo: el arreglo (distinguir calentamiento de fuga y corregir) vive en el **issue #183**, no en el #30.
- **Re-medición de CANTO tras el arreglo (issue #183, 2026-12-23, PC del manager, carpeta `/medicion/2026-12-23-canto30-183`):** la causa era que la página guardaba todas las mezclas ya cantadas (~69 MB por canción de 3 min); el PR #185 la deja solo con la que suena y la que sigue. Con el pod desplegado en el `main` que lo trae (`20d667c`), 30 min en CANTO con 7 canciones reales cantando una tras otra (sesión de prueba autorizada por el manager): la memoria quedó **estable: +5.5 MB/h (+0.44 %/h; umbral ≤ 5 %/h)**, 1261 → 1263 MB (máx 1392 MB), y **Chromium −37 MB/h** (1468 → 1448 MB), justo el proceso que crecía (esa cifra suma la memoria residente de cada proceso y repite lo que comparten; por eso pasa del total del contenedor). Por mitades: +11.8 %/h en la primera (calentamiento) y **−22.6 %/h** en la segunda; tramos de 15 min: 1218 y 1275 MB. Todo lo demás en verde: CPU sostenida 7.22 %, fotogramas perdidos 0.002 % (1 de 50,144), desfase −21.8 ms, sin reinicios, THP de FFmpeg 0 → 0 MB. El veredicto global del informe sale «no concluyente» solo por las condiciones formales de una prueba de 30 min (duración < 2 h del hito y sin el registro `pod anfitrion` de la PC), igual que el informe de REACCION del #30; la medida que el #183 pedía, `memoria_estable ≤ 5 %/h`, **aprueba**.

**Qué NO se ha probado (todo esto es de la PC del manager, con el arte de verdad):** una medición larga (≥ 2 h) de las escenas pesadas — las del #30 fueron de 30 min por escena —; que todos los medios del arte real se reproduzcan sin error (`pod medir` no lo comprueba); y la letra del karaoke con la tipografía de verdad del personaje (`fuente_letra` de `escenario.yaml`, #29: el mecanismo
está probado en Chromium con una fuente generada por la prueba; las capturas de las mediciones del #30 quedan en sus carpetas, pendientes del juicio del manager). Tampoco está nada que mande órdenes al show
desde fuera: las canciones ya entran al pod por su carpeta, pero quien las manda a cantar es el Conductor (ver la sección siguiente).

## Salida a Twitch y YouTube (issues #96 y #100)

Por defecto el pod solo transmite al MediaMTX local. Con `VTSHOW_POD_TWITCH=1` la salida va a Twitch,
pero **FFmpeg nunca ve la clave de transmisión**: transmite a un relé local del propio pod
(`vtshow.pod.twitch`, la pieza `rele-twitch` del supervisor, antes de FFmpeg) y el relé hace el resto.

```text
VTSHOW_POD_TWITCH=1
VTSHOW_POD_TWITCH_DESTINO=rtmps://live.twitch.tv:443/app        (sin la clave)
VTSHOW_POD_TWITCH_CLAVE_ARCHIVO=/run/secrets/clave_twitch       (solo la ruta: el secreto montado)
VTSHOW_POD_TWITCH_PERSONAJE=<slug>                              (vacío: el del Conductor)
VTSHOW_POD_TWITCH_RELE_PUERTO=1936
VTSHOW_POD_TWITCH_TOKEN_ARCHIVO=/run/secrets/token_conductor    (vacío: el del Conductor)
VTSHOW_API_URL=http://<nucleo-en-la-red-privada>:<puerto>
```

- **El marcador.** FFmpeg transmite a `rtmp://127.0.0.1:<puerto>/app/PON-AQUI-LA-CLAVE`. El relé
  reescribe el flujo **a nivel de mensaje RTMP**: parsea los chunks, reensambla cada mensaje y en
  los comandos AMF que traen el playpath (`releaseStream`, `FCPublish` y `publish`) sustituye el
  marcador por la clave recalculando el largo de la cadena AMF y el del mensaje (sustituir bytes
  crudos, como hacía la primera versión, corrompía el mensaje y dejaba el marcador en los otros
  dos comandos: lo cazó la review del PR #103, con ffmpeg real). Si un comando con playpath llega
  sin el marcador, el aviso sale en ese momento, no al cerrar la conexión. En el sentido contrario
  (Twitch→FFmpeg) sustituye clave→marcador en **todas** las apariciones, para que ni un error de
  Twitch deje la clave en `ffmpeg.log`. La clave se lee **una sola vez**, de su archivo, al
  arrancar el relé: no va en argumentos (`ps`), ni en el entorno, ni en registros ni errores.
- **El socket no hereda timeout — y no tiene ninguno.** Conectar tiene su timeout (15 s), pero la
  sesión ya abierta queda con los sockets **bloqueantes** y keepalive TCP: la espera de la
  retención (0,5 s) se hace con `select`, nunca con el timeout del socket, así que una congestión
  del lado de Twitch (un envío que tarda segundos) no tumba la transmisión. Cada cierre de
  conexión registra su motivo.
- **La autorización manda.** El relé pregunta a la API del Núcleo
  (`GET /v1/personajes/<slug>/autonomia`, con el token de su archivo) si hay una autorización de
  autonomía vigente **para ese personaje** — la que escriben `autorizar_autonomia` /
  `revocar_autonomia`. La ruta exige el alcance de solo lectura **`autonomia`**: lo trae el token
  del Conductor (en los tokens creados tras el PR #103; uno anterior hay que reponerlo) o un token
  del cliente `pod` (`vtshow token nuevo --cliente pod --personaje <slug>`), que no puede hacer
  nada más — en particular, el pod no puede autorizarse a sí mismo. Sin autorización el relé ni
  arranca; durante la transmisión un hilo vigilante la vuelve a preguntar cada 30 s y, si se
  revoca o vence, corta las conexiones y registra el motivo. Una consulta que falla una vez no
  corta nada — hacen falta 3 fallos seguidos —, pero una negativa confirmada (`vigente: false`
  bien contestado) sí corta en esa misma revisión. Y si el manager cortó el turno, la respuesta
  trae además `cortada: true` (la suspensión del turno del PR #112): también es confirmada y
  corta en esa revisión, aunque otra autorización cubriera el instante.
- **Arranque limpio.** Puerto local ocupado, puerto del destino fuera de 1–65535 o clave ilegible son
  un «no arrancó» del pod (código 2), nunca un traceback. Y el «listo» del relé lo dice el propio
  hijo (su línea «escuchando» en `rele-twitch.log`), no una sonda al puerto: si otro proceso lo
  tiene tomado, la sonda conectaría con ese otro y diría «listo» mientras el relé muere.

La prueba real contra Twitch no va aquí: va en el ensayo (#50) y el primer stream (#52).

### El espejo a YouTube (issue #100)

Con `VTSHOW_POD_YOUTUBE=1` (y la salida a Twitch encendida), el mismo stream sale también por
YouTube, de **una sola codificación**: FFmpeg transmite al **repartidor** local
(`vtshow.pod.reparto`, la pieza `repartidor` del supervisor) y este copia cada mensaje RTMP a los
dos relés — el de Twitch y el de YouTube (`vtshow.pod.youtube`, la pieza `rele-youtube`), que es la
misma pieza del #96 con su propia clave y su propio destino.

```text
VTSHOW_POD_YOUTUBE=1
VTSHOW_POD_YOUTUBE_DESTINO=rtmps://a.rtmps.youtube.com:443/live2   (sin la clave)
VTSHOW_POD_YOUTUBE_CLAVE_ARCHIVO=/run/secrets/clave_youtube        (solo la ruta: el secreto montado)
VTSHOW_POD_YOUTUBE_PERSONAJE=<slug>                                (vacío: el de Twitch)
VTSHOW_POD_YOUTUBE_RELE_PUERTO=1937
VTSHOW_POD_REPARTO_PUERTO=1938
```

- **El destino se valida contra el ingest oficial**: solo `rtmps://` a `a.rtmps.youtube.com` o
  `b.rtmps.youtube.com`; otro host hace que el pod no arranque, con el «no arrancó» de siempre.
- **La misma autorización**: el relé de YouTube pregunta por la misma autorización de autonomía y
  con el mismo token (el alcance nuevo `pod_alarmas` de ese token es solo para sus alarmas: un
  token `pod`/`conductor` creado antes de este cambio hay que reponerlo para que lo traiga). Sin
  autorización no sale ninguno de los dos; al revocarse se cortan los dos.
- **Si YouTube se cae, Twitch sigue.** El repartidor descarta los mensajes del espejo y reconecta
  con espera creciente; al volver, YouTube recibe el preámbulo de la sesión y sigue con el vivo
  (el siguiente fotograma clave llega en ≤2 s). La caída levanta la alarma **`salida_youtube`** en
  el Núcleo (`POST …/pod/alarmas`, clave `pod-salida_youtube`) y la vuelta la resuelve sola. Si el
  que se cae es Twitch (el principal), el repartidor cierra la conexión de FFmpeg y el pod actúa
  como cuando el relé de Twitch rechazaba la conexión.
- **La clave de YouTube, como la de Twitch**: se lee una sola vez de su secreto montado y nunca
  aparece en argumentos, entorno, registros ni errores; el repartidor ni la conoce (reparte el
  marcador).

La prueba real contra YouTube va con la de Twitch: el ensayo (#50) y el primer stream (#52).

## El Conductor dentro del pod (issue 26)

El pod transmite el show, pero quien lo **conduce** — toma la fila, dice las líneas, cambia de escena y canta —
es el Conductor. Con `VTSHOW_POD_CONDUCTOR=1` el supervisor lo suma como una pieza más, la última en arrancar
(el show ya tiene que estar sirviendo: escenas en `127.0.0.1:8773` y avatar en `127.0.0.1:8772`, sin publicar
ningún puerto):

```text
vtshow conductor --api <URL del Núcleo> --personaje <slug> --token-archivo /run/secrets/token_conductor
```

- **Qué arma:** `ClienteHttp` contra la API del Núcleo (la fila) + `VozReal` con `ClienteVoz` (el audio se pide
  al Núcleo, `voz/audio`) y un `ReproductorPod`: deja el WAV de cada línea en `<personaje>/voz/` — la carpeta
  que la página del avatar sirve en `/audio/<ref>` — y le manda `hablar` con la `ref` y el SHA-256 de lo
  escrito; que la línea terminó se lee del estado de la página, no de un reloj. Las escenas y el avatar se
  manejan con `EscenaWeb`/`AvatarWeb` contra los servidores del propio pod.
- **El token `conductor`** (alcances `fila`, `voz` y `autonomia` — este último de solo lectura, para
  la consulta del relé de Twitch) se crea en el NAS con
  `vtshow token nuevo --cliente conductor --personaje <slug>` y entra al pod **como secreto montado (un
  archivo)**: nunca en la imagen, en una variable con el token mismo, en `ps` (el comando solo lleva la ruta)
  ni en los registros (el servicio tapa el token si algo lo trae en un mensaje). El compose de las escenas ya
  deja la ruta puesta (`/run/secrets/token_conductor`); el montaje se hace con un compose propio del despliegue,
  para que el archivo del token ni su ruta de la máquina vivan en este repo:

  ```yaml
  # despliegue/pod/compose.token.yaml (no se commitea con la ruta real rellena: se deja en la máquina)
  services:
    pod:
      volumes:
        - type: bind
          source: ${VTSHOW_CONDUCTOR_TOKEN_HOST:?define la ruta del archivo del token del Conductor}
          target: /run/secrets/token_conductor
          read_only: true
          bind:
            create_host_path: false
  ```

  y se suma a los demás: `docker compose -f despliegue/pod/compose.yaml -f despliegue/pod/compose.escenas.yaml -f despliegue/pod/compose.token.yaml up -d`.
- **La API se alcanza por la red privada** (`VTSHOW_API_URL`): el túnel de Cloudflare solo publica el MCP.
  El pod se niega a arrancar con el Conductor encendido si la URL no es privada o trae credenciales.
- **La página de escenas se vigila mientras se transmite (#125):** el supervisor lee su `/v1/salud` cada
  pocos segundos y anota `pagina_viva`, `pagina_edad_ms` y `pagina_muerta_s` en el estado. Si la página lleva
  más de 30 s sin reportar fresca, levanta la alarma `pagina_sin_reportar` en el Núcleo (alcance
  `pod_alarmas`) y `vtshow pod salud` reporta no sano — sin reiniciar FFmpeg ni la pestaña, porque el cuadro
  congelado es justo lo que se avisa. Si la página vuelve, la alarma se resuelve con la misma clave. La misma
  señal es condición del veredicto de la medición (ver `docs/decisiones.md`). La vigilancia corre en su propio hilo (leer la
  página o avisar al Núcleo no retrasa el corte directo) y solo existe donde la página reporta su salud: con la página
  mínima (`python -m http.server`, sin `/v1/salud`) el supervisor lo nota con el primer 404 y no la vigila.
- **Si el Conductor cae, el supervisor lo repone** (hasta `VTSHOW_POD_CONDUCTOR_MAX_REINICIOS`, 3 por defecto):
  es la única pieza que se reinicia, porque su estado vive en la fila del Núcleo y un Conductor nuevo retoma
  la tarea donde quedó. Cada reinicio se registra y se cuenta en el estado (`/run/vtshow/pod.json`). Si no se
  puede reponer, el pod cae como con cualquier pieza y `vtshow pod salud` lo reporta (nada de «healthy» sin
  Conductor). Su registro va en `/run/vtshow/logs/conductor.log`.
- **Al cantar, primero precarga:** el Conductor manda `precargar` al tomar la tarea, por cada paso
  `cantar` (la página baja la mezcla y verifica su SHA-256 mientras suena la presentación) y espera el
  arranque de la canción hasta 3 s (`--espera-canto-ms`). Medido con la red real (#133, 22 dic, pod en la PC y Núcleo en
  el NAS): 14 arranques, mediana 512 ms y máximo 763 ms. Para volver a medirlo ver «Medir cuánto tarda en arrancar cada canción».
- **Variables:** `VTSHOW_POD_CONDUCTOR` (0 por defecto: un pod de medición sin NAS no lo puede alimentar),
  `VTSHOW_API_URL`, `VTSHOW_VOZ_HOST` (la carpeta de los WAV de voz; por defecto `./voz-del-pod` junto al
  compose) y `VTSHOW_POD_CONDUCTOR_MAX_REINICIOS`.

**Medir cuánto tarda en arrancar cada canción** (#133, `espera_canto_ms`). Con el pod de la PC y el Núcleo del NAS:

1. En `despliegue/pod/.env` agrega `VTSHOW_POD_CONDUCTOR_ESPERAS=/medicion/esperas-canto.jsonl` y recrea el pod (la carpeta `/medicion`
   es el volumen de las mediciones: el archivo queda en `VTSHOW_MEDICION_HOST` del host, no se pierde si el contenedor cae).
2. Haz cantar **10 canciones** de ejemplo por la fila (con la API del Núcleo; una por una, como en un show). El Conductor agrega una línea
   por canción: `arranque_ms` (de mandar `cantar` a que la página dice «reproduciendo»), `desde_precarga_ms` (desde que se mandó
   precargar, al tomar la tarea), `espera_ms` (el tope que tenía), `resultado` (`arranco` o `agotada`) y la hora.
3. Resume: `docker compose exec <servicio del pod> vtshow conductor-esperas /medicion/esperas-canto.jsonl` (o, en el host,
   `vtshow conductor-esperas <VTSHOW_MEDICION_HOST>/esperas-canto.jsonl`). Da mínimo, mediana, p95 y máximo, y compara el p95 con la
   espera: **más del 60 %** o alguna `agotada` = corta (subir `--espera-canto-ms` o mandar `precargar` antes); **menos del 20 %** = holgada (se puede bajar).
4. Pega las cifras y la hora de cada corrida en #133 y deja el valor justificado en `docs/decisiones.md`. Con menos de 10 canciones el
   resumen avisa que todavía no alcanza. La resolución es la del sondeo del Conductor (250 ms): la página no avisa «ya bajé la mezcla».

**Poner en marcha el show completo** (en `despliegue/pod/.env`, además de las del hito 3):

```text
VTSHOW_POD_CONDUCTOR=1
VTSHOW_API_URL=http://<el NAS en la red privada>:8770
VTSHOW_CONDUCTOR_TOKEN_HOST=<ruta del archivo con el token «conductor» de este personaje>
```

**Qué se prueba aquí:** la prueba de punta a punta con un Núcleo de mentira (`pruebas/test_pod_conductor.py`):
una receta con voz y una canción completa por HTTP — la línea se pide al Núcleo, su WAV queda en la carpeta
de la voz con el SHA-256 que se mandó, la escena cambia a CANTO, la canción se precarga antes de cantar, la
letra pasa, la boca es la de la página, el canto cierra limpio con su expresión final y la escena regresa a
EN VIVO —; que el supervisor repone al Conductor si cae y que, agotados los reinicios, el pod cae y la salud
lo dice (`pruebas/test_pod_arranque.py`); y que el token no va en el comando ni en el entorno de la pieza.
La prueba real en la PC y el NAS es la de #31.

## Contrato con la página de escena (para el avatar web)

El pod no sabe de personajes: muestra una URL. La página de prueba (`vtshow/pod/escena/`) es mínima (fondo, una
figura que respira, un audio en bucle) y las escenas web ([`escenas.md`](escenas.md)) la reemplazan sin tocar el pod:

| Qué | Cómo |
|---|---|
| Qué página | `VTSHOW_POD_ESCENA_URL` (por defecto la de prueba, servida en el puerto 8780 del propio contenedor) |
| Quién la sirve | Si la página la sirve otro programa (p. ej. `vtshow avatar --personaje <slug> --puerto 8772`, con `VTSHOW_POD_ESCENA_URL=http://127.0.0.1:8772/`), `VTSHOW_POD_ESCENA_CMD="vtshow avatar …"` lo lanza dentro del pod y lo vigila; si muere, el pod cae. La imagen no trae `personajes/` ni el arte: se montan aparte con `compose.escenas.yaml` (ver «Las escenas y el avatar de un personaje dentro del pod») |
| Que suene sola | El pod lanza Chromium con `--autoplay-policy=no-user-gesture-required`. La página igual debe intentar reanudar su `AudioContext` |
| Sin avisos del navegador | Lo apaga el pod: antes de abrir Chromium escribe su perfil con la traducción desactivada. Las banderas solas no bastaban: con la página del avatar web (español, sin `notranslate`) salió «Spanish \| English · Choose Language to Translate to» sobre el stream. `<html lang="es">` y `<meta name="google" content="notranslate">` en la página siguen siendo buena práctica |
| Sin internet | La escena no puede pedir nada de fuera (fuentes, scripts): el pod no depende de la red |
| Tamaño | Llenar 1280×720 sin barras ni cursor. El avatar web solo (que no tiene fondo) se ve como un rectángulo de color sobre blanco: el fondo lo ponen las escenas web |
| Opcional: medir el desfase | Un destello blanco de 64×64 en la esquina superior izquierda y un pitido de 1 kHz de 60 ms **a la vez** cada 2 s (ver `escena.js`). Sin esto `vtshow pod medir` no puede medir el desfase y el veredicto queda no concluyente; una escena real puede activarlo con un parámetro de la URL durante la medición |

## Ajustes (variables de entorno del contenedor)

| Variable | Por defecto | Para qué |
|---|---|---|
| `VTSHOW_POD_DESTINO` | `rtmp://mediamtx:1935/escena` | Solo destinos locales (esquema `rtmp://`, red privada o un nombre de servicio). Cualquier otro: el pod no arranca (código 3) y el error no escribe la clave |
| `VTSHOW_POD_ANCHO`, `_ALTO`, `_FPS`, `_KBPS`, `_PRESET` | 1280, 720, 30, 3000, `veryfast` | El perfil de codificación (bitrate **fijo**, fotograma clave cada 2 s) |
| `VTSHOW_POD_REPOSO_S` | 8 | Espera entre «Chromium ya pinta» y arrancar FFmpeg (ver «El reposo» en `docs/decisiones.md`) |
| `VTSHOW_POD_AUDIO_RETARDO_MS` | 0 | Corrige un desfase **constante** medido (+ atrasa el audio, − lo adelanta). Solo con el informe en la mano (ver «Calibrar») |
| `VTSHOW_POD_HILOS_MAQUINA` | 16 | Para el porcentaje del informe |
| `VTSHOW_POD_ESCENA_URL`, `_ESCENA_CMD`, `_ESCENA_DIR`, `_ESCENA_PUERTO` | página de prueba | La escena (arriba) |
| `VTSHOW_POD_SILENCIO_FFMPEG_S` | 30 | Si FFmpeg no avanza en tanto tiempo, el pod se declara caído y Docker lo reinicia |
| `VTSHOW_POD_CORTE_DIR` | la carpeta de ejecución | Dónde vive el archivo `corte` del corte directo. En el compose es `/corte`, un volumen: sobrevive al contenedor y `reanudar` se puede correr con el pod detenido (`docker compose run`) |
| `VTSHOW_POD_CONDUCTOR` | 0 | `1` = el pod también corre al Conductor contra el Núcleo (ver «El Conductor dentro del pod») |
| `VTSHOW_API_URL` | — | La API del Núcleo por la red privada; obligatoria y privada si el Conductor está encendido |
| `VTSHOW_POD_CONDUCTOR_TOKEN_ARCHIVO` | — | La ruta del secreto montado con el token `conductor` (solo la ruta: el token nunca es una variable) |
| `VTSHOW_POD_CONDUCTOR_MAX_REINICIOS` | 3 | Caídas del Conductor que el supervisor repone antes de declarar el pod caído |
| `VTSHOW_POD_CONDUCTOR_ESPERAS` | — | Archivo donde el Conductor anota cuánto tarda en arrancar cada canción (#133); en el pod, `/medicion/esperas-canto.jsonl`. Vacío: no anota |

## Cómo se comporta

- Arranca en orden y espera a que cada pieza esté **lista** (no solo viva): Xvfb mide lo pedido → PulseAudio con su
  sumidero «escena» → servidor de la escena → Chromium pintando → el destino RTMP aceptando → FFmpeg entregando fotogramas.
- Si **cualquier** pieza muere, o FFmpeg deja de avanzar, el pod entero se detiene con código 1 y Docker lo
  reinicia (`restart: unless-stopped` en el servicio del pod: tras reiniciar la PC o Docker, el pod vuelve
  solo). Un corte no revive transmitiendo: el archivo `corte` vive en un volumen y al
  arrancar el pod lo ve y se queda esperando sin transmitir (no sale con 0: con `unless-stopped`
  salir era un ciclo de arrancar-y-salir), hasta que el manager lo quite; al quitarlo, arranca la
  salida en el mismo proceso. Códigos: 0 apagado pedido, 1 una pieza murió, 2 no arrancó, 3 configuración inválida.
  La excepción es el Conductor (si está encendido): el supervisor lo repone hasta su tope de reinicios, porque
  su estado vive en la fila del Núcleo; agotado el tope, el pod cae igual y la salud lo reporta.
- Al apagar, FFmpeg recibe SIGINT primero (cierra el stream limpio), luego el resto en orden inverso.
- **Corte directo (`vtshow pod cortar`):** deja el archivo `corte` en la carpeta del corte y el supervisor
  detiene el pod en su siguiente vuelta (1 s) —deteniendo FFmpeg primero—, con código 0 y fase «cortado»
  en `pod.json`, sin hablar con el Núcleo ni con el Conductor: es el corte que queda cuando ellos no
  responden. El estado anota `corte_ms`, cuánto tardó FFmpeg en detenerse desde que se pidió. El corte
  **sobrevive a los reinicios**: si el archivo está al arrancar, el pod no transmite — se queda
  esperando sin salir (salir con 0 y `unless-stopped` era un ciclo de reinicio, y cada arranque
  reescribía `pod.json` con `corte_ms` en None: la medición se perdía; ahora el arranque relee el
  estado previo y la conserva) hasta que el manager lo quite con `vtshow pod reanudar`, y entonces
  arranca la salida sin reiniciar. La carpeta del corte es el **volumen `corte`** de
  Docker (`VTSHOW_POD_CORTE_DIR=/corte`), no `/run/vtshow` (que vive dentro del contenedor y muere con
  él): el archivo sobrevive al contenedor detenido y se puede dejar o quitar desde el host con un
  contenedor de un solo uso que comparte el volumen, sin `docker exec` (que no corre en un contenedor
  detenido):
  - Cortar desde el host: `docker compose -f despliegue/pod/compose.yaml run --rm --no-deps pod vtshow pod cortar` (el supervisor en marcha lo ve en 1 s).
  - **Reanudar con el pod detenido:** `docker compose -f despliegue/pod/compose.yaml run --rm --no-deps pod vtshow pod reanudar` y después `docker compose -f despliegue/pod/compose.yaml up -d` para levantarlo ya sin corte.
- `vtshow pod salud` (el HEALTHCHECK, cada 60 s) dice «sano» solo si el pod transmite y FFmpeg avanzó hace menos de
  20 s. Cada llamada gasta ~0.5 s de CPU: entra en la medición, y es una fracción de milésima de la máquina.
- El estado vive en `/run/vtshow/pod.json` y los registros de cada pieza en `/run/vtshow/logs/`
  (`docker compose … exec pod tail -n 50 /run/vtshow/logs/ffmpeg.log`).

## Qué se probó y qué no

Se corrió también el pod entero con la **página real del avatar web** (`vtshow avatar`, modelo sintético de 40 estados) como escena: arranca, transmite 1280×720 y la burbuja de traducir ya no sale (era un fallo real, ahora con prueba). No se midió CPU con esa página.

Probado (CI en `.github/workflows/pod.yml` y pruebas en `pruebas/test_pod_*.py`): la regla de destino local (con la
clave de Twitch que no se filtra), la línea exacta de cada programa, el supervisor con programas de mentira (orden,
caídas, FFmpeg congelado, cierre, grupos de procesos), cada lectura del medidor (cgroup v1/v2, `/proc`, MediaMTX,
ffprobe), el desfase contra medios con retardo conocido, el veredicto al filo de cada umbral y 2 horas simuladas de
un pod sano, con fuga de memoria, picos de CPU, reinicios, etc.; el pod entero con Xvfb, PulseAudio, Chromium y
FFmpeg contra MediaMTX, y la imagen construida en el CI. Cada regla se rompe a propósito (`pytest -m mutacion`).

**No probado: la medición de 2 horas en la PC del manager con la cocina trabajando.** En el sandbox de desarrollo
(4 hilos, sin GPU) con la escena de prueba el pod gastó ~1.2 hilos y ~1 GB, sin fotogramas perdidos en régimen, pero
eso **no** vale como resultado del hito: otra CPU, otra carga y otra escena. Tampoco se probó con la página real del avatar
ni con el modelo real (130 MB), que no está en el repo.
