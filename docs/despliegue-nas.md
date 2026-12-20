# Desplegar vtshow v2 en el NAS, junto al sistema actual

vtshow v2 corre como un proyecto de Compose aparte (`vtshow-v2`): no toca los
contenedores, redes ni datasets del sistema actual (7r5/vtshow).

## Puertos (sin choques)

| Servicio | Puerto en el NAS | Nota |
|---|---|---|
| `nucleo` (API) | 8770 (`VTSHOW_PUERTO`) | solo tailnet/LAN, nunca por el túnel. Si el sistema actual ya usa 8770, cambia el valor |
| `mcp` | 127.0.0.1:8781 (`VTSHOW_MCP_PUERTO`) | solo local al NAS; el túnel llega aquí. **8771 es del Cerebro actual y no se usa** |

Antes de levantar: `ss -ltn | grep -E ':(8770|8781)\b'` debe salir vacío.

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
   `docs/decisiones.md` («Sin verificar contra la API real»).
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

Alternativa (túnel propio): pon `CLOUDFLARE_TUNNEL_TOKEN` en `.env` y agrega `--profile tunel` al `up`; ahí el servicio es `http://mcp:8771`.

## Respaldos

El servicio `respaldo` copia todas las bases con la API de respaldo de SQLite cada 60 min (`--cada-min 60`) y conserva las 72 más recientes de cada una, en `VTSHOW_RESPALDOS_HOST` (`<respaldos>/anfitrion/` y `<respaldos>/<slug>/`). Al 2026-12-19 ese dataset vive en el mismo pool que los datos: **no hay todavía una copia fuera de ese pool**; si el pool se pierde, se pierden datos y respaldos juntos.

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
