# El pod de stream en la PC (hito 2)

Un contenedor que dibuja una página web, la captura y la manda como video + audio a un servidor RTMP **local**
(MediaMTX). Por defecto **no transmite a Twitch**: si el destino no es local el pod se niega a arrancar. La
salida a Twitch existe desde el hito 7, pero solo con la clave en su archivo de secretos y la autorización
del manager (ver «Salida a Twitch», abajo). Sirve para una sola
cosa: medir en la PC del manager si el video puede vivir en Docker (criterio del hito 2). **La medición de 3 h del
2026-12-17, en la PC y con la cocina trabajando, aprobó el criterio con la página de prueba** (CPU 12.4 % de la máquina
en la peor ventana de 5 min, 0.007 % de fotogramas perdidos, desfase final −48 ms, memoria estable, cocina activa en el
100 % de las ventanas de 10 min). Esa página es mínima. **Con la página real del avatar (17 dic, 3 h) también aprobó el criterio, con una salvedad**: la
página dejó de reportar su estado hacia los 57 min y la corrida no lo vigila (CPU 17.5 %, desfase final −25 ms, memoria +10 MB/h; ver `docs/decisiones.md`
y el issue #65). Falta repetirla con la página corregida. Lo demás que aquí se probó fue en un sandbox de 4 hilos (ver «Qué se probó y qué no»).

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

**Qué NO se ha probado (todo esto es de la PC del manager, con el arte de verdad):** la CPU, la memoria y los fotogramas con la
página real (la medición de 2 h fue con la página de prueba; esta lleva video, avatar y música y no se sabe cuánto más cuesta: hay que repetirla con esta); leer el arte desde una
carpeta de Windows montada en Docker Desktop (el show manda `Cache-Control: no-store`, así que Chromium vuelve a pedir cada imagen y cada
música al cambiar de escena); que el Chromium de la imagen reproduzca los medios del arte real (el CI comprueba webm, mp3 y mp4 con H.264 y
AAC); y la letra del karaoke con la tipografía de verdad del personaje (`fuente_letra` de `escenario.yaml`, #29: el mecanismo
está probado en Chromium con una fuente generada por la prueba; falta verla dentro del pod con el arte real). Tampoco está nada que mande órdenes al show
desde fuera: las canciones ya entran al pod por su carpeta, pero quien las manda a cantar es el Conductor, y todavía no corre dentro del pod.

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
| `VTSHOW_POD_DESTINO` | `rtmp://mediamtx:1935/escena` | Solo destinos locales (esquema `rtmp://`, red privada o un nombre de servicio). Cualquier otro: el pod no arranca (código 3) y el error no escribe la clave. Saliendo a Twitch: un servidor de ingesta de la lista oficial, por `rtmps` y **sin la clave** (`rtmps://live.twitch.tv/app`) |
| `VTSHOW_POD_PERMITIR_REMOTO` | — | `1` = pido salir a un destino remoto a propósito. Sin esto, un destino no local no arranca nunca |
| `VTSHOW_POD_CLAVE_ARCHIVO` | — | El archivo de secretos con la clave de transmisión de Twitch (una línea). Obligatorio para salir; la clave no va en ninguna variable de entorno ni en el destino |
| `VTSHOW_POD_AUTORIZACION_ARCHIVO` | — | El archivo de secretos con la autorización del manager (`{"personaje": "…", "hasta": <epoch>}`, la de `autorizar_autonomia`). Obligatorio y vigente para salir |
| `VTSHOW_POD_RELE_PUERTO` | 1936 | El puerto local (solo 127.0.0.1) del relevo al que transmite FFmpeg cuando se sale a Twitch |
| `VTSHOW_POD_ANCHO`, `_ALTO`, `_FPS`, `_KBPS`, `_PRESET` | 1280, 720, 30, 3000, `veryfast` | El perfil de codificación (bitrate **fijo**, fotograma clave cada 2 s) |
| `VTSHOW_POD_REPOSO_S` | 8 | Espera entre «Chromium ya pinta» y arrancar FFmpeg (ver «El reposo» en `docs/decisiones.md`) |
| `VTSHOW_POD_AUDIO_RETARDO_MS` | 0 | Corrige un desfase **constante** medido (+ atrasa el audio, − lo adelanta). Solo con el informe en la mano (ver «Calibrar») |
| `VTSHOW_POD_HILOS_MAQUINA` | 16 | Para el porcentaje del informe |
| `VTSHOW_POD_ESCENA_URL`, `_ESCENA_CMD`, `_ESCENA_DIR`, `_ESCENA_PUERTO` | página de prueba | La escena (arriba) |
| `VTSHOW_POD_SILENCIO_FFMPEG_S` | 30 | Si FFmpeg no avanza en tanto tiempo, el pod se declara caído y Docker lo reinicia |

## Cómo se comporta

- Arranca en orden y espera a que cada pieza esté **lista** (no solo viva): Xvfb mide lo pedido → PulseAudio con su
  sumidero «escena» → servidor de la escena → Chromium pintando → el destino RTMP aceptando → FFmpeg entregando fotogramas.
- Si **cualquier** pieza muere, o FFmpeg deja de avanzar, el pod entero se detiene con código 1 y Docker lo
  reinicia (`restart: unless-stopped`). Códigos: 0 apagado pedido, 1 una pieza murió, 2 no arrancó, 3 configuración inválida.
- Al apagar, FFmpeg recibe SIGINT primero (cierra el stream limpio), luego el resto en orden inverso.
- `vtshow pod salud` (el HEALTHCHECK, cada 60 s) dice «sano» solo si el pod transmite y FFmpeg avanzó hace menos de
  20 s. Cada llamada gasta ~0.5 s de CPU: entra en la medición, y es una fracción de milésima de la máquina.
- El estado vive en `/run/vtshow/pod.json` y los registros de cada pieza en `/run/vtshow/logs/`
  (`docker compose … exec pod tail -n 50 /run/vtshow/logs/ffmpeg.log`).

## Salida a Twitch

El pod sale a Twitch solo si se juntan las tres cosas; sin cualquiera, no arranca (código 3):

1. **`VTSHOW_POD_PERMITIR_REMOTO=1`**: alguien lo pide a propósito.
2. **La clave, en su archivo de secretos**: `VTSHOW_POD_DESTINO` lleva el servidor de ingesta de la lista
   oficial de Twitch, por TLS y **sin la clave** (`rtmps://live.twitch.tv/app`), y la clave va en el archivo
   que apunta `VTSHOW_POD_CLAVE_ARCHIVO` (montado de solo lectura, p. ej. desde `datos/secretos/`).
3. **La autorización del manager**: el archivo que apunta `VTSHOW_POD_AUTORIZACION_ARCHIVO`, con el
   `{"personaje": "…", "hasta": <epoch>}` de cuando el manager autorizó con `autorizar_autonomia`, vigente a
   la hora de arrancar.

**La clave no sale en `ps`.** FFmpeg recibe la URL completa como argumento, así que la clave quedaría a la
vista de cualquiera que mire los procesos del contenedor. Por eso FFmpeg no habla con Twitch directamente:
publica a un **relevo local** (`rtmp://127.0.0.1:1936/app/<marcador>`, donde el marcador ocupa el lugar de la
clave y tiene su mismo largo) y el relevo —un hilo del propio supervisor, no un proceso— abre la conexión
TLS con el servidor de ingesta y sustituye el marcador por la clave en los primeros bytes, que es donde va
el `publish` de RTMP. La clave tampoco va en variables de entorno, ni en los registros, ni en `pod.json`
(que guarda el destino sin la ruta). El detalle y la decisión están en `docs/decisiones.md`.

**Cambiar de destino tiene un corte breve.** El destino se decide al arrancar el pod: pasar del MediaMTX
local a Twitch (o al revés) es recrear el contenedor con el nuevo entorno, y el stream se corta lo que tarda
en levantarse. FFmpeg es la única pieza que conoce el destino (las demás ni lo miran), así que una
conmutación sin recrear el pod solo tendría que relanzarlo a él; hoy no existe ese paso.

**La prueba real contra Twitch no se ha hecho**: se hace en el ensayo general (#50) y en el primer stream
(#52), con el manager presente. Esto se probó con un servidor de ingesta de mentira en local (el relevo lleva
la clave, y solo a ese servidor).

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
