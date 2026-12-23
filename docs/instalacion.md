# Instalación de punta a punta

El camino único, en orden, de un clon vacío a un show completo: qué cuentas hacen falta, dónde
se guarda cada secreto, qué se instala en cada máquina y **qué comprobar después de cada paso**.
Cada documento de detalle sigue existiendo ([`despliegue-nas.md`](despliegue-nas.md),
[`cocina-pc.md`](cocina-pc.md), [`pod-pc.md`](pod-pc.md), [`escenas.md`](escenas.md),
[`personaje-nuevo.md`](personaje-nuevo.md), [`ingesta-twitch.md`](ingesta-twitch.md)); esta guía
los ordena y dice en qué paso va cada uno.

La comprobación que resume a todas es un solo comando:

```bash
vtshow setup                                # ✓ / ✗ / avisos, con cómo arreglar cada ✗; sale con error si algo bloquea
vtshow setup --arreglar                     # solo lo seguro, con confirmación: crear datos/ y datos/secretos/ y poner 0600 en los secretos
vtshow setup --cocina-config cocina-pc.yaml # en la PC, también revisa que exista la configuración de la cocina
```

`setup` nunca imprime un secreto: de cada key solo mira la forma (que empiece como la de su
proveedor). Si un paso de esta guía falla, corre `vtshow setup` primero: casi siempre dice qué
falta y cómo arreglarlo (al final hay una tabla de síntomas).

## El mapa: qué corre dónde

| Pieza | Dónde | Qué es |
|---|---|---|
| Núcleo (API), MCP, respaldos | el NAS, con Docker Compose | la fila, las bases y los tokens; el corazón del sistema |
| Cerebro (opcional) | el NAS, un contenedor más | el LLM que propone las líneas; sin él el show sigue con frases de respaldo |
| Ingesta de Twitch | el NAS, un contenedor más | lee el chat de Twitch y publica lo que el personaje escribe |
| Ingesta de YouTube | el adaptador existe (`vtshow ingesta youtube`); aún sin servicio en el compose | lo mismo para el chat de YouTube Live, con su propio presupuesto de cuota |
| Cocina | la PC, Python sin contenedor | envuelve a la cocina de canciones que ya existe en esa PC |
| Pod de stream | la PC, Docker Desktop | dibuja el show (escenas + avatar) y lo entrega en un RTMP **local** |
| Personaje | su propio repo privado | Biblia, recetas, escenas y límites; el motor no trae ninguno real |
| Muse | donde lo use el manager | se conecta al MCP por un túnel, con su token |

Y todo lo vivo (bases, secretos, arte, canciones) vive en una carpeta `datos/` **fuera del repo**.

## Paso 0. Las cuentas (las crea el manager)

Ninguna contraseña ni key se pega en el chat, en un issue ni en el repo: cada secreto se escribe
directamente en su archivo, en la máquina donde corre (paso 2). Las cuentas que hacen falta:

- **Twitch**: una aplicación en [dev.twitch.tv](https://dev.twitch.tv/console/apps) y la cuenta
  del bot que escribirá en el chat, con su OAuth (y, si quieres subs, bits y canjes, un segundo
  OAuth del canal). Sus credenciales van en el paso 9.
- **ElevenLabs** (la voz): una cuenta y una voz creada; de ahí salen la API key y el id de la
  voz (paso 5). Sin esto el sistema funciona igual, con la voz local de pruebas.
- **Un LLM** (el Cerebro, opcional): OpenAI o Meta (la key de Meta se crea en dev.meta.ai →
  API keys). Uno de los dos basta; se guarda en el paso 6.
- **YouTube** (opcional, se puede dejar para el final): un proyecto en Google Cloud con la
  YouTube Data API v3 habilitada, un cliente OAuth y el canal autorizado con el scope
  `https://www.googleapis.com/auth/youtube.force-ssl`; sus credenciales van en
  `datos/secretos/youtube.yaml` (formato en [`ingesta-youtube.md`](ingesta-youtube.md)). El
  adaptador ya existe, pero todavía no tiene servicio en el compose del NAS ni prueba con la
  cuenta real del manager: la instalación completa funciona sin él.

## Paso 1. Qué necesita cada máquina

- **El NAS**: Docker con Compose y git. Dos datasets propios para vtshow: uno para `datos/` y
  otro para los respaldos.
- **La PC**: Python 3.12 o más nuevo, git, ffmpeg, Node 20 o mayor (lo pide la cocina, para los
  desafíos JS de YouTube) y la cocina de canciones que ya exista ahí. Docker Desktop con WSL 2
  solo hace falta para el pod (paso 12).
- **Cualquier otra máquina** sirve para probar la instalación en local (pasos 2 a 6 y el show
  simulado del paso 13) sin tocar ni el NAS ni la PC.

## Paso 2. Dónde va cada secreto

Todos los secretos de datos viven en `datos/secretos/`, con permisos 0600 (la carpeta, 0700), y
`despliegue/.env` (fuera del control de versiones) guarda solo los tokens que Compose necesita:

| Secreto | Dónde vive | Cómo llega ahí |
|---|---|---|
| Tokens del Núcleo | `datos/secretos/tokens.yaml` (solo las huellas SHA-256, nunca el token) | `vtshow token nuevo` (paso 5) |
| Key del LLM | `datos/secretos/openai.yaml` o `meta.yaml` | `vtshow cerebro llave` (paso 6) |
| Key de la voz | `datos/secretos/elevenlabs.yaml` (`api_key`) | la escribe el manager en el archivo |
| Id de la voz y términos protegidos | `datos/secretos/<slug>.yaml` (`elevenlabs_voz_id`, `terminos_protegidos`) | los escribe el manager en el archivo |
| Credenciales de Twitch | `datos/secretos/twitch.yaml` | las escribe el manager en el archivo (paso 9) |
| Credenciales de YouTube | `datos/secretos/youtube.yaml` | las escribe el manager en el archivo ([`ingesta-youtube.md`](ingesta-youtube.md)) |
| URLs de monitores de Uptime Kuma | `datos/secretos/kuma.yaml` (opcional) | las escribe el manager en el archivo |
| Token del Cerebro | `despliegue/.env`, como `VTSHOW_TOKEN_CEREBRO` | se copia del `token nuevo`, una sola vez |
| Token de la ingesta | `despliegue/.env`, como `VTSHOW_TOKEN_INGESTA` | igual |
| Token del túnel propio | `despliegue/.env`, como `CLOUDFLARE_TUNNEL_TOKEN` | solo si se usa el perfil `tunel` (paso 8) |
| Token de la cocina | un archivo en la PC (`token_archivo` de `cocina-pc.yaml`), solo para tu usuario | se copia del `token nuevo` (paso 5) con los comandos de `cocina-pc.md`; **nunca en el repo ni dentro del .yaml**. La variable `VTSHOW_TOKEN_COCINA` solo queda como último recurso: cualquier programa del mismo usuario la ve (#130) |
| Token del Conductor | un archivo suelto en la PC, montado en el pod como secreto | se copia del `token nuevo` (paso 12) |
| Token de Muse | el gestor de secretos del manager | con él se registra el conector (paso 8) |

Un token se muestra **una sola vez** al crearlo: si se pierde, se revoca y se crea otro
(`vtshow token revocar` quita todos los de ese cliente para ese personaje; el orden seguro está
en [`despliegue-nas.md`](despliegue-nas.md)). El repo tiene una prueba que lo escanea buscando
keys con forma real: un secreto pegado en un documento o en el código hace fallar la CI.

**Comprobar:** todavía nada que comprobar; esta tabla es el mapa al que vuelve cada paso.

## Paso 3. Instalar el motor y crear la carpeta de datos

En cualquier máquina (en el NAS este mismo código corre dentro de la imagen de Docker, paso 7;
la instalación local sirve para probar y para la PC):

```bash
git clone https://github.com/7r5/vtshow-engine
cd vtshow-engine
python -m venv .venv
. .venv/bin/activate            # en Windows: .venv\Scripts\activate
pip install -e ".[dev]"         # en la PC de la cocina: pip install -e ".[pc]"
vtshow setup --arreglar         # crea datos/ y datos/secretos/ (pide confirmación)
```

La carpeta de datos es `./datos`, relativa a la carpeta desde donde se corre el comando (no
necesariamente junto al clon); se mueve con `--datos <ruta>` o la variable `VTSHOW_DATOS`. En el NAS la fija `VTSHOW_DATOS_HOST` de `despliegue/.env` y en la PC de la
cocina cada quien usa la suya: no se comparte por red.

**Comprobar:** `vtshow --help` responde, y `vtshow setup` marca ✗ solo en lo que aún no existe
(tokens y keys): es el punto de partida correcto, no un fallo.

## Paso 4. El personaje

El personaje real vive en su repo privado. Clónalo junto al motor y apunta el motor a su
carpeta `personajes/`:

```bash
git clone <repo privado del personaje> ../mi-personaje
export VTSHOW_PERSONAJES=../mi-personaje/personajes     # en Windows: setx VTSHOW_PERSONAJES <ruta>\personajes
```

O crea uno nuevo desde la plantilla y rellena su paquete (recorrido completo en
[`personaje-nuevo.md`](personaje-nuevo.md)):

```bash
vtshow personaje nuevo <slug> --nombre "<Nombre>"
vtshow validar <carpeta de personajes>/<slug>
```

Ojo: `personaje nuevo` copia la plantilla `_plantilla` **desde la misma carpeta de
personajes** a la que apunta `VTSHOW_PERSONAJES`. Si la tuya aún no la tiene (un repo de
personaje recién creado), el comando falla con un `FileNotFoundError`: copia la plantilla una
vez desde el clon del motor (`personajes/_plantilla`) a tu carpeta, o corre el `nuevo`
apuntando `--personajes` a la carpeta `personajes/` del motor y mueve el paquete creado a la
tuya.

Con el paquete válido, el alta crea su base y lo registra:

```bash
vtshow personaje alta <slug>
```

**Comprobar:** `vtshow validar` dice «es un paquete válido» y el alta crea
`datos/personajes/<slug>/nucleo.db`. Ojo: sin `VTSHOW_PERSONAJES` (ni `VTSHOW_PERSONAJES_HOST`
en el NAS) el motor arranca con el personaje de ejemplo de este repo, no con el real; `setup`
lo avisa.

## Paso 5. Los tokens y la voz

Un token por cliente, **siempre con su `--personaje` explícito** (sin él, el token vale para
todos los personajes):

```bash
vtshow token nuevo --cliente muse --personaje <slug>        # el puente del manager (paso 8)
vtshow token nuevo --cliente cocina --personaje <slug>      # la cocina de la PC (paso 10)
vtshow token nuevo --cliente cerebro --personaje <slug>     # solo si habrá Cerebro (paso 6)
vtshow token nuevo --cliente conductor --personaje <slug>   # el Conductor del pod (paso 12)
vtshow token nuevo --cliente ingesta --personaje <slug>     # la ingesta de Twitch (paso 9)
```

Cada valor se guarda donde dice la tabla del paso 2, en el momento: el de la cocina va a la PC
como variable, los de cerebro e ingesta a `despliegue/.env`, el del Conductor a su archivo, el
de muse al gestor de secretos. Esto es la prueba en local: en el NAS los tokens se crean dentro
del contenedor (paso 7), para que sus huellas queden en el `tokens.yaml` de los datos del NAS
y no en un `./datos` local que el Núcleo del NAS nunca lee.

La voz real necesita dos cosas, y ffmpeg instalado en la máquina que corre el Núcleo (la imagen
de Docker ya lo trae): la key en `datos/secretos/elevenlabs.yaml`…

```yaml
api_key: <la key de ElevenLabs>
```

…y el id de la voz en `datos/secretos/<slug>.yaml`, bajo la clave que nombra `voz.secreto_voz_id`
de `personaje.yaml` (la plantilla trae `elevenlabs_voz_id` como valor de esa clave; no es un
valor por defecto del motor: si el paquete del personaje nombra otra clave, manda esa):

```yaml
elevenlabs_voz_id: <el id de la voz>
terminos_protegidos:
  - <cada nombre real que el filtro de salida debe bloquear>
```

**Comprobar:** `vtshow setup` ya no marca ✗ de tokens ni de secretos, y
`vtshow voz estado --personaje <slug>` dice «voz REAL (ElevenLabs)». Di siempre el
`--personaje`: sin él, `voz estado` mira el personaje por defecto y puede reportar la voz de
pruebas aunque el tuyo esté completo. Sin key o sin id suena la voz local de pruebas y el
sistema sigue: se puede terminar toda la instalación así y poner la voz al final.

## Paso 6. El Cerebro (opcional, se puede saltar)

La key se pega en la terminal de la máquina donde corre el Núcleo (no se ve al escribir) y
queda en su archivo, con modo 0600:

```bash
vtshow cerebro llave                        # OpenAI → datos/secretos/openai.yaml
vtshow cerebro llave --proveedor meta       # Meta → datos/secretos/meta.yaml
```

El token del cliente `cerebro` (paso 5) va en `despliegue/.env` como `VTSHOW_TOKEN_CEREBRO`,
junto con `VTSHOW_PERSONAJE=<slug>`. Cuál de los dos LLM trabaja lo dice `perfil:` en
`personajes/<slug>/cerebro.yaml`, no el compose.

**Arrancarlo (en el NAS, tras el paso 7):** el Cerebro no arranca con el `up` normal; es un
servicio más detrás de un perfil, y cada perfil monta **solo** la llave de su proveedor:

```bash
docker compose -f despliegue/compose.yaml --env-file despliegue/.env --profile cerebro up -d       # perfil: gpt (OpenAI)
docker compose -f despliegue/compose.yaml --env-file despliegue/.env --profile cerebro-meta up -d  # perfil: ember (Meta)
```

El perfil que levantes tiene que coincidir con `perfil:` de `personajes/<slug>/cerebro.yaml`
(`gpt` → `--profile cerebro`, `ember` → `--profile cerebro-meta`): si arrancas el que no
coincide, el servicio sale con un mensaje que dice qué llave falta y no llama a nadie. Arranca
solo uno de los dos.

**Comprobar:** `vtshow setup` dice la key «con la forma de OpenAI (`sk-...`)» o «de Meta
(`LLM_...`)», y `vtshow cerebro probar --personaje <slug>` hace una llamada de verdad (cuesta
centavos) y deja su fila en el libro del gasto. Sin key el Cerebro no arranca y el show sigue
con las frases de respaldo: nada más de la instalación depende de este paso.

## Paso 7. El Núcleo en el NAS

El detalle completo (puertos, salud de cada servicio, rotación de tokens, respaldos y cómo
restaurar) está en [`despliegue-nas.md`](despliegue-nas.md); el resumen:

El paso 1 no instala vtshow en el host del NAS: ahí el motor solo existe dentro de la imagen
de Docker. Por eso el alta, los tokens, la llave del Cerebro y `setup` **no** se corren en el
host ni se copian desde una instalación local: se corren dentro del contenedor, con
`docker compose -f despliegue/compose.yaml exec nucleo vtshow …` (o `run --rm -it nucleo
vtshow …` para lo interactivo, como `cerebro llave`). Así las huellas de los tokens quedan en
el `tokens.yaml` que el Núcleo del NAS sí lee — el de `$VTSHOW_DATOS_HOST/secretos/` — y no en
un `./datos` local: copiar solo los valores de los tokens a `.env` no basta, porque sin sus
huellas en ese `tokens.yaml` todos los clientes dan 401.

1. Datasets nuevos y propios: `<pool>/vtshow-v2/datos` y `<pool>/vtshow-v2/respaldos`.
2. Clona este repo en el NAS y el del personaje junto a él.
3. `cp despliegue/.env.ejemplo despliegue/.env` y rellena las rutas: `VTSHOW_DATOS_HOST`,
   `VTSHOW_RESPALDOS_HOST` y `VTSHOW_PERSONAJES_HOST` (la carpeta `personajes/` del repo del
   personaje). Los tokens van después, en el punto 6.
4. Antes de levantar: `ss -ltn | grep -E ':(8770|8781)\b'` debe salir vacío.
5. Levanta: `docker compose -f despliegue/compose.yaml --env-file despliegue/.env up -d --build`
   (sin perfiles: quedan `nucleo`, `mcp` y `respaldo`).
6. Dentro del contenedor, los pasos 4 a 6 contra los datos del NAS:

   ```bash
   docker compose -f despliegue/compose.yaml exec nucleo vtshow setup --arreglar
   docker compose -f despliegue/compose.yaml exec nucleo vtshow personaje alta <slug>
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente muse --personaje <slug>
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente cocina --personaje <slug>
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente cerebro --personaje <slug>   # solo si habrá Cerebro
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente conductor --personaje <slug>
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente ingesta --personaje <slug>
   docker compose -f despliegue/compose.yaml run --rm -it nucleo vtshow cerebro llave   # solo si habrá Cerebro; --proveedor meta si es Meta
   ```

   Cada valor que se muestra se reparte en el momento, como dice el paso 5 (cocina a la PC,
   cerebro e ingesta a `despliegue/.env` como `VTSHOW_TOKEN_CEREBRO` / `VTSHOW_TOKEN_INGESTA`,
   junto con `VTSHOW_PERSONAJE=<slug>`; Conductor a su archivo en la PC; muse al gestor de
   secretos). Los YAML de la voz del paso 5 (`elevenlabs.yaml` y `<slug>.yaml`) y el de Twitch
   del paso 9 (`twitch.yaml`) se escriben directamente en `$VTSHOW_DATOS_HOST/secretos/`, que
   es la carpeta `datos/secretos/` que el contenedor ve montada. **Después de escribir cada
   uno de esos archivos desde el host, déjale el dueño de la imagen y su 0600:**
   `chown 1000:1000 $VTSHOW_DATOS_HOST/secretos/<archivo> && chmod 600 $VTSHOW_DATOS_HOST/secretos/<archivo>`.
   Por qué: la imagen corre como uid 1000 y esa carpeta la creó el contenedor con 0700, así
   que en el host el archivo se escribe con sudo y queda de root; sin el `chown`, el Núcleo
   no puede leer la key ni el id de la voz (y suena la voz de pruebas sin avisar) y la
   ingesta no puede leer ni reescribir su `twitch.yaml`. Los secretos que crea el propio
   contenedor (`token nuevo`, `cerebro llave`) ya nacen con el dueño correcto y no
   necesitan este paso.
7. **Reinicia el Núcleo tras crear los tokens:** el Núcleo lee `tokens.yaml` al arrancar, y un
   token creado con el Núcleo ya arriba da 401 hasta reiniciarlo:
   `docker compose -f despliegue/compose.yaml restart nucleo`. Si repartiste tokens a
   `despliegue/.env`, recrea después los servicios que los leen (el Cerebro del paso 6 y la
   ingesta del paso 9) con su `up -d`.

**Comprobar:** `docker compose ps` muestra los tres servicios en `healthy`;
`curl http://127.0.0.1:8781/salud` responde `{"ok": true…}`; y
`docker compose -f despliegue/compose.yaml exec nucleo vtshow setup` no marca ningún ✗. El
servicio `respaldo` ya está copiando las bases cada hora desde este momento. (Un NAS que corra un
código anterior al #66, del 2026-12-18, muestra `respaldo` y el Cerebro como `unhealthy` por el
healthcheck HTTP de la imagen aunque ambos trabajen: así pasó en el despliegue real del
2026-12-21. Actualiza el clon y reconstruye, que desde el #66 cada uno tiene su propio
healthcheck; mientras tanto, comprueba el servicio por su efecto antes de darlo por caído.)

## Paso 8. Publicar el MCP y conectar a Muse

La API (8770) **nunca** se publica; solo el MCP (8781), y siempre detrás de su token. Lo
recomendado es reusar el cloudflared que ya corre: un hostname nuevo en ese túnel apuntando al
8781 del NAS, sin tocar los hostnames que ya existen. La alternativa es el túnel propio del
compose (`CLOUDFLARE_TUNNEL_TOKEN` en `.env` y `--profile tunel`). En los dos casos,
`VTSHOW_MCP_BIND` de `.env` tiene que coincidir con cómo llega ese cloudflared (127.0.0.1 si usa
la red del host; la IP del NAS si llega por ella): el detalle está en
[`despliegue-nas.md`](despliegue-nas.md).

El despliegue real usa una tercera vía: **la red privada (Tailscale)**. `VTSHOW_MCP_BIND` es la
IP del NAS en esa red y Muse se conecta directo a `http://<esa IP>:8781`, sin túnel. Compose
publica el MCP solo en esa IP. La API (8770) no va a ningún túnel: se publica en la interfaz de
`VTSHOW_API_BIND`, que por defecto es `0.0.0.0` a propósito (#131); cuando todo llegue por la red
privada, pon ahí también la IP del NAS en esa red. La cocina y el Conductor usan la API por esa
misma red.

**Comprobar:** `curl -i https://<host del túnel>/mcp` sin token responde **401** (no 404 ni
502). Después registra el conector en Muse con `https://<host del túnel>/mcp` y el token de
`muse` del paso 5: la comprobación de identidad es `GET /v1/yo` contra la API, que es la que
dice cliente `muse`, sus alcances y su personaje; `ver_fila` sirve solo para ver que el
conector responde, porque no muestra cliente, alcances ni personaje.

## Paso 9. La ingesta de Twitch

Con la aplicación y la cuenta del bot del paso 0, el manager escribe
`$VTSHOW_DATOS_HOST/secretos/twitch.yaml` (0600) con el `client_id` y el `client_secret` de la aplicación
y, como con los demás secretos escritos desde el host (paso 7), enseguida le deja el dueño
de la imagen: `chown 1000:1000 $VTSHOW_DATOS_HOST/secretos/twitch.yaml && chmod 600 $VTSHOW_DATOS_HOST/secretos/twitch.yaml`
(sin eso el archivo queda de root y la ingesta no puede leerlo ni reescribirlo al refrescar
el token),
el `access_token` y el `refresh_token` del OAuth del bot (scopes `user:read:chat`,
`user:write:chat` y `channel:bot`, más los dos de moderador que lista el documento) y los ids
numéricos del canal y del bot; el OAuth del canal (`canal_access_token` y
`canal_refresh_token`) es opcional: sin él el chat funciona y solo fallan subs, bits y canjes.
El formato exacto, los scopes completos y cómo se refresca el token solo están en
[`ingesta-twitch.md`](ingesta-twitch.md). El token del
cliente `ingesta` (paso 5) va en `despliegue/.env` como `VTSHOW_TOKEN_INGESTA`, junto con
`VTSHOW_PERSONAJE=<slug>`: el comando del servicio en el compose es
`--personaje "${VTSHOW_PERSONAJE:-}"`, así que sin esa variable la ingesta arranca con el
personaje vacío (no basta con haberla puesto solo para el Cerebro del paso 6).

En el NAS es el servicio `ingesta-twitch`, en su propio perfil. Antes del primer arranque hay
que crear su subdirectorio de datos, la carpeta `ingesta`, en el host con el dueño de la
imagen (uid 1000), donde `<datos>` es el valor de `VTSHOW_DATOS_HOST`:

```bash
mkdir -p <datos>/ingesta && chown 1000:1000 <datos>/ingesta
```

Su bind lleva `create_host_path: false` y, si la carpeta no existe, el servicio no arranca en
vez de que Docker la cree como root (el porqué, en el mismo documento). Se levanta con
`docker compose -f despliegue/compose.yaml --env-file despliegue/.env --profile ingesta up -d`.

**Comprobar:** el servicio queda arriba, el Núcleo registra su latido de ingesta y un mensaje
escrito en el chat del canal llega a la fila (se ve con `ver_fila` desde Muse). Si el chat se
queda mudo sin error, casi seguro es la suscripción de EventSub: el documento trae la regla de
reconexión que la cubre.

## Paso 10. La cocina en la PC

La cocina es el adaptador de este repo **envolviendo** a la cocina de canciones que ya vive en
la PC (no la reemplaza). El detalle completo está en [`cocina-pc.md`](cocina-pc.md); el resumen:

```powershell
git clone https://github.com/7r5/vtshow-engine ; cd vtshow-engine
pip install -e ".[pc]"
copy despliegue\cocina-pc.ejemplo.yaml <carpeta de la cocina>\vtshow\cocina-pc.yaml   # y ajusta las rutas
# El token del paso 5 va en un archivo (token_archivo en esa configuración), no en una variable de entorno: los comandos
# para crearlo sin que quede en el historial y dejarlo solo para tu usuario están en cocina-pc.md.
```

Dos piezas de la PC que `revisar` comprueba y conviene dejar listas antes: **Node 20 o mayor**
visible en el mismo PATH que verá la cocina programada, y **`yt-dlp-ejs` instalado junto al
yt-dlp real** que usa `cocina_completa.py` (sin eso, YouTube responde 403 al bajar).

**Si YouTube pide iniciar sesión** («Sign in to confirm you're not a bot»), ese yt-dlp necesita las cookies de un
navegador. Inicia sesión en YouTube en **Firefox** en la PC y añade a la configuración de usuario de yt-dlp
(`%APPDATA%\yt-dlp\config`) la línea `--cookies-from-browser firefox`. Con Chrome no funcionó (no deja leer sus
cookies desde otro programa). Si usas un archivo exportado con `--cookies`, escribe la ruta con diagonales normales
(`C:/…/cookies-yt.txt`): con `\` el archivo de configuración se las come y las cookies no se cargan. Las cookies son
una sesión abierta de Google: no salen de la PC.

**Comprobar:** `vtshow cocina revisar --config <carpeta de la cocina>\vtshow\cocina-pc.yaml
--buscar "Amor eterno" --artista "Rocío Dúrcal"` con todo ✓ — rutas, yt-dlp y sus desafíos JS,
el candado libre, que la API del NAS reconoce el token y qué versión elegiría de esa canción —
y `vtshow setup --cocina-config <la misma ruta>` sin ✗ de cocina. La primera canción de verdad
se cocina sin NAS, con un Núcleo efímero: `vtshow cocina probar --config <…> --titulo "Amor
eterno" --artista "Rocío Dúrcal"` (~15–20 min; al final imprime la mezcla con su SHA-256, la
letra ya en milisegundos y los avisos). Después, `vtshow cocina servir --config <…> --una-vez`
toma un trabajo real del Núcleo, y sin `--una-vez` se queda sirviendo como tarea programada al
iniciar sesión, sin ventana (el cómo, en el documento).

## Paso 11. Las escenas y el arte

El arte no va en ningún repo: vive en `datos/arte/<slug>/`. Se trae una vez por máquina que lo
muestre (la PC del pod; en local vale igual):

```bash
vtshow arte extraer <Modelo.pngRemix> --personaje <slug>                          # las capas del avatar, con su manifiesto
vtshow escenas traer --personaje <slug> --desde <carpeta de los archivos de OBS>   # los binarios de las escenas (solo lee el origen)
vtshow escenas verificar --personaje <slug>                                        # datos/ coincide con el manifiesto
```

Si el personaje declara la tipografía de su letra de karaoke (`fuente_letra` en
`escenario.yaml`), el archivo de la fuente es un binario más del arte y entra con el mismo
`traer`: ver [`escenas.md`](escenas.md).

**Comprobar:** `vtshow arte verificar --personaje <slug>` y `vtshow escenas verificar
--personaje <slug>` pasan, y `vtshow escenas servir --personaje <slug>` levanta el show en
`http://127.0.0.1:8773/` y el avatar en `http://127.0.0.1:8772/`, con la escena inicial del
personaje en pantalla.

## Paso 12. El pod en la PC

El pod dibuja el show en un contenedor y lo manda a un MediaMTX **local**: nunca transmite a
Twitch (si el destino no es local, se niega a arrancar). Pasos completos, calibración del
desfase de audio y medición en [`pod-pc.md`](pod-pc.md); el resumen:

1. Una vez: copia `despliegue/pod/wslconfig.ejemplo` a `C:\Users\<tú>\.wslconfig`, ajusta
   memoria y procesadores a tu PC y corre `wsl --shutdown`.
2. En `despliegue/pod/.env`: `VTSHOW_POD_HILOS_MAQUINA=<tus hilos lógicos>` si tu CPU no tiene
   16. Para el show de un personaje, además: `VTSHOW_PERSONAJE=<slug>`,
   `VTSHOW_PERSONAJES_HOST`, `VTSHOW_ARTE_HOST` (la `datos/arte` del paso 11) y
   `VTSHOW_CANCIONES_HOST` (la carpeta de canciones del personaje); las rutas tienen que
   existir, o Docker no arranca el pod.
3. Levanta el pod de prueba:
   `docker compose -f despliegue/pod/compose.yaml up -d --build`. Para el show, suma el segundo
   compose en **cada** comando:
   `docker compose -f despliegue/pod/compose.yaml -f despliegue/pod/compose.escenas.yaml up -d --build`.
4. Para que el pod además **conduzca** el show (tome la fila y cante), suma
   `VTSHOW_POD_CONDUCTOR=1` y `VTSHOW_API_URL=http://<el NAS en la red privada>:8770` al mismo
   `.env`, y monta el token del cliente `conductor` (paso 5) como un archivo secreto del pod:
   en el mismo `.env` pon `VTSHOW_CONDUCTOR_TOKEN_HOST=<ruta del archivo con el token>` (esa
   variable solo lleva la ruta; el token nunca va en una variable ni en la imagen) y crea tu
   `despliegue/pod/compose.token.yaml` propio, fuera del repo (el ejemplo está en el documento
   del pod). Desde ahí, **cada** comando del pod lleva los tres `-f`:

   `docker compose -f despliegue/pod/compose.yaml -f despliegue/pod/compose.escenas.yaml -f despliegue/pod/compose.token.yaml up -d --build`
5. Calibra el desfase de audio (5 min, una vez por PC) como dice el documento, y deja el número
   en `VTSHOW_POD_AUDIO_RETARDO_MS`.

**Comprobar:** `docker compose … ps` muestra el pod `healthy`; `vtshow pod salud` lo confirma;
el stream local se ve con `ffplay rtmp://127.0.0.1:1935/escena`; y con el show levantado,
`docker compose … exec pod vtshow escenas ir "EN VIVO"` cambia la escena y la página lo
confirma.

## Paso 13. El show completo

Orden de encendido el día del stream:

1. El Núcleo en el NAS (paso 7), con la ingesta si se usa (paso 9) y el Cerebro si se usa
   (paso 6).
2. La cocina sirviendo en la PC (paso 10).
3. El pod con el show en la PC (paso 12), con su Conductor si el show lo conduce el pod.
4. Muse conectado al MCP (paso 8), que es quien vigila la fila y las alarmas.

**Comprobar el conjunto:** `vtshow setup` en el NAS y `vtshow setup --cocina-config <…>` en la
PC, los dos sin ✗; `vtshow simular --slug <slug> --horas 2` termina «sin problemas» (el show
entero sobre un reloj falso, sin salir al aire); y ya en vivo, un pedido de canción en el chat
pasa por la fila, lo cocina la PC y lo canta el show.

**Transmitir a Twitch no lo hace el motor.** El pod entrega el show en un RTMP local y de ahí
lo toma el programa de transmisión del manager. Salir al aire lo autoriza el manager, siempre:
terminar esta guía no transmite nada por sí solo.

## Actualizar

La PC y el NAS van juntos: `git pull` en el NAS y el mismo `up -d --build` del paso 7 (las
migraciones corren al arrancar), y `git pull` en la PC para el adaptador de la cocina. Si la
cocina encuentra un Núcleo de una versión anterior a la suya, **se detiene** y lo dice, sin
cerrar el trabajo como fallido: actualiza el Núcleo y el trabajo se repone solo (el detalle
está en [`despliegue-nas.md`](despliegue-nas.md)).

## Si algo no arranca

Corre `vtshow setup` primero: su salida es esta misma tabla, viva. Los casos que más se
repiten:

| Síntoma | Causa probable | Arreglo |
|---|---|---|
| `setup` marca ✗ en un token («le falta(n) alcance(s)») | el token se creó antes de que su cliente pidiera ese alcance; un token no gana alcances solo | `vtshow token nuevo` para ese cliente y repartir el nuevo (paso 5) |
| El bot arranca con el personaje de ejemplo | falta `VTSHOW_PERSONAJES_HOST` (NAS) o `VTSHOW_PERSONAJES` (local) | apunta la variable a la carpeta `personajes/` del repo del personaje (paso 4) |
| El Núcleo no arranca y Compose se queja del bind de personajes | la carpeta de `VTSHOW_PERSONAJES_HOST` no existe: Compose no la crea | clona el repo del personaje en el NAS y corrige la ruta en `.env` |
| Por el túnel, `/mcp` da 404 o 502 | `VTSHOW_MCP_BIND` no coincide con cómo llega el cloudflared | ajústalo en `.env` según el paso 8 y recrea el servicio `mcp` |
| `/mcp` da 401 | falta el token o es de otro cliente | el token de `muse` del paso 5, como `Authorization: Bearer …` |
| Suena la voz de pruebas | falta la key, el id de la voz o ffmpeg | `vtshow voz estado --personaje <slug>` dice cuál de los tres |
| El Cerebro no propone líneas | sin key de su perfil, o su token es anterior al alcance `voz_precalentar` (recibe 403) | `vtshow cerebro llave` y, si aplica, un token `cerebro` nuevo |
| La cocina no toma trabajos | el candado lo tiene otra cocina, o hay una cocina viva, o el Núcleo es de otra versión | `vtshow cocina revisar` dice cuál; si es la versión, actualiza el Núcleo |
| Las bajadas de YouTube dan 403 | falta `yt-dlp-ejs` o Node junto al yt-dlp real | instálalos junto a ese yt-dlp (paso 10 y [`cocina-pc.md`](cocina-pc.md)) |
| Un puerto sale ocupado en `setup` | otro programa lo tiene (si lo tiene el propio vtshow, sale ✓ «ya en marcha») | ajusta `VTSHOW_PUERTO` / `VTSHOW_MCP_PUERTO` en `despliegue/.env` |
| El pod no arranca con las escenas | falta `VTSHOW_ARTE_HOST` o `VTSHOW_CANCIONES_HOST`, o una ruta no existe | créalas con el paso 11 y revisa `despliegue/pod/.env` |

## Cómo se validó esta guía

Seguida de verdad el 2026-12-20 en una instalación limpia (carpeta de datos nueva y personaje
creado desde la plantilla) en una máquina sin Docker: los pasos 3 a 6 quedaron comprobados
(`setup` sin ningún ✗ tras crear la carpeta, el personaje y los cinco tokens; `voz estado`
reportando la voz real con su key y su id de mentira en su sitio), el Núcleo sirvió en local
(`/v1/salud` y `/v1/yo` con y sin token), el show simulado del paso 13 terminó «sin problemas»
y `cocina revisar` reportó pieza por pieza lo que le faltaba a esa máquina. Los pasos del NAS
(7 a 9), el pod (12) y la cocina de verdad (10) no se pudieron repetir ahí — sin Docker ni la
cocina del manager — y se tomaron de sus documentos, donde consta su prueba en la máquina real
(el despliegue y la restauración, en el NAS el 2026-12-19; la medición del pod, en la PC el
2026-12-17). De los proveedores (voz y LLM) solo se comprobó la forma de las keys, nunca una
llamada pagada.

El 2026-12-21/22 (#134) se repitió la instalación local limpia sobre el `main` de ese día: los
pasos 3 a 6 y el simulado del 13 volvieron a pasar (`setup` terminó sin ningún ✗) y apareció el
tropiezo del paso 4 con la plantilla, ya anotado ahí. Los pasos del NAS se comprobaron contra el
despliegue real que corre en el NAS (no contra uno nuevo): el `.env`, los datasets, los secretos
y el `VTSHOW_MCP_BIND` coinciden con lo que la guía describe, con las diferencias anotadas en los
pasos 2, 7 y 8. El 22 se repitieron también los pasos 10 a 12 en la PC desde un clon nuevo (la descarga de la
cocina chocó con el bot-check de YouTube hasta usar las cookies de Firefox, ver el paso 10) y se desplegó la ingesta
del paso 9 en el NAS, validada con un mensaje real de Twitch que llegó al Núcleo.
