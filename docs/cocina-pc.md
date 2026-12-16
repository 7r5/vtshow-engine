# La cocina en la PC

El adaptador (`vtshow cocina servir`) es el lado de la PC de la cocina de canciones. **Envuelve** a
`cocina_completa.py` (no la reemplaza ni la importa): le toma trabajos a la API, la corre una a la vez,
la vigila y, antes de reportar «lista», verifica lo que entregó.

```text
API (NAS)  ──tomar──▶  adaptador  ──▶  cocina_completa.py  (yt-dlp → Demucs → RVC → mezcla → BPM → letra)
   ▲                      │ latidos (mientras la cocina avanza)
   └──── resultado ◀──────┘ solo con la entrega verificada
```

## Qué hace, en orden

1. **Una a la vez, en la PC.** Antes de tomar nada: candado del sistema (en Windows, el mismo mutex del lanzador
   viejo `cocina_job.ps1`, para cuidarse entre sí) y nadie más cocinando (busca `cocina_completa.py`,
   `producir_pc.py`, `producir_cancion.py` vivos). Si no puede verificarlo, no toma nada.
2. **Toma el trabajo** (`POST /v1/cocina/tomar`: trae título, artista y link).
3. **La fuente verificada.** Con link: solo YouTube, un video suelto, que no sea en vivo y que dure entre 45 s y
   12 min; se normaliza a `watch?v=<id>`. Sin link: busca y elige solo una subida claramente oficial (todo el
   título, canal del artista / «- Topic» / VEVO / «oficial», sin cover, karaoke, remix, en vivo…). Si no hay una,
   reporta `no_encontrada` y Pixela le pide el link a esa persona. Si YouTube no responde es una **falla**, no
   «no encontrada».
4. **Cocina** con `cocina_completa.py <n> <link>`, con su salida a un archivo. El número de cocina es
   `base_id + trabajo` (1000+): no pisa las carpetas `cancion-1…99` del sistema anterior. La cocina reutiliza lo
   que ya haya en `trabajo\cancion-<n>\` (audio, pedazos): el adaptador deja ahí una marca con el video y solo lo
   reutiliza si es el mismo (un reintento); si es de otro, aparta la carpeta (`cancion-<n>.apartada-<hora>`) en
   lugar de cocinar el audio de otra canción.
5. **Late solo mientras la cocina avanza** (CPU de todo su árbol, salida nueva o archivos nuevos). Si no avanza
   `sin_progreso_s`, **deja de latir**: el Núcleo la marca «atorada» con alarma crítica y nadie más cocina. No la
   mata ni la reintenta: decide el manager (`destrabar_cocina`). Mientras está atorada pregunta (sin latir) si el
   manager ya decidió: si descartó o regresó el trabajo, detiene la cocina; si la cocina vuelve a avanzar, vuelve
   a latir y sigue.
6. **Entrega verificada** (si algo falla, no hay «lista»):
   - mezcla: `canciones\cancion-<n>-completa.mp3` y `canciones-con-nombre\<n> - <Título> (completa).mp3`, el
     **mismo SHA-256** leído de nuevo del disco (y el de la mezcla original, si existe);
   - voz guía: copiada a `canciones\cancion-<n>-guia.wav`, con su SHA-256 verificado;
   - letra: de **segundos a milisegundos**, ordenada y recortada a la duración de la canción (máx. 400 líneas de
     200 caracteres);
   - BPM (40–250), duración, y género si la cocina lo trae (si no, el género del manager no se pisa).
   Lo que falte se entrega con **avisos** (sin guía, sin BPM, sin letra…) que llegan al manager como alarma.
7. **Si el adaptador se reinicia** con una cocina viva, la retoma (diario + pid y hora de inicio); si ya
   terminó, entrega lo que dejó; si el Núcleo ya no la tiene como suya, la detiene.

## Instalar y probar (la primera vez)

En el NAS: `vtshow token nuevo --cliente cocina --nota "PC de la cocina"` (se muestra una sola vez).

En la PC:

```powershell
git clone https://github.com/7r5/vtshow-v2 ; cd vtshow-v2
pip install -e ".[pc]"
setx VTSHOW_TOKEN_COCINA "vts_…"            # una vez; abre una terminal nueva
copy despliegue\cocina-pc.ejemplo.yaml C:\LunikaTV\vtshow\cocina-pc.yaml     # y ajusta lo que cambie
vtshow cocina revisar --config C:\LunikaTV\vtshow\cocina-pc.yaml --buscar "Amor eterno" --artista "Rocío Dúrcal"
```

`revisar` comprueba rutas y permisos, `yt-dlp` y `ffprobe`, el candado, que no haya cocinas vivas, que la API
reconozca el token con alcance de cocina y, con `--buscar`, qué versión elegiría (la ves tú antes de cocinar).

**Prueba completa sin el NAS** (la primera, y la que sirve para afinar la búsqueda y la guía): cocina UNA canción
de verdad —la cocina real de tu PC, ~15–20 min— con un Núcleo efímero en una carpeta temporal:

```powershell
vtshow cocina probar --config C:\LunikaTV\vtshow\cocina-pc.yaml --titulo "Amor eterno" --artista "Rocío Dúrcal"
# o con un link:  --link https://www.youtube.com/watch?v=…
```

Al final imprime lo que quedó: estado, número de cocina, SHA-256 de la mezcla, duración, BPM, guía, las primeras
líneas de la letra **ya en milisegundos**, los avisos del plan de canto y los nombres de las dos copias. Las copias
(`canciones\` y `canciones-con-nombre\`), la guía y la letra se quedan en la PC; la base de la prueba se tira.

**Con el Núcleo de verdad** (cuando el NAS ya tenga el token): pide la canción como manager (`comando` por Muse) y
en la PC

```powershell
vtshow cocina servir --config C:\LunikaTV\vtshow\cocina-pc.yaml --una-vez     # espera un trabajo, lo cocina y sale
```

Sin `--una-vez` se queda sirviendo (ponlo como tarea programada al iniciar sesión, en la misma sesión donde
corre OBS, para compartir el mutex). Si lo detienes (Ctrl+C) con una cocina en marcha, esa cocina sigue viva y la
retoma al volver a arrancar.

## Supuestos (por confirmar con el manager)

- **Voz guía.** «Stem seco clásico» no está definido en lo que hay: se toma la voz convertida y nivelada
  (`guia` en la configuración), no el `vocals.wav` de Demucs. Cambiarlo es una línea del YAML.
- **Adelanto de la guía.** `guia_adelanto_ms: 630` (ya en `personajes/<slug>/canto.yaml`) significa que la guía va
  630 ms **antes** que la mezcla; el adaptador no lo toca.
- **Género.** La cocina no lo mide; llega vacío y la canción queda «pendiente de género» hasta que el manager lo
  ponga (`genero_cancion`), como en el sistema actual.
- **Búsqueda sin link.** Heurística conservadora (ver arriba); se afina con los primeros pedidos reales.
- **Números:** 15 s entre latidos (el Núcleo da 60), 15 min sin avance para dejar de latir, 45 s–12 min de duración.
