# La cocina en la PC

El adaptador (`vtshow cocina servir`) es el lado de la PC de la cocina de canciones. **Envuelve** a
`cocina_completa.py` (no la reemplaza ni la importa): le toma trabajos a la API, la corre una a la vez,
la vigila y, antes de reportar «lista», verifica lo que entregó.

Los datos medidos del BPM que reporta la cocina — si sale al doble, cuándo sí y cuándo no — están en
[`bpm-cocina.md`](bpm-cocina.md).

```text
API (NAS)  ──tomar──▶  adaptador  ──▶  cocina_completa.py  (yt-dlp → Demucs → RVC → mezcla → BPM → letra)
   ▲                      │ latidos (mientras la cocina avanza)
   └──── resultado ◀──────┘ solo con la entrega verificada
```

## Qué hace, en orden

1. **Una a la vez, en la PC.** Antes de tomar nada: candado del sistema (en Windows, dos mutex: el del lanzador
   viejo `cocina_job.ps1`, que es de cada sesión de Windows, y el mismo con prefijo `Global\`, que ve también una
   cocina lanzada por SSH en otra sesión) y nadie más cocinando (busca `cocina_completa.py`, `producir_pc.py`,
   `producir_cancion.py` vivos). Si no puede verificarlo, no toma nada. **Lo que no puede mirar:** un proceso de
   Python de otro nivel de permisos (p. ej. una sesión de administrador por SSH) no deja leer su línea de
   comando. Si hay uno así **y** la carpeta de trabajo cambió hace menos de `sin_progreso_s`, se cuenta como una
   cocina viva y no se toma nada; si lleva más rato quieta, se sigue y `revisar` lo dice. Lo que dejó la propia
   cocina del adaptador no cuenta como ajeno. Para que vea todo, corre el adaptador con los mismos permisos.
   **Probado en Windows real el 22 dic (#55), con las dos sesiones de verdad** (la cocina en la sesión interactiva y las sondas
   desde SSH y desde una terminal sin elevar): mientras otra sesión cocina, `revisar` dice que otra cocina tiene el candado y que hay
   una cocina viva, y `servir --una-vez` no toma trabajo; con un Python ilegible (de otro nivel de permisos) y la carpeta de trabajo
   con actividad reciente, `revisar` lo cuenta como cocina viva aunque el candado salga libre; con todo parado, el candado queda
   libre en las dos sesiones. **El candado se toma por ciclo** (`ciclo()` lo toma y lo suelta al terminar): un adaptador sirviendo en
   espera, sin trabajo, no lo sostiene entre ciclos, y `revisar` dice «libre» aunque otra sesión esté esperando; solo se ve tomado
   mientras una cocción real está en curso, que es cuando importa. Sin ver: la lectura simétrica exacta (la terminal del usuario
   mirando una cocción lanzada por SSH), porque la descarga rebotó con el bot-check de YouTube esa noche; el mecanismo es el mismo
   mutex `Global\` en las dos direcciones.
2. **Toma el trabajo** (`POST /v1/cocina/tomar`: trae título, artista y link).
3. **La fuente verificada.** Con link: solo YouTube, un video suelto, que no sea en vivo y que dure entre 45 s y
   12 min; se normaliza a `watch?v=<id>`. Sin link: busca y elige solo una subida claramente oficial (todo el
   título, canal del artista / «- Topic» / VEVO / «oficial», sin cover, karaoke, remix, en vivo…). Si no hay una,
   reporta `no_encontrada` y Pixela le pide el link a esa persona. Si YouTube no responde es una **falla**, no
   «no encontrada».
   Entre las que valen se prefiere la que dura lo que la grabación (según LRCLIB) y la que no es video clip; si
   la búsqueda solo trae el video, se pregunta además por «… audio» (#173).
   **Antes de entregar** se revisa que no traiga algo que no es la canción: si la mezcla dura 15 s o más que las
   grabaciones conocidas y la letra empieza a oírse tarde, o al principio se dice algo que no está en ella, se
   aparta y se cocina otra fuente (una sola vez; cada intento es una cocina entera). Si tampoco sirve, no queda
   «lista» y se pide el link del audio. Sin artista, sin letra en LRCLIB o con `letra_por_internet: false` no hay
   con qué comparar y no se juzga.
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
   - **boca**: la voz guía se mide **una vez** (nivel cada 20 ms, 0–255) y esa envolvente viaja con la canción
     (ver «La boca y el reloj» abajo);
   - letra: las líneas largas en pedazos, de **segundos a milisegundos**, ordenada y recortada a la duración de la
     canción (máx. 400 líneas de 200 caracteres);
   - BPM (40–250), duración, y el **género** (ver «El género» abajo). La octava del BPM se revisa contra la
     envolvente de la voz antes de entregarlo: si la envolvente apoya la otra octava se corrige con aviso
     solo cuando el medido está fuera de 70–140 BPM y la corrección cae dentro de ese rango, y si nada lo
     confirma queda «BPM dudoso» con aviso siempre, y el balanceo usa el valor conservador (el medido
     plegado a 70–140 BPM). Ver `docs/decisiones.md`, «Octava del BPM».
   Lo que falte se entrega con **avisos** (sin guía, sin BPM, sin letra, sin envolvente…) que llegan al manager
   como alarma.
7. **Si el adaptador se reinicia** con una cocina viva, la retoma (diario + pid y hora de inicio); si ya
   terminó, entrega lo que dejó; si el Núcleo ya no la tiene como suya, la detiene.

## Instalar y probar (la primera vez)

En el NAS: `vtshow token nuevo --cliente cocina --nota "PC de la cocina"` (se muestra una sola vez).

En la PC (cambia `<carpeta de la cocina>` por la carpeta donde vive tu cocina; los comandos son de ejemplo):

```powershell
git clone https://github.com/7r5/vtshow-engine ; cd vtshow-engine
pip install -e ".[pc]"
copy despliegue\cocina-pc.ejemplo.yaml <carpeta de la cocina>\vtshow\cocina-pc.yaml     # y ajusta lo que cambie
# El token va en un ARCHIVO (token_archivo en esa configuración), no en una variable de entorno. Sin pegarlo en la
# línea de comandos (queda en el historial de PowerShell): se pide oculto y se guarda como texto simple.
$t = Read-Host "Token de la cocina" -AsSecureString
[Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($t)) | Set-Content -NoNewline -Encoding ascii "<carpeta de la cocina>\vtshow\token-cocina.txt"
icacls "<carpeta de la cocina>\vtshow\token-cocina.txt" /inheritance:r /grant:r "${env:USERNAME}:F"      # solo tu usuario
vtshow cocina revisar --config <carpeta de la cocina>\vtshow\cocina-pc.yaml --buscar "Amor eterno" --artista "Rocío Dúrcal"
```

**El token de la cocina vive en un archivo** (`token_archivo` de `cocina-pc.yaml`, o `--token-archivo`), igual que el del
Conductor, la ingesta y el pod. Antes era la variable de usuario `VTSHOW_TOKEN_COCINA`: cualquier programa del mismo
usuario la ve y un instalador que vuelque el entorno la copia (el 17 dic apareció en cuatro registros y hubo que
rotarlo). Reglas: con `token_archivo` solo se mira el archivo (vacío, ausente o ilegible es un error claro, no se cae a la
variable en silencio); el archivo debe traer solo el token, en texto simple (con o sin BOM; el UTF-16 de `>` de PowerShell se
rechaza y el error lo dice); y el valor nunca sale en un mensaje. La variable `token_env` sigue funcionando como **último
recurso** y `revisar` y `setup` lo avisan. `revisar` y `setup --cocina-config` también comprueban los permisos del
archivo: en Windows, con `icacls`, que no herede los de la carpeta ni lo lea un grupo amplio (si no, imprimen el
`icacls … /inheritance:r /grant:r` que lo arregla); en Linux/macOS, que sea modo 600.

Para pasar una PC que ya usa la variable: crear el archivo como arriba, poner `token_archivo: <ruta>` en la
configuración, borrar la variable de usuario (`[Environment]::SetEnvironmentVariable("VTSHOW_TOKEN_COCINA", $null, "User")`),
volver a lanzar la tarea programada oculta y comprobar con `vtshow cocina revisar` que sale «el token se lee del archivo»
y «la API me reconoce como «cocina»». Si el token estuvo en la variable, conviene rotarlo (`vtshow token revocar` y uno nuevo).

`revisar` comprueba rutas y permisos, `yt-dlp` y `ffprobe`, los desafíos JS de YouTube (sin eso YouTube da
403 al bajar: #58), el candado, que no haya cocinas vivas, que la API reconozca el token con alcance de cocina
y, con `--buscar`, qué versión elegiría (la ves tú antes de cocinar).

**Los desafíos JS se le preguntan al yt-dlp real, no al python ni al PATH.** `revisar` corre el binario de
`yt_dlp` de la configuración con `-v` y lee su salida: la línea de bibliotecas opcionales dice si ese yt-dlp
ve `yt-dlp-ejs` y en qué versión (la que va a usar, sea un `yt-dlp.exe` suelto o los Scripts de otro
intérprete; revisar el python de la cocina no sirve si la descarga corre en otro lado), y la línea
«JS runtimes» dice qué runtime detectó. Que Node esté en el PATH **no** prueba que yt-dlp lo use: desde
2025.11 yt-dlp solo activa Deno por defecto y usa Node solo si se le pide (`--js-runtimes node` o su archivo
de configuración). Además se comprueba Node aparte: se lee su versión (`vMAYOR…`) y hace falta **Node 20 o
mayor**. El paquete se instala junto a ese yt-dlp, en su mismo intérprete o carpeta:
`python -m pip install yt-dlp-ejs` solo vale si ese python es el de ese yt-dlp.

**La versión de ejs se muestra, no se compara.** El ✓ de `revisar` dice qué versión de `yt-dlp-ejs` ve ese
yt-dlp, pero yt-dlp rechaza un `yt-dlp-ejs` cuyo *major.minor* no coincide con el que él espera, y su salida
`-v` **no** imprime la versión esperada: un ejs viejo puede salir ✓ en `revisar` y ser rechazado al bajar.
Si una bajada da 403 pese al ✓, actualiza `yt-dlp-ejs` junto a ese yt-dlp antes de buscar otra causa.

**`yt_dlp` de la configuración debe ser el mismo yt-dlp que usa `cocina_completa.py`.** Toda esta
comprobación le pregunta al binario de `yt_dlp`; si la cocina real baja con otro yt-dlp (otro ejecutable,
otro intérprete u otra configuración, p. ej. `--js-runtimes` o `--no-js-runtimes` solo en un lado), el ✓ de
`revisar` habla de un yt-dlp que no es el que cocina y no prueba nada de la bajada real.

**Node se exige siempre, aunque yt-dlp reporte solo Deno.** Es una decisión de diseño: el proyecto se
estandariza en Node para los desafíos JS, así que `revisar` pide Node 20 o mayor aparte de lo que diga la
línea «JS runtimes». Que yt-dlp vea Deno no exime de tener Node instalado y visible.

**El PATH que cuenta es el que ve la cocina programada, no el de tu terminal.** `which("node")` y el `-v` de
yt-dlp se resuelven con el PATH del proceso que corre `revisar`. Si lo corres por SSH o en una terminal y la
cocina corre como tarea programada (posiblemente otra sesión, otra cuenta o un gestor de versiones por
usuario, p. ej. nvm o fnm), cada uno puede ver un PATH distinto y `revisar` puede dar bien donde la cocina
luego falla, o al revés. Corre `revisar` desde el mismo contexto que la tarea programada de la cocina (misma
sesión y misma cuenta) o deja Node y yt-dlp en un PATH de sistema, visible para ambas.

**Prueba completa sin el NAS** (la primera, y la que sirve para afinar la búsqueda y la guía): cocina UNA canción
de verdad —la cocina real de tu PC, ~15–20 min— con un Núcleo efímero en una carpeta temporal:

```powershell
vtshow cocina probar --config <carpeta de la cocina>\vtshow\cocina-pc.yaml --titulo "Amor eterno" --artista "Rocío Dúrcal"
# o con un link:  --link https://www.youtube.com/watch?v=…
```

Si el candado lo tiene otra cocina, `probar` no espera: lo dice en `nota` y termina. Usa su propio diario
(`estado\probar\`) y se olvida del de una prueba cortada; el diario del servicio no lo toca. Lo que pasó queda
en `estado\probar.log` (el servicio, en `estado\adaptador.log`: 1 MB × 3).

Al final imprime lo que quedó: estado, número de cocina, SHA-256 de la mezcla, duración, BPM, guía, las primeras
líneas de la letra **ya en milisegundos**, los avisos del plan de canto y los nombres de las dos copias. Las copias
(`canciones\` y `canciones-con-nombre\`), la guía y la letra se quedan en la PC; la base de la prueba se tira.

**Con el Núcleo de verdad** (cuando el NAS ya tenga el token): pide la canción como manager (`comando` por Muse) y
en la PC

```powershell
vtshow cocina servir --config <carpeta de la cocina>\vtshow\cocina-pc.yaml --una-vez     # espera un trabajo, lo cocina y sale
```

Sin `--una-vez` se queda sirviendo (ponlo como tarea programada al iniciar sesión, **sin ventana**: ver «Sin
ventanas»). Si lo detienes (Ctrl+C) con una cocina en marcha, esa cocina sigue viva y la retoma al volver a arrancar.

## Si el adaptador se cae (#191)

El 22 dic el adaptador murió a media canción sin dejar una sola línea, y el pedido se quedó sin entregar. Por eso
`servir` (sin `--una-vez`) son dos procesos: el **vigilante**, que es lo que arranca la tarea, y el **adaptador**, su hijo.

- Si el adaptador se cae, el vigilante lo vuelve a levantar (a los 5, 15, 60 y luego 120 s) y el adaptador **retoma o
  entrega** el trabajo que tenía en el diario. La cocina en marcha no se toca.
- No lo levanta si se detuvo por algo que arregla una persona: falta configuración (código 2), o token rechazado o
  Núcleo de una versión anterior (código 3). Con 5 caídas en 30 minutos tampoco insiste más (código 1): el pedido
  se atora y el manager lo ve.
- En `estado\` queda qué pasó: `vigilante.log` (arranques y códigos de salida), `adaptador.log` (lo de siempre, y
  ahora también por qué se detuvo) y `adaptador-caida.log` (la pila de Python, si muere por una falla de bajo nivel).
- **Actualizar o reiniciar:** detén la tarea y vuelve a arrancarla. Si el adaptador viejo estaba cocinando, termina y
  entrega esa canción y se cierra solo; el nuevo espera el candado. Así no hay dos cocinas a la vez.
- Lo que esto no cubre: si algo cierra a los dos procesos a la vez (apagar la PC, cerrar la sesión de Windows, matar
  todos los `python`), no queda quién lo levante; eso es de la tarea programada.

## La letra

**El texto que se ve es el de internet; si no se puede comprobar, la canción sale sin letra** (decisión del manager,
2026-12-22). La transcripción de la cocina (Whisper) ya no se muestra: se equivoca demasiado. Solo sirve para comprobar
que la letra de internet sea de esa canción. Todo es automático, sin revisión a mano.

1. **Se buscan candidatas** en [LRCLIB](https://lrclib.net) (gratis, sin llave): primero la de la misma grabación
   (título, artista y duración ±3 s), luego la misma canción en otra duración y al final el mismo título de cualquier
   artista, que es como se encuentra la original de un cover. Solo letras **con tiempos** (mínimo 16 líneas que abarquen
   20 s). Lo que el título o el artista traen entre paréntesis («(cover IA)», «(En vivo)») no se busca.
2. **Se comprueba** cada candidata, en ese orden, contra lo que Whisper oyó en la voz original (`letra_oida.py`): las
   palabras oídas que están en la letra, en el mismo orden y junto a otra, sin mirar las horas. Con al menos 20 así y el
   30 % de lo oído, **es** esa letra; si se oyeron 30 palabras o más y menos del 10 % está en ella, **es otra** y se
   descarta aunque la voz encaje. La de la misma grabación también vale si sus líneas encajan con la envolvente de la voz
   (puntaje ≥ 0.40, pico ≥ 6 y las dos mitades por separado) y lo oído no la desmiente.
3. **Los tiempos** se ponen por alineación forzada contra la **voz original** separada de la canción (no contra la voz
   convertida): [stable-ts](https://github.com/jianfch/stable-ts) con el modelo `small` de Whisper dice cuándo se canta
   cada palabra. Lo que quedó mal puesto se quita: amontonado (líneas que esta versión no canta), sin voz debajo o a más
   de 10 s de donde se oyó. Si queda menos de la mitad de la letra (o menos de 8 líneas), se prueba la siguiente
   candidata.
4. **Las líneas largas salen en pedazos** de a lo más 44 letras, uno tras otro, cortados en la puntuación o entre frases
   y sin dejar una palabra sola (`partir.py`). Cada pedazo entra cuando se canta su primera palabra. Ninguno pasa como un
   destello: el que duraría menos de un segundo se queda un poco más, entra un poco antes o se junta con su vecino.

El aviso de la entrega dice qué pasó: «N líneas, alineadas con la voz original», «es de otra versión (…): revísala», o
«sin letra en pantalla: ninguna de internet se pudo comprobar».

- **El alineador se instala aparte**, para que el adaptador no cargue torch (todo libre y local; en CPU, con prioridad
  baja, tarda menos de un minuto por canción):

  ```
  py -3.13 -m venv <carpeta de la cocina>\alineador
  <carpeta de la cocina>\alineador\Scripts\python -m pip install stable-ts-whisperless==2.19.1 faster-whisper==1.2.1 "av<19"
  ```

  y en `cocina-pc.yaml`: `alineador_python: <carpeta de la cocina>\alineador\Scripts\python.exe`. No necesita `ffmpeg`
  en el PATH: el audio lo lee PyAV, que viene con faster-whisper
  (con `av<19`: esa versión de faster-whisper no sirve con PyAV 19). La voz original se toma
  de `voz_original` (por defecto, donde la deja Demucs dentro de la carpeta de trabajo). El modelo se baja solo la primera
  vez si no está ya en la PC. `vtshow cocina revisar` comprueba que ese Python importe las bibliotecas y lea un audio. **Sin**
  `alineador_python`, o si la alineación falla, la letra comprobada se muestra con tiempos aproximados (los del LRC
  corridos con la voz, o los de lo que Whisper oyó) y el aviso lo dice.
- **Medirla con canciones reales.** `vtshow cocina medir-letra --config cocina-pc.yaml` dice qué canciones tienen guía y
  transcripción en `canciones\`; con `--lista canciones.tsv` (una línea por canción: `kid`, título y artista, separados por
  tabulador) baja las candidatas de LRCLIB (a la memoria, sin guardarlas), dice en cuántas canciones se usaría una letra y
  de dónde salieron sus tiempos, y cruza cada canción con la letra de **las demás** (las ajenas: ninguna debería pasar).
  **Solo imprime números** por `kid`; `--salida informe.json` guarda lo mismo. Va oculto como todo en la PC y no toca la
  cocina ni el NAS.
- Prueba real (2026-12-22, dos canciones con letra de referencia): contra la voz original, la alineación puso las líneas
  con un error mediano de 0.1–0.2 s y del 89 al 100 % a menos de 1 s; correr el LRC entero con la envolvente (lo de antes)
  rechazaba las tres canciones probadas. En un cover 22 s más corto que la original colocó 50 de 56 líneas.
- **Rehacer solo la letra de lo ya cocinado** (no toca el audio): `vtshow cocina rehacer-letra --config cocina-pc.yaml
  --ensayo` dice qué haría con cada canción lista y sin `--ensayo` lo hace (`--cancion 62` para una sola). Usa lo que la
  cocina dejó en la PC: la voz original separada, la guía, lo que Whisper oyó y la mezcla (con su SHA-256, para no usar
  archivos de otra cocinada con el mismo número). La que no tenga voz original se deja como está y se cuenta
  (`sin_voz_original`); si LRCLIB no contesta, también. Si ninguna letra se puede comprobar, queda sin letra. Necesita el
  NAS con esta versión (rutas `/v1/cocina/canciones`).
- **La letra no se guarda en el repo ni en los registros**: va en la base del personaje, como siempre.
- **Derechos**: LRCLIB no declara una licencia para las letras (las aporta su comunidad). Es una decisión del
  manager usarla; se apaga con `letra_por_internet: false` y todo vuelve a la transcripción de la cocina (que sí se
  muestra, con sus avisos).
- **Apagarla o encenderla sin reiniciar**: el adaptador vuelve a leer la línea `letra_por_internet` de
  `cocina-pc.yaml` antes de cada canción. Quien edite el archivo (tú, o Muse por SSH) cambia lo que pasa desde la
  **siguiente** canción que se cocine; las ya entregadas conservan su letra. Un archivo a medio escribir, roto o
  con un valor que no es `true`/`false` no cambia nada (vale el último valor bueno); si se borra la línea, vale
  `true`. El cambio queda en `adaptador.log` («letra_por_internet: ahora está apagado»).
- Con `--buscar` y un artista, `vtshow cocina revisar` dice si LRCLIB tiene la canción con tiempos.
- Cortesía con el servicio: un `User-Agent` con el nombre y versión (y el `contacto` opcional), 0.5 s entre
  peticiones, se respeta `Retry-After` y no se insiste más de 30 s.

**Lo que se avisa.** La letra llega en segundos y se convierte (ver arriba). Además de lo que descarta, el
adaptador **dice** cuando la letra existe pero no sirve para un karaoke: si termina mucho antes que la canción
(«termina en 3:44 y la canción dura 6:49», más que el mayor de 60 s y 25 %) o si trae líneas de más de 15 s («el
karaoke saldrá en bloques»). Se entrega igual; el aviso llega al manager. Con la cocina de hoy (Whisper `small`, un
segmento por frase y VAD) una canción de 6:49 salió en 6 bloques de hasta 47 s que acaban en 3:44: el detector de
voz (Silero) casi no reconoce el canto. Por eso se muestra la letra de internet; mejorar la transcripción de
respaldo (regiones por energía de la voz, líneas de ≤7 s) queda como mejora aparte, y después de ~4:15 la
transcripción de esa canción no era fiable (`small` y `medium` casi no coinciden).

## Sin ventanas

Todo programa que el adaptador lanza en Windows (la cocina, yt-dlp, ffprobe) va con `CREATE_NO_WINDOW`: no abre ni
parpadea una consola, y lo que ellos lancen la hereda sin ventana. Una prueba recorre todo `vtshow/cocina/` y falla
si aparece un `subprocess` nuevo sin decidir lo de la ventana.

**Lo que arranca solo** (la tarea de `servir`) usa `vtshoww`, el mismo comando que `vtshow` pero sin consola: no hay
ventana que ver ni que cerrar. No lo envuelvas en `powershell` ni en `cmd`, que abren la suya; en Windows 11
`-WindowStyle Hidden` no siempre la esconde. Cerrar esa ventana tumba la cocina (#191). La tarea se registra así
(`pip install -e ".[pc]"` crea `vtshoww.exe` junto a `vtshow.exe`):

```powershell
$accion = New-ScheduledTaskAction -Execute (Get-Command vtshoww).Source -Argument 'cocina servir --config "<carpeta de la cocina>\vtshow\cocina-pc.yaml"'
$disparo = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$ajustes = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "vtshow cocina" -Action $accion -Trigger $disparo -Settings $ajustes
```

Sin `-ExecutionTimeLimit 0`, Windows detiene la tarea a los 3 días. No hace falta guardar la salida: todo queda en
`estado\`. Lo que abras tú en una terminal (`revisar`, `probar`) sigue en esa terminal.

## La boca y el reloj

Antes la boca seguía la voz guía **tocada aparte** de la mezcla. Dos reproducciones que arrancan con latencias
distintas se desfasan, y eso se tapaba a oído con un adelanto fijo (`guia_adelanto_ms: 630`, el «−0.63 s»).

Ahora el adaptador mide la guía una sola vez, al cocinar, y la entrega como `boca` (`paso_ms` 20 + un byte de nivel
por paso, en base64; 3 minutos son 9 000 bytes). La mezcla se arma poniendo instrumental y voz a partir del
segundo 0, así que la línea de tiempo de la guía **es** la de la mezcla: la escena lee el nivel con el cursor de
la mezcla (`plan.boca`, `plan.boca_adelanto_ms`) y no hay segunda reproducción que se desfase. La guía se queda
como respaldo y para las canciones viejas que no traen envolvente (esas siguen con `guia_adelanto_ms`).

- Solo WAV de 16 bits (lo que escribe la cocina). Si la guía es ilegible, está en silencio o no dura lo mismo
  que la mezcla (±2 s), la canción se entrega igual **sin** envolvente y con un aviso.
- El Núcleo vuelve a comprobar que la envolvente dure lo que la canción; si no cuadra la descarta y avisa.
- `boca_adelanto_ms` (en `canto.yaml`, 0 por defecto) es el único ajuste fino que queda: por ejemplo el retardo
  del códec MP3. Se calibra escuchando, no por decreto — pero su parte medible ya se midió (2026-12-20,
  `vtshow boca calibrar`, #20): en 6 canciones reales la mezcla decodificada suena +5 ms tras la guía
  (el decodificador compensa el retardo del códec), así que el componente de códec es ≈ −5 ms y el 0 de
  hoy ya cae dentro de un paso de la envolvente (20 ms). Lo que se calibra escuchando es el retardo de la
  salida del pod, que no está en los archivos.
- Lo que el «−0.63 s» compensaba además de la latencia (la boca abre por umbral y los ataques cruzan tarde) ahora
  es cosa de la escena: cuánto abre la boca para cada nivel.

## El género

La cocina no lo mide: lo **busca** (`genero_por_internet: true`). Con título **y artista**, pregunta a MusicBrainz
(`musicbrainz.org/ws/2`, sin llave): busca la grabación, y solo si **coincide** (puntaje ≥ 90, todas las palabras
del título, mismo artista) pide sus géneros y etiquetas, y los del artista. Una petición por segundo, con un
`User-Agent` propio (`contacto` en la configuración es opcional y es lo único que se agrega ahí).

- La PC solo **reporta etiquetas con sus votos**; el Núcleo elige la primera que tiene rotación propia en el
  personaje (`canto.yaml`: `rotacion` y `alias_genero`): las de la canción antes que las del artista, y dentro de
  eso las de más votos. Si ninguna sirve no se inventa: queda «pendiente de género» y el aviso dice qué etiquetas
  vio, para que el manager decida con `genero_cancion`.
- **El género del manager siempre gana**: si lo puso antes de cocinar ni se busca; si lo pone mientras se cocina o
  después, lo de internet no lo pisa (`genero_fuente`: `manager` / `internet` / `cocina`).
- Sin artista, o si MusicBrainz no responde o no encuentra la canción con certeza, no se estorba la entrega: la
  canción llega con un aviso de «género sin averiguar».
- `vtshow cocina revisar --buscar … --artista …` también prueba esta consulta; `vtshow cocina probar` imprime el
  género y su fuente.

## Supuestos

Confirmados por el manager (2026-12-16): la voz guía es la voz **convertida y nivelada** de la cocina (`guia` en
la configuración), no el `vocals.wav` de Demucs; el género se averigua por una API/internet; el desfase de la boca
se arregla de raíz (arriba), no con un número fijo.

Por confirmar:

- **Búsqueda sin link.** Heurística conservadora (ver arriba); se afina con los primeros pedidos reales.
- **MusicBrainz.** Las respuestas están probadas con la forma documentada de la API; contra el servicio real se
  verifica en la primera `revisar --buscar`.
- **Números:** 15 s entre latidos (el Núcleo da 60), 15 min sin avance para dejar de latir, 45 s–12 min de duración.
