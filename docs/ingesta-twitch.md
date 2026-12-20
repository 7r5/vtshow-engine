# Ingesta de Twitch

El adaptador que conecta el chat de Twitch con el Núcleo v2. Es un cliente
más de la API, igual que la cocina o el Cerebro: no abre la base, no decide
nada. El Núcleo valida, deduplica por (`red`, `mensaje_id`) y decide qué se
contesta.

    vtshow ingesta twitch --api http://nucleo:8770 --personaje <slug>

## Qué hace

- **Lee** el chat por **EventSub sobre WebSocket** (el protocolo oficial para
  chat nuevo; IRC queda como alternativa histórica). Al abrir la sesión pide
  la suscripción `channel.chat.message` por Helix y cada mensaje se manda a
  `POST /v1/personajes/<slug>/eventos` como tipo `chat`, con el `message_id`
  de Twitch como id estable.
- **Lee también los eventos de comunidad y dinero** (#33): en la misma
  sesión pide follows, subs (nuevas, de regalo y con mensaje), bits, raids,
  canjes de puntos y mensajes retenidos por AutoMod, y cada notificación se
  convierte al tipo del Núcleo (`follow`, `sub`, `bits`, `raid`, `canje`,
  `automod_retenido`). La tabla de tipos, versiones y scopes verificada
  contra la documentación oficial (2026-12-20) vive en
  `docs/decisiones.md`. El id de deduplicación es el id propio del evento
  cuando lo trae (canje, retenido) o el `message_id` de la metadata de
  EventSub: una reentrega no genera dos agradecimientos. El retenido por
  AutoMod queda registrado restringido en el Núcleo y nunca sale al aire.
- **Publica** lo que el personaje quiere escribir: toma mensajes con
  `POST …/chat/tomar` (long-poll), los manda por Helix
  (`POST /helix/chat/messages`) y avisa `…/chat/{id}/enviado` o `…/fallido`.

## Las reglas que cumple

- **Sin duplicados tras una reconexión.** EventSub puede reentregar mensajes
  al reconectar. Solo en la reconexión que pide Twitch (`session_reconnect`)
  las suscripciones migran solas y no se vuelve a suscribir; en cualquier
  otra conexión nueva (silencio de keepalive, socket cerrado) la sesión
  anterior muere con todo y suscripciones, y el adaptador vuelve a suscribir
  al llegar el welcome — si no, el chat se quedaría mudo sin error. El
  adaptador lleva un registro de los `mensaje_id` ya entregados y no los
  reenvía; si algo se le escapara, el Núcleo deduplica igual por (`red`,
  `mensaje_id`). Y si el Núcleo no responde un momento, la entrega se
  reintenta en el adaptador con backoff acotado: EventSub no reentrega a
  una sesión nueva lo que no se entregó.
- **Salida a lo más una vez.** El id del mensaje se marca «en vuelo» y se
  guarda en disco (en el mismo registro de enviados,
  `ingesta-twitch-enviados.json`, en el subdirectorio propio del servicio,
  con escritura atómica) antes de llamar a Helix, y como enviado en el
  mismo registro antes de avisar `enviado`. Si la respuesta de Helix se
  pierde o el adaptador se cae (o el proceso se reinicia) entre publicar
  en Twitch y avisar al Núcleo, al volver ve la marca — de enviado o de
  en vuelo — en el archivo y solo avisa: no republica.
- **Ritmo de Twitch.** A lo más 20 mensajes cada 30 s (el límite de una
  cuenta normal; si el bot es moderador, Twitch permite más, pero el tope
  seguro es este). El limitador espera lo que falte antes de cada envío.
- **Los emotes no son texto.** Un mensaje hecho solo de emotes llega al
  Núcleo con `datos.es_emote`, como espera `vtshow/nucleo/eventos.py`.
- **Los susurros no son chat.** Este adaptador no se suscribe a
  `user.whisper.message` y descarta cualquier notificación de ese tipo: un
  DM jamás llega al aire.
- **Una suscripción fallida no tumba la sesión.** Cada tipo se suscribe por
  separado; un 403, un scope faltante o un 409 se registra como fallo de ese
  tipo y los demás (chat incluido) quedan suscritos.
- **Un regalo se agradece una vez.** `channel.subscribe` con `is_gift=true`
  (uno por receptor) se descarta; el agradecimiento es el evento de regalo,
  con su `cantidad`. Y un cheer o regalo anónimo llega con la identidad fija
  «Anónimo», no con campos vacíos que revienten el Núcleo.
- **Vigilancia: latido por actividad, audiencia y jitter (#35).** El
  servicio chequea cada 10 s y late al Núcleo (`POST /latido`, componente
  `ingesta`) solo si el adaptador tuvo actividad real hace menos de 20 s:
  un welcome cuya suscripción salió bien, un keepalive o una notificación.
  Conectar NO es actividad (un socket que conecta pero cuya suscripción
  siempre falla no está trayendo chat), y una revocación de EventSub borra
  la actividad aunque el socket siga abierto. Si la conexión muere y la
  reconexión no levanta, el latido se detiene solo: el Núcleo levanta su
  alarma `sin-latido-ingesta` (umbral 90 s; el peor caso desde el último
  mensaje del WebSocket es ~110 s, menos de 2 min) y Uptime Kuma deja de
  recibir el push que el propio Núcleo reenvía al monitor
  `<slug>/ingesta` de `datos/secretos/kuma.yaml` (la URL es secreta y
  nunca se imprime). Toda reconexión —la del servicio y las internas del
  adaptador (socket cerrado, silencio de keepalive)— espera con
  retroceso exponencial (1 s → 60 s) y jitter (entre la mitad y la espera
  entera), para no golpear a Twitch todas a la vez tras una caída
  general, y la espera se reinicia tras un welcome con suscripción
  exitosa. Y cada minuto, si el canal está en vivo, el servicio reporta
  la audiencia (`Helix GET /streams` → `POST /audiencia`, red `twitch`),
  que alimenta el ritmo del chat del Núcleo; sin stream en vivo no se
  reporta nada.

## Credenciales (las pone el manager)

Dos secretos distintos, ninguno va al chat, a un issue ni al repo:

1. **El token del Núcleo** (cliente `ingesta`, alcances `eventos` y `chat`):
   `vtshow token nuevo --cliente ingesta --personaje <slug>`. Se muestra una
   sola vez; en el NAS va en `VTSHOW_TOKEN_INGESTA` de `despliegue/.env` (o se
   pasa con `--token-archivo`).
2. **Las credenciales de Twitch**, en `datos/secretos/twitch.yaml` (modo
   0600). La aplicación y la cuenta del bot las crea el manager en
   [dev.twitch.tv](https://dev.twitch.tv/console/apps): una aplicación con su
   `client_id` y `client_secret`, y **dos OAuth** (corrección de la review
   del #106: un solo token no alcanza):

   - El del **bot**, con `user:read:chat`, `user:write:chat` y `channel:bot`
     (o `moderator:manage` según el canal), más `moderator:read:followers` y
     `moderator:manage:automod`: manda el chat y, como el bot es moderador
     del canal, es el `moderator_user_id` de follows y AutoMod.
   - El del **canal**, con `channel:read:subscriptions`, `bits:read` y
     `channel:read:redemptions`: Twitch exige el token del canal para
     suscribir subs, regalos, resubs, bits y canjes. **Sin este par el
     servicio arranca igual**: esos tipos fallan por separado, quedan
     registrados en el log y el resto de la sesión (chat incluido) sigue
     viva. Proveerlo es tarea del manager; el código no inventa tokens.

   ```yaml
   client_id: <id de la aplicación>
   client_secret: <secreto de la aplicación>
   access_token: <token OAuth del bot>
   refresh_token: <token de refresco del bot>
   broadcaster_id: <id numérico del canal>
   bot_id: <id numérico de la cuenta del bot>
   canal_access_token: <token OAuth del canal>
   canal_refresh_token: <token de refresco del canal>
   ```

Al vencer el `access_token`, el adaptador lo refresca solo contra
`https://id.twitch.tv/oauth2/token` y **guarda el par nuevo en el mismo
archivo** (Twitch rota el `refresh_token`: el anterior deja de servir).
Ningún valor se imprime en logs, alarmas ni errores; los errores que salen
del adaptador pasan por un filtro que tacha cualquier secreto conocido.

## En el NAS

Servicio `ingesta-twitch` de `despliegue/compose.yaml`, en su propio perfil.
Antes de arrancarlo por primera vez hay que crear su subdirectorio en el
host con el dueño de la imagen (uid 1000): el bind de compose lleva
`create_host_path: false`, así que si la carpeta no existe el servicio no
arranca, en vez de que Docker la cree como root y el registro de enviados
falle con `PermissionError` tras cada publicación:

    mkdir -p <datos>/ingesta && chown 1000:1000 <datos>/ingesta

donde `<datos>` es la ruta de `VTSHOW_DATOS_HOST` en `despliegue/.env`.
Ya con la carpeta creada:

    docker compose -f despliegue/compose.yaml --env-file despliegue/.env --profile ingesta up -d

El archivo `twitch.yaml` se monta de lectura **y escritura** (solo ese
archivo) porque el refresco necesita guardar el par de tokens nuevo. El
resto de `datos/` **no** se monta: el servicio solo ve su propio
subdirectorio (`datos/ingesta/`, donde vive su registro de enviados), así
que la base del Núcleo y los demás secretos quedan fuera de su alcance. No
publica puertos: habla hacia afuera con Twitch y hacia adentro con la API
del Núcleo.

## Cómo se prueba

Contra un Twitch de mentira (un transporte WebSocket falso y un Helix falso
en `pruebas/test_ingesta_twitch.py`): reconexión con reentrega sin
duplicados, salida a lo más una vez, ritmo, emotes, susurros y refresco de
token sin filtrar secretos. Los eventos del #33 (conversión por tipo, tabla
de suscripciones, bits y follows agradecidos por nombre en vivo, reentrega
sin duplicar y retenido restringido) están en
`pruebas/test_ingesta_eventos.py`. Las mutaciones de esas reglas están en
`pruebas/test_ingesta_mutaciones.py` (`pytest -m mutacion`).`pruebas/test_ingesta_mutaciones.py` (`pytest -m mutacion`).

    pytest pruebas/test_ingesta_twitch.py -q
    pytest -m mutacion pruebas/test_ingesta_mutaciones.py

La prueba real (la cuenta de Twitch del manager, un stream de prueba) es
otra cosa: se hace con el manager presente y se anota en el issue #32.
