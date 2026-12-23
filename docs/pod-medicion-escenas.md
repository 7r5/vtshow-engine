# Medir el pod con la página real (escenas web y avatar)

Guía paso a paso de la medición de 3 h del hito 3: la misma de siempre (`--horas 3 --calentamiento-min 60`), pero transmitiendo el show de un personaje
con su arte real en la escena EN VIVO. Complementa a [`pod-pc.md`](pod-pc.md); el criterio y el veredicto son los de allá.

En esta guía `<repo>` es el clon de este repo en la PC, `<paquete>` la carpeta `personajes/` del repo del personaje, `<datos>` la carpeta `datos/` de la PC
y `<slug>` el nombre del personaje. Es una guía para la PC con Docker Desktop y PowerShell; ninguna ruta personal va aquí.

## Reglas duras

- Todo oculto: ninguna ventana (ni VLC ni ffplay). Lo de `vtshow` en segundo plano se lanza con `vtshoww` (el mismo comando, sin consola); lo demás con
  `Start-Process -WindowStyle Hidden`, comprobando que no quede ventana (Windows 11 no siempre la esconde). Se guarda el PID de cada uno y al final se detienen solo esos.
- No reiniciar nada durante la corrida (la PC, `wsl --shutdown`, Docker Desktop, el contenedor): un reinicio la descalifica; si pasa, se reporta, no se rearma en silencio.
  Tampoco mandar `escenas ir` mientras corre `medir`.
- No cambiar umbrales, duración ni calentamiento después de ver datos. No transmitir a Twitch. No hacer commits desde la PC.
- El pod no está aprobado hasta que lo diga el informe de esta corrida. Quien mide reporta lo que dice el informe, no lo interpreta.
- Ni el arte del personaje ni nada de `<datos>` sale de la PC: quien analiza lee la carpeta de la medición, nada más.

## 1. Preparar (antes de empezar el reloj)

1. La cocina debe estar parada. Respaldar en otra carpeta con fecha: `git status --short`, `despliegue\pod\.env` y `despliegue\pod\medicion\`.
2. Actualizar el clon (no re-clonar: `datos\` y `.env` no están en git):
   ```powershell
   cd <repo>
   git fetch origin
   git reset --hard origin/main
   Test-Path despliegue\pod\compose.escenas.yaml      # tiene que decir True
   ```
3. **El paquete del personaje.** `<paquete>` es la carpeta de `$env:VTSHOW_PERSONAJES` si está puesta; si no, `personajes\` del clon. Tiene que traer
   `<slug>\escenas\escenario.yaml` y `<slug>\arte\manifiesto.yaml`. Si no están, parar y avisar: no se inventan.
4. **El arte, verificado antes de meterlo al pod** (el arte va en `<datos>\arte`):
   ```powershell
   $env:VTSHOW_PERSONAJES = "<paquete>"; $env:VTSHOW_DATOS = "<datos>"
   vtshow arte verificar --personaje <slug>
   vtshow escenas verificar --personaje <slug>
   ```
   Las dos deben decir ✓. Si faltan los archivos de las escenas: `vtshow escenas traer --personaje <slug> --desde <carpeta con los archivos de OBS>`
   (solo lee el origen; preguntar al manager cuál es). Si algo más falla, parar y reportar el mensaje exacto.
5. Agregar a `despliegue\pod\.env` sin borrar lo que ya trae (`VTSHOW_POD_AUDIO_RETARDO_MS` y los hilos se quedan). Rutas con `/`:
   ```text
   VTSHOW_PERSONAJE=<slug>
   VTSHOW_PERSONAJES_HOST=<paquete, con />
   VTSHOW_ARTE_HOST=<datos, con />/arte
   VTSHOW_CANCIONES_HOST=<datos, con />/personajes/<slug>/canciones
   ```
   Solo se montan `datos\arte` y la carpeta de canciones del personaje, nunca `datos\` entera (ahí hay secretos). Si el pod sale con «escena no quedó listo en 60 s» (verificar todo el arte por una carpeta de
   Windows tarda), agregar `VTSHOW_POD_ESPERA_ARRANQUE_S=180` y reintentar.
6. Reconstruir el pod con las escenas. Los dos `-f` van en **cada** comando de `docker compose`, también en los de vigilar:
   ```powershell
   docker compose -f despliegue/pod/compose.yaml -f despliegue/pod/compose.escenas.yaml up -d --build
   docker compose -f despliegue/pod/compose.yaml -f despliegue/pod/compose.escenas.yaml ps    # esperar a healthy
   ```
   Si no llega a `healthy`: `... logs --no-color pod`. El motivo trae el final del registro de la escena y dice qué archivo del arte falta o cambió. Se reporta tal cual.
7. **Comprobar que transmite la página real** (todavía sin medir). Los archivos van a la carpeta de la medición, que se crea aquí:
   ```powershell
   $carpeta = (Get-Date -Format "yyyy-MM-dd") + "-3h-escenas"
   New-Item -ItemType Directory -Force despliegue\pod\medicion\$carpeta | Out-Null
   $esc = @("compose","-f","despliegue/pod/compose.yaml","-f","despliegue/pod/compose.escenas.yaml")
   docker @esc exec pod vtshow escenas ir "EN VIVO"                      # debe imprimir ✓ la página muestra «EN VIVO»
   docker @esc exec pod python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8773/v1/estado').read().decode())" | Out-File -Encoding utf8 despliegue\pod\medicion\$carpeta\escenas-estado-inicio.json
   docker @esc exec pod ffmpeg -v error -y -f x11grab -draw_mouse 0 -video_size 1280x720 -i :99.0 -frames:v 1 /medicion/$carpeta/vista-inicio.jpg
   ```
   (`Out-File -Encoding utf8`, no `>`: en Windows PowerShell `>` escribe UTF-16 y no se puede leer después.) En `escenas-estado-inicio.json`: `estado.pagina.errores` debe
   ser `[]`, `estado.pagina.avatar_listo` `true` y `estado.fondo.sonando` `true`. Si hay errores o el avatar no cargó, **no empezar**: reportar con el JSON.
8. **Calibrar el desfase con esta página** (el valor de `VTSHOW_POD_AUDIO_RETARDO_MS` se calibró con la página de prueba). Con el pod ya unos minutos arriba:
   `docker @esc exec pod vtshow pod medir --minutos 5 --carpeta /medicion/calibrar-escenas --desfase-min 1` y leer «desfase al final» en
   `despliegue\pod\medicion\calibrar-escenas\informe.md`. Entre −50 y +50 ms, seguir. Si no, **no corregirlo por cuenta propia**: reportar el número y esperar
   (cambiar `VTSHOW_POD_AUDIO_RETARDO_MS` cambia el plan de la medición).
9. La PC no debe dormirse: anotar `powercfg /q`, poner `powercfg /change standby-timeout-ac 0` y `powercfg /change hibernate-timeout-ac 0`. Si Windows tiene un reinicio
   pendiente, avisar antes de empezar. Anotar también `docker stats --no-stream`.

## 2. Arrancar (en este orden, sin pausas largas)

```powershell
cd <repo>
$carpeta = (Get-Date -Format "yyyy-MM-dd") + "-3h-escenas"      # la del paso 7
$esc = @("compose","-f","despliegue/pod/compose.yaml","-f","despliegue/pod/compose.escenas.yaml")
docker @esc exec pod vtshow escenas ir "EN VIVO"        # por si algo la cambió; ✓ antes de seguir
```

1. Registro de la PC (oculto):
   `Start-Process -WorkingDirectory <repo> -FilePath vtshoww -ArgumentList "pod","anfitrion","--salida","despliegue\pod\medicion\$carpeta\anfitrion.csv","--cocina-patron","cocina_completa"`.
2. La cocina trabajando las 3 h completas, oculta: el bucle de `cocina probar` con `--personaje <slug>` (no `cocina servir`). Confirmar en `anfitrion.csv` que hay CPU de `cocina_completa`.
3. La medición, dentro del pod:
   ```powershell
   docker @esc exec -d pod sh -c "vtshow pod medir --horas 3 --calentamiento-min 60 --carpeta /medicion/$carpeta --cocina /medicion/$carpeta/anfitrion.csv > /medicion/$carpeta/medir.log 2>&1"
   ```
   A los 2 minutos, `tail -n 3` de `medir.log` avanza y `meta.json` dice calentamiento 3600. Anotar la hora de inicio y la de fin esperada (inicio + 3 h).

## 3. Vigilar (cada ~30 min, solo mirar)

- `docker @esc ps`: el pod sigue `healthy` y su tiempo en marcha crece (si se reinició, se ve aquí).
- `tail` de `medir.log` y que `muestras.jsonl` siga creciendo.
- Que `anfitrion` y el bucle de la cocina sigan vivos. Si la cocina se para, relanzarla y reportar la hora exacta.
- La página sigue reportando: el `GET /v1/estado` del paso 7 (es de solo lectura) dice `edad_ms` menor a 3000 y `estado.escena` «EN VIVO». Si no, anotar la hora y reportar; no arreglarlo.
- Se puede usar la PC, pero sin dormirla ni cerrar Docker Desktop.

## 4. Terminar (cuando `medir.log` diga que acabó, ~3 h después)

1. El informe queda en `despliegue\pod\medicion\$carpeta\informe.md` e `informe.json`, junto a los datos crudos. El último renglón de `medir.log` trae el código de salida:
   0 aprobado, 1 no aprobado, 2 no concluyente.
2. Antes de tocar nada, guardar el estado final: `escenas-estado-fin.json` (el mismo `GET`, con `Out-File -Encoding utf8`) y `vista-fin.jpg` (la misma captura).
3. Detener `anfitrion` y el bucle de la cocina (solo por el PID que se arrancó), restaurar los `powercfg` anotados y dejar el pod encendido.
4. Reportar la hora de inicio y fin, el código de salida y la línea de veredicto del informe, y que no se movió nada de `medicion\$carpeta`.

## Qué mide y qué no

El pod transmite la escena EN VIVO (con avatar, stickers, chat y la música de fondo) quieta, sin nadie hablando ni cantando. No cubre las otras escenas (la de video, la de canto)
ni el avatar hablando: es la escena que más tiempo estará al aire, no todo el show. Lo demás queda en los issues del [roadmap](https://github.com/7r5/vtshow-engine/issues/13).
