# Ingesta de YouTube

El adaptador que conecta el chat de YouTube Live con el Núcleo v2. Es un
cliente más de la API, igual que la cocina o el Cerebro: no abre la base, no
decide nada. El Núcleo valida, deduplica por (`red`, `mensaje_id`) y decide
qué se contesta. Es el espejo del adaptador de Twitch (#32): el contrato con
el Núcleo es el mismo (red `youtube`) y lo común vive en una base compartida
(`vtshow/ingesta/base.py`: registro de vistos, registro de enviados y
limitador de ritmo), sin copiar código.

    vtshow ingesta youtube --api http://nucleo:8770 --personaje <slug>

## Qué hace

- **Lee** el chat sondeando la Data API v3: `liveChatMessages.list` con el
  `pageToken` de la página anterior y el intervalo que la propia respuesta
  indica (`pollingIntervalMillis`, con un mínimo de 1 s). Cada mensaje de
  texto (`textMessageEvent`) se manda a
  `POST /v1/personajes/<slug>/eventos` como tipo `chat`, con el `id` del
  mensaje de YouTube como id estable. El `liveChatId` sale de
  `youtube.yaml` si el manager lo dejó ahí; si no, se busca la transmisión
  activa del canal con `liveBroadcasts.list` al arrancar.
- **Publica** lo que el personaje quiere escribir: toma mensajes con
  `POST …/chat/tomar` (long-poll), los manda con `liveChatMessages.insert`
  y avisa `…/chat/{id}/enviado` o `…/fallido`.

## Las reglas que cumple

- **Sin duplicados.** Las páginas de `list` se pueden solapar (el mismo
  mensaje en dos páginas) y un sondeo puede repetir lo ya leído. El
  adaptador lleva un registro de los ids ya entregados y no los reenvía; si
  algo se le escapara, el Núcleo deduplica igual por (`red`, `mensaje_id`).
  Y si el Núcleo no responde un momento, la entrega se reintenta en el
  adaptador con backoff acotado: la página ya se consumió (y ya costó
  cuota), soltar el mensaje lo perdería.
- **Salida a lo más una vez.** El id del mensaje se marca «en vuelo» y se
  guarda en disco (en el registro de enviados de la base compartida,
  `ingesta-youtube-enviados.json`, con escritura atómica) antes de llamar a
  Google, y como enviado en el mismo registro antes de avisar `enviado`. Si
  la respuesta se pierde o el adaptador se cae (o el proceso se reinicia)
  entre publicar en YouTube y avisar al Núcleo, al volver ve la marca — de
  enviado o de en vuelo — en el archivo y solo avisa: no republica.
- **El dinero y las membresías también se convierten (#98).** Llegan en
  el mismo `list` y se mandan como los eventos que el Núcleo ya conoce,
  con el mismo `mensaje_id` estable (sin duplicados):

  | `snippet.type` de YouTube | Evento del Núcleo | Qué se manda |
  |---|---|---|
  | `superChatEvent` | `donacion` | nombre, cantidad legible (`amountDisplayString`), micros y moneda; el comentario como texto registrado |
  | `superStickerEvent` | `donacion` | nombre y cantidad legible; sin texto |
  | `newSponsorEvent` | `sub` | nombre y nivel de membresía |
  | `memberMilestoneChatEvent` | `sub` | nombre, nivel, meses y el mensaje si lo trae |
  | `membershipGiftingEvent` | `sub` | quien regala y cuántas membresías (`es_regalo`, una sola alerta) |
  | `giftMembershipReceivedEvent` | ninguno (solo se cuenta) | evita una alerta por cada persona que recibe un regalo |

  La cantidad va como texto legible y en micros con su moneda; el Núcleo
  no convierte monedas. La frase de `donacion` puede usar `{cantidad}`
  (la cantidad legible). El comentario de un Super Chat queda registrado
  como interacción, pero la alerta solo dice nombre y cantidad: el texto
  no se lee en la alerta, así que un texto que el filtro de salida
  rechazaría no llega al aire y la alerta de dinero sí se da. Un tipo que
  el adaptador no conoce no tumba la ingesta: se cuenta por tipo en
  `conteo_tipos` (y en el log, sin el contenido), igual que los regalos
  recibidos; el conteo pasa por el registro de vistos, así que una página
  repetida no cuenta dos veces.
- **Lo propio no se oye, ni tras un reinicio.** El `id` que regresa
  `liveChatMessages.insert` se guarda en un registro en disco
  (`ingesta-youtube-propios.json`) en cuanto la llamada vuelve, y al leer
  se descarta por `mensaje_id`. El id **no** se borra al ver el primer
  eco: sale del registro solo cuando lo desplazan los más nuevos
  (`PROPIOS_MAX`), porque tras un reinicio el historial de `list` vuelve
  a traer el mensaje propio y tiene que seguir descartándose. Antes el
  registro era solo en memoria y por texto: tras un reinicio a media
  transmisión, lo publicado volvía como chat nuevo.
- **El eco en vuelo tampoco se oye.** Entre llamar a `insert` y anotar
  el `id` de su respuesta hay una ventana en la que el eco ya puede
  llegar por `list` (la entrada corre en otro hilo), y si la respuesta
  se pierde (`EnvioInseguro`) ese `id` nunca llega. Por eso la salida
  guarda también el **texto** del mensaje en memoria antes de llamar, y
  la entrada descarta por texto pendiente cuando el autor es el canal
  dueño (`canal_id`). La anotación se consume con el eco: un mensaje
  manual del dueño con el mismo texto, después, sí pasa.
- **El fin del chat también llega en una respuesta 200.** Además de los
  errores `liveChatEnded`/`liveChatNotFound`, si la página de `list`
  trae `offlineAt` el chat guardado se da por terminado y se rebusca la
  transmisión con la cadencia lenta.
- **Sin chat, la salida duerme.** Sin transmisión, el hilo de salida
  espera dormido (hasta que haya chat, le pidan parar o pase el intervalo
  de rebúsqueda) en vez de dar vueltas sin dormir quemando un núcleo.

## La cuota (el presupuesto)

La API de YouTube cobra por llamada, no por dinero. Costos por llamada en
unidades, de la tabla oficial de Google (calculadora de cuota de la Data
API v3, verificada el 2026-12-20):

| Llamada | Unidades |
|---|---|
| `liveChatMessages.list` | 5 |
| `liveChatMessages.insert` | 20 |
| `liveBroadcasts.list` | 1 |

El tope por defecto de un proyecto es **10 000 unidades al día** y la cuota
se reinicia a **medianoche del Pacífico** (America/Los_Angeles). Toda
llamada cuenta, también las que fallan.

- El adaptador lleva su propio libro (`PresupuestoCuota`, en
  `ingesta-youtube-cuota.json`, con escritura atómica): separado del libro
  del Cerebro, que cuenta dinero del LLM en el Núcleo — no se mezclan los
  libros. El libro sobrevive a los reinicios y rueda solo al cambiar el día
  del Pacífico.
- **Al 80 % del día** levanta una alarma `aviso` en el Núcleo y **al llegar
  al tope** una `critica` (por `POST …/ingesta/alarmas`, con clave por día:
  una sola de cada una por día, sin duplicar).
- **Sin cuota, la ingesta no se cae: lee más lento.** El sondeo multiplica
  su intervalo (×4, hasta 60 s) y la salida avisa `fallido` sin llamar a
  Google, para que el Núcleo reintente con su lease. Al rodar el día, el
  libro se reinicia y todo vuelve a su ritmo.
- Si Google responde `quotaExceeded` aunque el libro local no hubiera
  llegado al tope, manda el número de Google: el libro se marca agotado y
  salta la alarma crítica igual.

Con el sondeo típico de 2 s, leer el chat cuesta unas 2 500 unidades por
hora solo de `list`: la cuota por defecto alcanza para un stream largo,
pero no para sondear en vacío todo el día — por eso el servicio solo corre
con stream (o ensayo) en marcha.

## Identidad: en YouTube todo va por `channelId`

En YouTube el `usuario` de un evento es el **`channelId`** del autor
(`UC…`), no su nombre visible: el nombre se lo puede poner cualquiera.

- **`manager.yaml` → `usuarios.youtube` lleva el `channelId` (`UC…`), no
  el nombre.** Si ahí va el nombre visible, el manager deja de reconocerse
  sin ningún aviso: nadie le da el rol por llamarse como él, porque un
  impostor podría ponerse el mismo nombre.
- **`limites.yaml` → `ignorar_usuarios`:** para YouTube, una entrada
  filtra si es el `channelId` del bot/cuenta a ignorar. Además, y **solo
  para ignorar**, el Núcleo compara también contra el nombre visible
  (ignorar por nombre no da privilegios a nadie), así que las entradas
  clásicas por nombre (`nightbot`, `streamelements`, …) sí filtran el
  chat de YouTube cuyo autor se llame así.

## Credenciales (las pone el manager)

Dos secretos distintos, ninguno va al chat, a un issue ni al repo:

1. **El token del Núcleo** (cliente `ingesta`, alcances `eventos` y
   `chat`): el mismo de la ingesta de Twitch. Se muestra una sola vez; en
   el NAS va en `VTSHOW_TOKEN_INGESTA` de `despliegue/.env` (o se pasa con
   `--token-archivo`).
2. **Las credenciales de YouTube**, en `datos/secretos/youtube.yaml` (modo
   0600). El manager crea un cliente OAuth en Google Cloud (con la Data API
   v3 habilitada) y autoriza el canal con el scope
   `https://www.googleapis.com/auth/youtube.force-ssl` (lee y escribe el
   chat en vivo), del que salen `access_token` y `refresh_token`.

   ```yaml
   client_id: <id del cliente OAuth>
client_secret: <redacted>
access_token: <redacted>
refresh_token: <redacted>
   canal_id: <id del canal>
   live_chat_id: <opcional: el chat en vivo; si falta, se busca la transmisión activa>
   ```

Al vencer el `access_token`, el adaptador lo refresca solo contra
`https://oauth2.googleapis.com/token` y **guarda el token nuevo en el mismo
archivo**. Google no rota el `refresh_token` al refrescar: se conserva el
mismo. Ningún valor se imprime en logs, alarmas ni errores; los errores que
salen del adaptador pasan por un filtro que tacha cualquier secreto
conocido.

## Cómo se prueba

Contra un YouTube de mentira (un `httpx.MockTransport` con páginas
guionadas en `pruebas/test_ingesta_youtube.py`): paginación con
`pageToken`, intervalo que indica la respuesta, solape sin duplicados,
salida a lo más una vez, libro de cuota con aviso al 80 % y tope con modo
lento, `quotaExceeded` de Google y refresco de token sin filtrar secretos.
Las mutaciones de esas reglas están en
`pruebas/test_ingesta_youtube_mutaciones.py` (`pytest -m mutacion`).

    pytest pruebas/test_ingesta_youtube.py pruebas/test_chat.py pruebas/test_api.py -q
    pytest -m mutacion pruebas/test_ingesta_youtube_mutaciones.py

La prueba real (la cuenta de YouTube del manager y su cuota) es otra cosa:
se hace con el manager presente y se anota en el issue #34.
