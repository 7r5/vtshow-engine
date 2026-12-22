# Desplegar vtshow v2 en el NAS, junto al sistema actual

vtshow v2 corre como un proyecto de Compose aparte (`vtshow-v2`): no toca los
contenedores, redes ni datasets del sistema actual (7r5/vtshow).

## Puertos (sin choques)

| Servicio | Puerto en el NAS | Nota |
|---|---|---|
| `nucleo` (API) | 8770 (`VTSHOW_PUERTO`) en la interfaz de `VTSHOW_API_BIND` (por defecto `0.0.0.0`) | solo tailnet/LAN, nunca por el túnel. Si el sistema actual ya usa 8770, cambia el valor. Qué interfaz usar, abajo en «La interfaz de la API» |
| `mcp` | 8781 (`VTSHOW_MCP_PUERTO`) en la interfaz de `VTSHOW_MCP_BIND` (por defecto 127.0.0.1) | el túnel llega aquí; qué interfaz usar, abajo en «Túnel». **8771 es del Cerebro actual y no se usa** |

Antes de levantar: `ss -ltn | grep -E ':(8770|8781)\b'` debe salir vacío.

### La interfaz de la API

La API (8770) exige token en todas sus rutas salvo `/v1/salud`, que solo contesta `{"ok": true, "version": …}` (la usa el
healthcheck de Docker; no lista personajes). `/docs`, `/redoc` y `/openapi.json` están apagados: solo existen si arrancas
con `vtshow servir --docs` o con `VTSHOW_API_DOCS=1` (para desarrollo; nunca en el NAS). Una prueba
(`pruebas/test_api_rutas_sin_token.py`) pide cada ruta sin token y falla si alguna distinta de `/v1/salud` contesta 200.

`VTSHOW_API_BIND` (en `despliegue/.env`) elige la interfaz donde Docker publica el puerto, igual que `VTSHOW_MCP_BIND` con el MCP.
Su valor por defecto es `0.0.0.0` (todas las interfaces IPv4) **a propósito**: es lo que el NAS hacía antes de #131 y cambiarlo
solo cortaría a quien hoy llega por la LAN. Cuando quieras cerrarla a la tailnet, pon en `VTSHOW_API_BIND` la IP del NAS en la
tailnet (la que empieza por `100.`), recrea solo el servicio `nucleo` (`docker compose up -d nucleo`) y comprueba que el pod, el
Conductor, la cocina y la ingesta siguen llegando por esa IP. Como con el MCP, esa IP tiene que ser fija o estar reservada: si cambia,
el contenedor no arranca.

## Salud de los servicios (`docker compose ps`)

La imagen trae un healthcheck que mira el API en el 8770, y solo el `nucleo` escucha ahí. Cada servicio
declara el suyo según lo que de verdad hace, para que un `unhealthy` siempre signifique algo:

| Servicio | Su healthcheck mira |
|---|---|
| `nucleo` | el de la imagen: el API en el 8770 |
| `mcp` | su `/salud` en el 8771 |
| `respaldo` | la edad del respaldo más reciente en `/respaldos`: con `--cada-min 60`, más de 2 h sin uno nuevo es fallo (el tope es el doble del intervalo) |
| `cerebro` / `cerebro-meta` | la edad de su latido (`/tmp/vtshow-cerebro-latido`, que su bucle toca al completar cada ciclo; más de 5 min sin tocarlo es fallo): un Cerebro colgado o que perdió el Núcleo deja de tocarlo. No escuchan en ningún puerto |

Ojo con `respaldo`: su healthcheck pasa con que **un** respaldo esté fresco, cualquiera
(el del anfitrión o el de un personaje). Si el respaldo de un personaje se detuviera pero
los demás siguieran, el servicio saldría `healthy` igual; por ahora se acepta así y queda
anotado aquí, que es donde se mira.

Tras levantar, `docker compose ps` debe mostrar `nucleo`, `mcp` y `respaldo` en `healthy`. Una prueba
(`pruebas/test_despliegue_nas.py`) falla si un servicio con la imagen del Núcleo que no sirve el API
hereda el healthcheck del 8770.

## Monitoreo con Uptime Kuma (issue #48)

Además de los healthchecks de Docker, el manager tiene una instancia de **Uptime Kuma** en el mismo NAS
(app de TrueNAS, puerto `31050`) con un monitor por componente de vtshow. Lo montó Muse el 2026-12-22
con el go del manager, con un respaldo previo de la BD de Kuma en el NAS.

| Monitor en Kuma | Tipo | Qué mira | Intervalo |
|---|---|---|---|
| `vtshow Nucleo` | HTTP | `GET http://<IP-del-NAS>:8770/v1/salud` (la LAN del NAS) | 60 s, 2 reintentos |
| `vtshow MCP` | HTTP | `GET http://<IP-tailnet-del-NAS>:8781/salud` (solo escucha en la IP tailnet: `VTSHOW_MCP_BIND`) | 60 s, 2 reintentos |
| `vtshow Cerebro (<slug>)` | push | clave `<slug>/cerebro` | 120 s |
| `vtshow Ingesta (<slug>)` | push | clave `<slug>/ingesta` | 120 s |
| `vtshow Conductor (<slug>)` | push | clave `<slug>/conductor` | 120 s |
| `vtshow Cocina` | push | clave `anfitrion/cocina` | 120 s |

Ojo con las direcciones: el `127.0.0.1` del issue no sirve desde el contenedor de Kuma; se usan la IP de
la LAN para el Núcleo y la de la tailnet para el MCP, verificadas desde dentro del contenedor de Kuma
antes de dar los monitores por buenos.

Los monitores push reciben los latidos que el propio Núcleo reenvía (`vtshow/nucleo/salud.py`,
`KumaPush`): cada `Salud.latido` busca su URL en `datos/secretos/kuma.yaml`
(`urls: {"<prefijo>/<componente>": <URL>}`; la URL es **secreta**: nunca va al repo ni a la bitácora).
El prefijo es el slug del personaje (`<slug>/cerebro`, `<slug>/ingesta`, `<slug>/conductor`), salvo la
cocina, que late por la Salud del anfitrión (`anfitrion/cocina`). En este despliegue `kuma.yaml` trae además
`<slug>/cocina` con la misma URL, que hoy ningún latido usa. El archivo vive en el dataset de datos
(`<datos>/secretos/kuma.yaml`, permisos `0600`, dueño uid 1000) y el Núcleo lo lee **al arrancar**:
tras crearlo o cambiarlo hay que reiniciar el servicio `nucleo`.

La salud push es **por actividad**, igual que la del Núcleo, pero no todos los componentes laten igual. La cocina
solo late cuando toma, cocina o cierra un trabajo: en rojo sin canciones por hacer es lo normal. El Conductor late
mientras corre y sondea la fila, haya sesión o no: en rojo significa que no está corriendo o no llega al Núcleo. La
ingesta de Twitch late mientras su conexión está viva y suscrita (los keepalive de Twitch cuentan), también fuera de
stream. El Cerebro late en cada ciclo («vigilando»), así que debe estar en verde siempre que el servicio
`cerebro-meta` esté arriba.

**Qué avisa y a dónde:** Kuma pinta el monitor en rojo en su panel (y en la página de estado `homarr`,
grupo «Servicios», la misma que alimenta el widget de Homarr del manager) y el Núcleo levanta además su
propia alarma `sin-latido-<componente>` cuando su Programador revisa la salud en vivo, visible en el
panel y para Muse con `ver_alarmas` del MCP. Kuma no tiene canales de notificación configurados
(correo/webhook): el aviso es el panel + las alarmas del Núcleo.

**Prueba hecha el 2026-12-22:** con los monitores creados, los dos HTTP quedaron en verde al primer
chequeo (200 OK) y, tras reiniciar `nucleo` para que leyera `kuma.yaml`, llegaron los pushes del
Cerebro («vigilando») y del Conductor («sondeando la fila»): sus monitores se pusieron en verde.
Parando cada servicio con `docker compose stop` y volviéndolo a levantar:

| Servicio parado | Monitor en rojo | De vuelta en verde |
|---|---|---|
| `mcp` (16:46) | `vtshow MCP` en rojo a los ~2,5 min (`ECONNREFUSED`) | sí, al primer chequeo tras `start` |
| `cerebro-meta` (16:50) | `vtshow Cerebro (<slug>)` en rojo a los ~2,6 min (sin latido en la ventana) | sí, con el primer «vigilando» tras `start` |
| `nucleo` (16:55) | `vtshow Nucleo` en rojo a los ~1,2 min (`ECONNREFUSED`); los push del Cerebro y el Conductor quedaron «pendientes» porque reenvía el propio Núcleo | sí, todos al volver |

Al parar el `nucleo`, su vigía de la fila devolvió la tarea en curso a la fila («conductor dejó de
latir; la tarea vuelve a la fila», visible en `ver_alarmas`): es la recuperación por lease del
Conductor, que siguió sondeando y en verde al volver el Núcleo. Las alarmas `sin-latido-*` del propio
Núcleo solo se levantan cuando el Programador revisa la salud **en vivo** (con sesión activa); sin
sesión, el aviso de una caída es el monitor en rojo de Kuma — la de `sin-latido-ingesta` que ya existe
en `ver_alarmas` es de ese mecanismo. Al cierre de la prueba la ingesta y la cocina quedaron en rojo:
la ingesta v2 todavía no estaba desplegada (se arrancó después, el mismo día) y la cocina no tenía trabajos; su monitor
se pondrá en verde con el primero, por el mismo `KumaPush` ya probado con el Cerebro y el Conductor.

## Los personajes viven aparte

Este repo solo trae la plantilla y un personaje de ejemplo (`pixela`). Los personajes reales (Biblia, recetas, límites,
arte) viven en su propio repo privado (p. ej. `vtshow-<nombre>`, con `personajes/<slug>/` adentro). El motor los busca en
`VTSHOW_PERSONAJES` (o `--personajes <ruta>`); en Docker se monta esa carpeta, de solo lectura, sobre `/app/personajes`.

| Dónde | Cómo |
|---|---|
| NAS (Docker) | clona el repo del personaje junto a este (p. ej. `/mnt/POOL/vtshow-v2/mi-personaje`) y pon en `despliegue/.env`: `VTSHOW_PERSONAJES_HOST=/mnt/POOL/vtshow-v2/mi-personaje/personajes` |
| PC (sin contenedor) | `VTSHOW_PERSONAJES=<ruta del clon>\personajes` (o `--personajes`); los datos (`datos/arte/<slug>/`, secretos) siguen en `VTSHOW_DATOS`, fuera de cualquier repo |

**Sin esa variable el motor arranca con el personaje de ejemplo, no con el real**: si el bot sale sin su personaje,
revisa `VTSHOW_PERSONAJES_HOST` antes que nada. Para actualizar al personaje: `git pull` en su repo y
`docker compose ... restart nucleo` (lee los paquetes al arrancar).

## Pasos

1. **Datasets nuevos** (propios, no los del sistema actual): `<pool>/vtshow-v2/datos` y `<pool>/vtshow-v2/respaldos`.
2. **Código**: clona `7r5/vtshow-engine` en el NAS y `cp despliegue/.env.ejemplo despliegue/.env`; pon las dos rutas (y los puertos si hace falta)
   y `VTSHOW_PERSONAJES_HOST` con la carpeta `personajes/` del repo de tu personaje (ver arriba).
3. **Levantar**: `docker compose -f despliegue/compose.yaml --env-file despliegue/.env up -d --build` (sin `--profile tunel`: solo `nucleo`, `mcp` y `respaldo`).
4. **Alta y token** (el token se muestra una sola vez; guárdalo en tu gestor de secretos, nunca en el chat ni el repo):
   ```bash
   docker compose -f despliegue/compose.yaml exec nucleo vtshow personaje alta <slug>
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente muse --personaje <slug>
   docker compose -f despliegue/compose.yaml restart nucleo   # lee tokens.yaml al arrancar
   ```
   Para **rotar** un token no se edita `tokens.yaml` a mano. `revocar` quita **todos** los tokens de ese cliente para ese
   personaje, también uno nuevo si ya lo creaste: por eso se revoca primero el viejo y luego se crea el nuevo. El Núcleo
   lee el archivo al arrancar, así que el reinicio aplica los dos cambios a la vez:
   ```bash
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token listar   # cliente, personaje, alcances y fecha; nunca el hash completo
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token revocar --cliente cocina --personaje <slug>
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente cocina --personaje <slug>   # el token nuevo, para repartirlo
   docker compose -f despliegue/compose.yaml restart nucleo
   ```
5. **Probar en local**: `curl http://127.0.0.1:8781/salud` → `{"ok": true…}`; sin token, `/mcp` responde 401.
6. **Publicar** con tu cloudflared actual (recomendado, ver abajo).
7. **Probar por fuera**: `curl -i https://<host>/mcp` debe dar 401 (no 404 ni 502). Luego registra el conector en Muse con `https://<host>/mcp` y el token.

## Revisar la instalación: `vtshow setup`

Antes de levantar (y cuando algo no arranca), un solo comando recorre la instalación y dice qué está bien
y qué falta, sin imprimir nunca un secreto (de cada key solo mira la forma: que empiece como la de su proveedor):

```bash
vtshow setup                                # ✓ / ✗ / avisos, con cómo arreglar cada ✗; sale con error si algo bloquea
vtshow setup --arreglar                     # solo lo seguro, con confirmación: crear datos/ y datos/secretos/ y poner 0600 en los secretos
vtshow setup --cocina-config cocina-pc.yaml # en la PC, también revisa que exista la configuración de la cocina
```

Revisa: la carpeta de datos y los permisos 0600 de `secretos/*`, que haya tokens guardados,
`VTSHOW_PERSONAJES_HOST` apuntando a una carpeta que existe con paquetes (sin la variable avisa de que
arrancaría el personaje de ejemplo), la key del Cerebro y la de la voz, ffmpeg y Chromium, Docker y el
pod, y que los puertos 8770, 8781, 8772 y 8773 estén libres. Funciona igual en la PC (Windows, sin
contenedor: lo que no aplica sale como aviso, no como bloqueo) y en el NAS.

## Actualizar el Núcleo: la PC y el NAS van juntos

Para actualizar: `git pull` en el NAS y el mismo `up -d --build` del paso 3 (las migraciones de las bases corren al
arrancar). El adaptador de la cocina (PC) y el Núcleo (NAS) se actualizan a la par. El Núcleo anterior al adaptador
(antes del PR 4, 2026-12-16 17:27 hora de México) contestaba `cocina/tomar` con la fila cruda, **sin los datos de la
canción**; el adaptador de hoy lo reconoce, **se detiene** con «el Núcleo es de una versión anterior…» y deja el trabajo
tomado sin cerrarlo, así que ningún pedido queda fallido. (Con el adaptador anterior, cada trabajo se cerraba como
fallido en un segundo: el 2026-12-16 se perdieron así 14 pedidos.)

**Reponer lo que quedó tomado** (el adaptador se detuvo): actualiza el Núcleo. El trabajo vence solo y queda `atorada`
(alarma crítica); en Muse, `destrabar_cocina` con `reintentar` lo regresa a la fila y la cocina lo toma.

**Reponer lo que ya se cerró como fallido** (canción `fallida`, pedido todavía «en_produccion»): pide cada una otra vez
con `pedir_cancion` (el mismo título, artista y link si lo había). Las filas viejas quedan sin uso; lo único visible es
que salen como «seguía en la cocina» en el resumen del próximo cierre de stream.

## El Cerebro: OpenAI o Meta (opcional, después de probar el resto)

No arranca con el `up` normal: cada uno lleva su propio perfil de compose, y sin key no hace nada (el show sigue con las
frases de respaldo). No publica puertos: solo habla con el `nucleo` y con su proveedor. Los topes de gasto viven en
`personajes/<slug>/cerebro.yaml` y son los mismos para los dos. **Cuál LLM se usa lo dice `perfil:` en ese archivo**
(`gpt` = OpenAI, `ember` = Meta Muse Ember); el compose solo decide qué key se monta. Arranca uno solo.

1. **La key**, sin pasar por el chat ni por el repo ni por variables de entorno. Se pega en la terminal del NAS (no se ve al escribir)
   y queda en `<datos>/secretos/openai.yaml` o `meta.yaml` con modo 0600:
   ```bash
   docker compose -f despliegue/compose.yaml run --rm -it nucleo vtshow cerebro llave                      # OpenAI
   docker compose -f despliegue/compose.yaml run --rm -it nucleo vtshow cerebro llave --proveedor meta    # Meta
   ```
   La de Meta se crea en dev.meta.ai → API keys (se muestra una sola vez; empieza con `LLM_`).
2. **Su token** (alcances «cerebro» y «voz_precalentar»: solo esa ruta de la voz; se muestra una vez). Ponlo en `despliegue/.env` como `VTSHOW_TOKEN_CEREBRO`, junto con `VTSHOW_PERSONAJE`:
   ```bash
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente cerebro --personaje <slug>
   docker compose -f despliegue/compose.yaml restart nucleo
   ```
   **Si ya tenías un token del Cerebro** de antes de que existiera «voz_precalentar»: sigue sirviendo para todo lo demás, pero
   no precalienta la voz (recibe 403; el Cerebro lo dice con una alarma `info` «cerebro-voz-precalentar-permiso» y deja de
   intentar, y la voz suena igual, sintetizada al decirla). Para activarlo, crea uno nuevo con el comando de arriba,
   cámbialo en `.env` y reinicia el Cerebro (`up -d` del perfil que uses). El viejo se puede borrar de `tokens.yaml`.
3. **La prueba con la key real** (centavos; una llamada, o dos con `--completo` para ver la caché). Prueba un perfil sin
   cambiar el que está en uso, o los dos y compara:
   ```bash
   docker compose -f despliegue/compose.yaml run --rm nucleo vtshow cerebro probar --personaje <slug> --completo
   docker compose -f despliegue/compose.yaml run --rm nucleo vtshow cerebro probar --personaje <slug> --perfil ember --completo
   docker compose -f despliegue/compose.yaml run --rm nucleo vtshow cerebro probar --personaje <slug> --todos
   ```
   `probar` imprime también los nombres de los campos de uso que devolvió la API: compáralos con lo que dice
   `docs/decisiones.md` («Sin verificar contra la API real»). Con la memoria de streams ya importada, `--pregunta "¿te
   acuerdas de …?"` (se repite) manda cada pregunta como si la escribieran en el chat, con sus recuerdos, y dice cuántos
   recibió (nunca cuáles); no va con `--completo` ni `--todos`.
4. **Levantarlo**: `docker compose -f despliegue/compose.yaml --profile cerebro up -d` (perfil `gpt`) o
   `--profile cerebro-meta up -d` (perfil `ember`). El gasto del día lo ve Muse con `ver_gasto_llm`.
5. **Cambiar de uno a otro**: baja el que corre (`stop cerebro` o `stop cerebro-meta`), cambia `perfil:` en
   `cerebro.yaml`, `restart nucleo` y levanta el otro. Si arrancas el servicio que no corresponde al perfil, sale con un
   mensaje que dice qué key falta y no llama a nadie.

## Túnel: reusar tu cloudflared (recomendado)

Un hostname nuevo en el túnel que ya corre evita un segundo contenedor, un segundo token y otra cosa que vigilar.
En Cloudflare Zero Trust → Networks → Tunnels → tu túnel → *Public hostname* → agregar:
`<host nuevo>` → servicio `HTTP` → `http://<IP del NAS>:8781` (o `http://127.0.0.1:8781` si ese cloudflared usa red del host).
Muse exige HTTPS en 443 y URL fija sin redirecciones: Cloudflare lo da por defecto; no actives redirecciones en ese hostname.
No toca los hostnames que ya tienes.

**La interfaz del MCP (`VTSHOW_MCP_BIND` en `despliegue/.env`) tiene que coincidir con cómo llega tu cloudflared:**

- Si el cloudflared usa **la red del host** (corre en el propio NAS, fuera de Docker o con `--network host`): deja
  `VTSHOW_MCP_BIND=127.0.0.1` (el valor por defecto) y apunta el hostname a `http://127.0.0.1:8781`. El MCP no se
  publica en ninguna otra interfaz.
- Si el cloudflared llega **por la IP del NAS** (p. ej. corre en otro contenedor o en otra máquina): pon
  `VTSHOW_MCP_BIND=<IP del NAS>` y apunta el hostname a `http://<IP del NAS>:8781`. Sin esto, el MCP solo escucha
  en 127.0.0.1 y el túnel no lo alcanza. Esa IP tiene que ser **fija o estar reservada en el DHCP**: si la IP del
  NAS cambia, el contenedor `mcp` no arranca porque no puede hacer bind a la dirección anterior.

Con cualquiera de las dos, **el MCP siempre exige token**: sin token responde 401 (es la prueba del paso 7). Publicarlo
en la IP del NAS no lo deja abierto a la LAN sin más: quien llegue sin el token recibe 401 igual. Aun así, no uses
`0.0.0.0`: publica solo la interfaz que tu cloudflared necesita.

Alternativa (túnel propio): pon `CLOUDFLARE_TUNNEL_TOKEN` en `.env` y agrega `--profile tunel` al `up`; ahí el servicio es `http://mcp:8771`.

## Respaldos

El servicio `respaldo` copia todas las bases con la API de respaldo de SQLite cada 60 min (`--cada-min 60`) y conserva las 72 más recientes de cada una, en `VTSHOW_RESPALDOS_HOST` (`<respaldos>/anfitrion/` y `<respaldos>/<slug>/`). Al 2026-12-19 ese dataset vive en el mismo pool que los datos: **no hay todavía una copia fuera de ese pool**; si el pool se pierde, se pierden datos y respaldos juntos.

### La copia fuera del pool (issue #127)

Mientras el manager no elija el destino, **sigue sin haber copia fuera del pool**. El servicio `copia-fuera` del compose ya está listo y apagado (`profiles: ["copia-fuera"]`): copia cada 24 h el respaldo más reciente de cada base a otra carpeta, comprueba que la copia es idéntica (SHA-256) y sana (`integrity_check`), conserva 14 días (siempre quedan las 3 más nuevas) y deja en el destino `copia-fuera.json` con la fecha, los bytes y el hash de cada copia.

1. **Elige el destino** (decisión del manager): un disco externo o un equipo de la red privada, montado en el NAS. Para esto solo (sin nube) no sirve una carpeta del mismo pool. Si es una nube o un equipo ajeno, el cifrado del lado nuestro va en ese destino: `copiar-respaldos` copia el archivo tal cual y no cifra. **La nube elegida es Google Drive: ver la sección siguiente** (ahí esta carpeta es solo de paso y sí puede estar en el mismo pool).
2. En `.env`: `VTSHOW_COPIA_FUERA_HOST=<la carpeta montada>`. Debe existir y poder escribirla el uid 1000 (como `/tmp/restaurado` abajo); si no existe, el servicio falla en vez de crearla en el mismo disco.
3. `docker compose -f despliegue/compose.yaml --profile copia-fuera up -d copia-fuera`.
4. **La alarma:** la salud del servicio es la edad de la última copia **completa**; con más de 26 h (o si una base no se pudo copiar, o nunca hubo copia) queda `unhealthy`. A mano: `vtshow copiar-respaldos --revisar --destino <la carpeta de afuera>` sale con 1 y dice por qué. Para probarla, apaga el servicio un día y mira que pase a `unhealthy` (hasta entonces solo está probada con relojes falsos).
5. **Restaurar desde la copia** (misma receta de arriba, con la carpeta de afuera como origen): `vtshow restaurar <copia-fuera>/anfitrion/<archivo>.db /restaurado/anfitrion.db`, y lo mismo con cada `<slug>`; luego `migrar` y comparar los conteos de filas con los del origen.

### La copia en la nube: Google Drive cifrado (issue #127)

El manager eligió **Google Drive** (21 dic 2026) como la copia fuera del pool. Las bases traen datos de fans, así que se cifra de NUESTRO lado antes de subir: Google solo ve archivos con nombre y contenido ilegibles. Piezas:

- `copia-fuera` (arriba) sigue dejando el respaldo más reciente de cada base en una carpeta de paso (`VTSHOW_COPIA_FUERA_HOST`). Con la nube esa carpeta **puede estar en el mismo pool**: la copia de verdad es la de Drive.
- `copia-nube` (servicio apagado, perfil `copia-nube`) la sube cada hora **cifrada** con `rclone` (`crypt`: contenido, nombres de archivo y de carpeta) y solo con el permiso `drive.file` de Google (ve únicamente lo que ella misma sube, no el resto del Drive). Después **comprueba** lo subido con `rclone cryptcheck` y solo entonces cuenta la copia como buena; conserva 14 días (siempre las 3 más nuevas de cada base) y deja `copia-nube.json` en el volumen `nube-estado`. La imagen (`despliegue/Dockerfile.nube`) es la del Núcleo más `rclone` en versión fija, comprobado contra su SHA-256.
- **La alarma:** la salud del servicio es la edad de la última copia **verificada en la nube**; con más de 26 h, o si nunca hubo una, queda `unhealthy`. A mano: `vtshow subir-copias --revisar --copia /copia --estado /estado` (dentro del contenedor) sale con 1 y dice por qué.

**Lo que solo el manager puede hacer, en persona y una sola vez:**

1. **Dos frases largas** (la clave y la sal del cifrado, distintas, de 20 caracteres o más). `vtshow nube-configurar` puede inventarlas y mostrarlas una vez, o las escribe él dos veces. Se guardan **fuera del NAS** (gestor de contraseñas y papel): sin ellas, lo que hay en Drive no se puede abrir nunca, y si se pierden no hay cómo recuperarlas.
2. **El permiso de Google, una vez, desde su PC con navegador:** `rclone authorize "drive" "eyJzY29wZSI6ImRyaXZlLmZpbGUifQ"`, elegir la cuenta de Google donde irán las copias y aceptar el permiso. rclone imprime un código (una línea que empieza con `{`); **se pega solo en la terminal del NAS cuando `nube-configurar` lo pide**: no va en un chat, un issue ni un archivo del repo.
3. Decir **qué cuenta de Google** es.

**Pasos del NAS:**

1. En `.env`: `VTSHOW_COPIA_FUERA_HOST=<carpeta de paso>` y `VTSHOW_NUBE_CONFIG_HOST=<carpeta nueva, 0700, dueño uid 1000, fuera del repo>`. Si no existen, el servicio falla en vez de crearlas en cualquier lado.
2. Construir (primero el Núcleo, luego la imagen de la nube): `docker compose -f despliegue/compose.yaml build nucleo` y `docker compose -f despliegue/compose.yaml --profile copia-nube build copia-nube`.
3. **Configurarla (la corre el manager, en una terminal de verdad; Muse no ve las claves ni el código de Google):**

```
docker compose -f despliegue/compose.yaml --profile copia-nube run --rm --no-deps -it copia-nube vtshow nube-configurar
```

   Pide el código de Google y las dos frases, escribe `rclone.conf` (0600) en `VTSHOW_NUBE_CONFIG_HOST` y **se prueba solo**: sube un archivo de prueba, lo comprueba, confirma que su nombre en Drive NO se lee y lo borra. Si algo falla no deja la configuración a medias. `--forzar` la reemplaza.
4. Encender: `docker compose -f despliegue/compose.yaml --profile copia-fuera --profile copia-nube up -d copia-fuera copia-nube` (la nube espera a que `copia-fuera` tenga una copia sana).
5. **Probar la alarma** (hasta entonces solo está probada con relojes falsos): apagar `copia-nube` un día y ver que pasa a `unhealthy`.
6. **Restaurar desde Drive** (con las dos frases y el permiso de Google en cualquier equipo con `rclone`; `vtshow nube-configurar --config <archivo>` arma el `rclone.conf` allí): `rclone copy nube:anfitrion /tmp/desde-drive/anfitrion --include "*.db"`, y luego, como en la receta de abajo, `vtshow restaurar /tmp/desde-drive/anfitrion/<archivo>.db /restaurado/anfitrion.db`, lo mismo con cada `<slug>`, `migrar` y comparar los conteos de filas con los del origen.

### Restaurar de verdad (procedimiento probado en el NAS el 2026-12-19)

Siempre sobre una copia, nunca sobre la carpeta de datos real:

```bash
mkdir -p /tmp/restaurado/personajes/<slug>
docker compose -f despliegue/compose.yaml run --rm \
  -v /tmp/restaurado:/restaurado -v <respaldos>:/respaldos:ro nucleo sh -c \
  "vtshow restaurar /respaldos/anfitrion/<anfitrion-marca>.db /restaurado/anfitrion.db && \
   vtshow restaurar /respaldos/<slug>/<slug>-nucleo-<marca>.db /restaurado/personajes/<slug>/nucleo.db"
docker compose -f despliegue/compose.yaml run --rm \
  -v /tmp/restaurado:/restaurado nucleo vtshow --datos /restaurado migrar
```

`restaurar` verifica `integrity_check` leyendo la fuente tal cual (`immutable=1`, sin escribir nada en su carpeta), así que el montaje `:ro` de los respaldos funciona tal cual: con la apertura normal, SQLite no puede abrir un respaldo en un sistema de archivos de solo lectura. El porqué es que los respaldos están en WAL: las bases vivas corren en modo WAL y sus respaldos llevan esa marca en la cabecera, y abrir un archivo WAL —aun en solo lectura— exige crear el `-shm` junto a él, imposible en un montaje `:ro`. Por eso el origen de `restaurar` debe ser un archivo de respaldo (sin un `-wal` al lado): si lo tiene, `restaurar` se niega, porque ese `-wal` podría guardar datos que la copia perdería.

Ojo con `/tmp/restaurado`: debe poder escribirlo el uid 1000, porque la imagen corre como `USER vtshow` (uid 1000); si lo crea root en el NAS, créalo con ese dueño o el contenedor no podrá escribir la copia restaurada.

**Restaurar sobre el `/datos` real** (no sobre una copia): primero detén los servicios que tienen las bases abiertas —`docker compose -f despliegue/compose.yaml stop nucleo respaldo`— y recién entonces restaura con `--forzar` sobre cada base de `/datos` (`vtshow restaurar <respaldo> /datos/anfitrion.db --forzar`, y lo mismo con cada `personajes/<slug>/nucleo.db`). `restaurar` se niega si el destino tiene un `-wal` al lado o está bloqueado, así que si el Núcleo sigue corriendo el comando falla en vez de pisar una base viva. Al terminar, levanta los servicios otra vez con el `up -d` del paso 3.

Después se arranca un Núcleo aparte con la copia (`vtshow --datos /restaurado servir --puerto 8799 --sin-programador`, en un contenedor temporal con la carpeta de personajes montada) y se comprueba que `GET /v1/salud` responde y que los conteos de filas de cada tabla coinciden con los del respaldo de origen.

En la prueba del 2026-12-19 (respaldo de las 18:05 UTC de ese día): las dos bases restauraron con integridad ok, `migrar` las dejó al día y los conteos de las 38 tablas del personaje y las 8 del anfitrión coincidieron fila por fila con el respaldo; el Núcleo temporal respondió `{"ok": true}` en `/v1/salud` y se apagó y borró al terminar, junto con la copia restaurada.

## Revertir

`docker compose -f despliegue/compose.yaml down` quita v2 sin tocar nada del sistema actual (los datos quedan en sus datasets). Borra el hostname nuevo del túnel para quitar la publicación.
