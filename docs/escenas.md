# Las escenas web

Las escenas que antes eran de OBS, como páginas: la copia de la colección de escenas de «el canal» (2026-12-16) para el
navegador del stream. El motor (`vtshow/escenas/`) no sabe de personajes; lo de Pixela está en
`personajes/pixela/escenas/`.

```text
personajes/<slug>/escenas/escenario.yaml    escenas, capas (de abajo hacia arriba), música y transición
personajes/<slug>/escenas/manifiesto.yaml   cada archivo binario con su SHA-256
personajes/<slug>/escenas/paginas/          las páginas que van encima (marcos, cuentas, chat, luces)
datos/arte/<slug>/escenas/                  los binarios (fuera del repo)
```

## Usarlas

```bash
vtshow escenas traer --personaje pixela --desde <carpeta de los archivos de OBS>   # copia a datos/ (solo lee el origen)
vtshow escenas verificar --personaje pixela                                        # datos/ coincide con el manifiesto
vtshow escenas servir --personaje pixela                                           # escenas en :8773 y avatar en :8772
```

`servir` necesita también el arte del avatar (`vtshow arte extraer …`); sin él, `--sin-avatar`.

- `http://127.0.0.1:8773/` es el show: una sola página que cambia de escena cuando se lo piden.
- `http://127.0.0.1:8773/escena/<id>` muestra una escena quieta y en silencio, para revisarla (`en-vivo`, `canto`, `brb`…).

Si un archivo cambia a propósito en el origen: `vtshow escenas traer … --registrar` vuelve a calcular el manifiesto.

## Las escenas

Las coordenadas son las de OBS (lienzo de 1920×1080); la página las escala a 1280×720.

| Escena | Nombre lógico | Avatar | Música |
|---|---|---|---|
| YA COMENZAMOS | `ESPERA` | | fondo |
| EN VIVO | `EN_VIVO` | sí | fondo |
| CANTO | `CANTO` | sí, con letra | la canción |
| SONIDERA | `SONIDERA` | sí | la cama que pide la receta |
| REACCION | `REACCION` | sí | el video |
| MODO GAMER | `GAMER` | sí | |
| BRB | `BRB` | | chill |
| DIFICULTADES TECNICAS | `DIFICULTADES` | | técnica |
| GRACIAS | `DESPEDIDA` | | chill |
| FUNDADORES, MODERADORES | igual | | |
| PRESENTACION-1 a 5 | `PRESENTACION_1` a `_5` | | presentación |

`escenas.yaml` usa ya los nombres reales; `vtshow validar` falla si uno apunta a una escena que no existe.

## Cómo se habla con ellas

`EscenaWeb` (`vtshow/escenas/cliente.py`) es el adaptador real del puerto `Escena`: manda órdenes a
`/v1/ordenes` y solo da por cierto lo que la página reporta en `/v1/estado` (cada ~250 ms; un reporte de más
de 3 s no cuenta). El canto se lo pasa al avatar.

- Órdenes: `escena`, `medio`, `detener_medio`, `efecto`, `musica`, `volumen`, `detener_musica`, `chat`, `evento`.
  Una escena o un sonido que no existen se rechazan (409).
- El avatar va incrustado en la misma página: cada escena le dice dónde ponerse y ella pinta la letra del karaoke.
- La línea que se canta sale entera y de un solo color, y cambia cuando toca la siguiente: **no** se va rellenando
  con el tiempo (decisión del manager, 2026-12-22). Si no cabe en su caja se encoge (hasta el 40 % de `tam`); la
  que sigue ocupa un solo renglón y, si es larga, se corta con «…».
- El chat y las páginas `persistente: true` siguen vivas entre escenas (como una fuente de OBS que no se apaga).
- Igual que el avatar: van en 127.0.0.1, sin tokens; no se exponen fuera de la máquina.

## La tipografía de la letra del karaoke

En OBS la letra salía con una tipografía del personaje; en Linux esa fuente no existe y la página no pide
nada de fuera, así que sin declarar nada la letra sale con la del sistema. Para que salga con la suya:

```yaml
# escenario.yaml
fuente_letra: fuentes/<la-del-personaje>.woff2
```

- El archivo es un binario más del arte: se registra en `manifiesto.yaml` con su SHA-256 (como las
  imágenes), vive en `datos/arte/…` y entra con `vtshow escenas traer`, igual que el resto. Ningún binario
  de fuente va en el repo.
- `vtshow escenas servir` verifica el arte antes de levantar: si la fuente declarada no está en el
  manifiesto, o falta en `datos/` o no es la registrada, no se levanta y dice qué archivo es.
- La página la carga desde `/arte/…` y la registra con el nombre `vtshow-letra`; el estado que reporta
  (`pagina.fuente_letra`) dice el archivo y si quedó `lista`. Si la carga falla en el navegador, el error
  sale en `pagina.errores` con el nombre del archivo y el show sigue con la fuente del sistema.

## En el pod

```text
VTSHOW_POD_ESCENA_CMD="vtshow escenas servir --personaje pixela"
VTSHOW_POD_ESCENA_URL="http://127.0.0.1:8773/"          # con ?medir=1 marca destello y pitido para medir el desfase
```

Dentro del pod, `personajes/` y `datos/arte` entran montados en solo lectura con `despliegue/pod/compose.escenas.yaml`,
que ya trae esas dos líneas (y no monta nada más de `datos/`): pasos y lo que falta probar con el arte de verdad en
[`pod-pc.md`](pod-pc.md#las-escenas-y-el-avatar-de-un-personaje-dentro-del-pod-hito-3). Para cambiar de escena en un show que ya está sirviendo
(y confirmar que la página la muestra):

```bash
vtshow escenas ir "EN VIVO" [--url http://127.0.0.1:8773]
```

Todavía no hay un proceso del Conductor que use `EscenaWeb` en vivo dentro del pod.

## Lo que no es igual que en OBS

| En OBS | Aquí |
|---|---|
| MODO GAMER captura el juego y la pantalla | No hay juego dentro de un contenedor: quedan el fondo, el marco, las barras y el avatar |
| Alertas de StreamElements | No están (piden internet). Las ventanas de eventos muestran subs, raids, bits y follows cuando la ingesta (hito 5) los mande |
| Chat unido | La misma ventana; los mensajes llegan con la ingesta (hito 5). Los emotes salen con su nombre |
| Encuesta propia, piñata, dueto con Nube | No se hicieron: cancelada, de única vez y fuera de estos hitos |
| Letra del karaoke en Segoe UI | En Linux no existe: con `fuente_letra` declarada en `escenario.yaml` sale con la tipografía del personaje (ver «La tipografía de la letra del karaoke»); sin declarar, con la del sistema |
| La cama sonidera baja sola cuando se habla (compresor) | La receta sube y baja el volumen |
| Micrófono y audio de escritorio | No son de una escena: la voz sale por el avatar |

La posición del avatar se midió contra capturas de OBS (diferencia de tamaño ≤ 4 %). La cuenta de YA
COMENZAMOS apunta a las 19:05 de la zona del personaje (`paginas/config-geek.js`, `horaInicio`).

## Pruebas

`node --test pruebas/escenas/*.test.mjs` (las cuentas), `pytest pruebas/test_escenas*.py` (configuración,
servidor y adaptador, y Chromium, incluidas las 16 escenas de Pixela con arte de mentiras) y
`pytest -m mutacion` (cada regla rota a propósito).
