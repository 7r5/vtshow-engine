# Decisiones de implementación del hito 1

Lo que cambió o se precisó respecto al documento «Núcleo v2 de vtshow: esquema,
API y hitos 1–2», y por qué.

| Tema | Decisión | Por qué |
|---|---|---|
| Nombre del paquete | El motor vive en `vtshow/`, no en `motor/` | `motor` es el nombre de una librería conocida de PyPI; evita confusiones al instalar |
| Restricciones con nombre | Las CHECK clave tienen nombre (`linea_requiere_texto`, `cancion_lista_requiere_archivo`…) | La API responde 409 con ese nombre exacto; Muse puede explicar qué regla se rompió |
| Migración 0002 | `alarmas.clave` y `alarmas.resuelta_en` | Una falla abierta (ingesta caída) no genera una alarma nueva en cada revisión |
| Inserciones idempotentes | `ON CONFLICT (…) DO NOTHING`, nunca `INSERT OR IGNORE` | `OR IGNORE` también se traga violaciones de CHECK: una línea sin texto desaparecería en silencio |
| Voz (hito 3) | El audio se sintetizará en el NAS (Cerebro y Voz) y el pod lo recibirá listo; hoy el puerto `Voz` lo cubre un adaptador falso | La caché vive en un solo lugar y el pod queda tonto; se refleja en el diagrama |
| Saludos | Se agrupan hasta 4 nombres por saludo pendiente | Si llegan 6 personas a media canción, salen 2 saludos después de ella, no 6 |
| Subs y canciones | Una sub que llega a media canción espera a que termine | La canción retiene la voz por diseño; la prueba mide «< 2 s con la voz libre» |
| Cierre | Al llegar la hora: se cancelan líneas del chat y canciones normales pendientes; entran las canciones «al cierre», los encargos y la despedida | Una canción normal después de la despedida rompería el cierre; las no cantadas quedan en el resumen |
| Clave de canción | `cancion-<sesion>-<cancion>` | Una canción que no alcanzó el tiempo se puede encolar en la siguiente sesión |
| Frenos viejos | El preflight revoca solo los frenos puestos antes del stream y deja aviso | Evita el incidente del `stop.txt` del mediodía sin bloquear la apertura |
| Preflight | Frenos viejos, que el pod sondee la fila y el reporte del pod: página viva (`edad_ms` < 3000), escena inicial del personaje, audio del stream sobre el silencio (≤ −60 dB es silencio) y MediaMTX/FFmpeg listos (#28) | El Conductor del pod mide y reporta su estado cada ~30 s por su propio endpoint (`POST /pod`, modelo tipado `ReportePod`; el reporte vive en el latido «pod» de la salud y NO refresca el latido del Conductor, que solo lo mueve su sondeo de la fila). Tras reportar, el bucle de reporte pide la escena inicial solo si el Núcleo responde que no hay show al aire (sin sesión o con la sesión en `preflight`/`espera`): el cierre anterior la dejó en la de despedida, y un Conductor recién reiniciado no puede decidirlo con su reloj local sin pisar un stream en vivo. Los chequeos se reevalúan hasta la hora de inicio y solo abortan si a esa hora siguen fallando; la revocación de frenos viejos solo alcanza a los puestos antes de que la sesión se abriera, para no revocar el freno que el manager pone durante el preflight. Sin reporte fresco el turno no abre: un pod que transmite silencio o la escena equivocada no pasa por «sin problemas» |
| Manager en canciones | Una canción pedida por el manager se presenta «para todos» | Su alias público no se usa como destinatario |
| `reprogramar_inicio` | El `modo` se guarda en el turno y en la sesión (con `aire_desde`) y lo ejecuta el Programador: con `al_aire_en_espera` la sesión sale al aire en la escena ESPERA a la hora que el público ya esperaba y la apertura llega a la hora nueva; con `abrir_tarde` nada sale hasta la hora nueva (#27) | El resultado del comando se pierde al terminar la llamada: sin guardarlo nadie podría actuar a la hora, y el Conductor ejecuta lo que el Programador encola (la tarea «espera» con su paso de escena) |
| Respaldos | Servicio aparte en Compose que lee las bases con la API de respaldo de SQLite | Es la única excepción a «solo el Núcleo abre las bases», y solo lee |
| Ranking de fans | Cálculo portado del sistema actual (`fans-db/ranking.py`): la fórmula vive en `comunidad.yaml` del paquete (pesos y niveles), el motor solo la ejecuta, recalcula al cerrar cada sesión y el nivel se ve en `ver_persona`. Qué cuenta como comentario también vive en `comunidad.yaml` (#122, decisión del manager del 2026-12-21): solo `comentario` y `post`, el `chat` con tope por sesión, y `dm`/`whisper`/`donacion`/`sub`/`bits` fuera | La fórmula y los niveles son del personaje, no del motor: otra VTuber puede premiar otra cosa sin tocar código. En este motor una respuesta en hilo es su propia interacción (peso propio, no se suma al de comentario) y un post distinto es una URL distinta en la misma red |
| Caídas del adaptador de la cocina (#191) | `cocina servir` es un vigilante que lanza el adaptador como proceso aparte y lo vuelve a levantar; cada salida queda escrita en `estado` | Murió a media canción sin dejar error y nadie lo levantó. Un reintento dentro del mismo proceso no sirve contra una falla de bajo nivel ni contra que lo cierren desde fuera; depender de la tarea de Windows deja el arreglo fuera del repo y sin pruebas |

## La Biblia (2026-12-16)

| Tema | Decisión | Por qué |
|---|---|---|
| Dónde vive | `personajes/<slug>/biblia/`, con `biblia.yaml` que declara las capas fijas en orden de autoridad | Es dato del personaje, no del motor; otra VTuber trae la suya |
| `canon_core.md` de Pixela | Unión de las dos copias de `7r5/vtshow` (`personajes/pixela/cerebro/` y `legado/director/`), sin cambiar palabras | Cada copia tenía una regla que la otra no: los cheers y «las pruebas nunca terminan» |
| Armado por turno | Puntaje por etiquetas como el Director: hasta 2 módulos (con forzados por tipo de turno), hasta 3 ejemplos, 1 tarjeta | Corpus chico: las etiquetas son más predecibles que vectores |
| Formato de salida | El núcleo pide `{"reply", "emotion"}`; el adaptador del Cerebro (hito 5) lo traduce a `texto` y `emocion` | El núcleo no se toca; la API habla en el idioma del motor |
| Validador | Las reglas de `validar_linea` del Director están en `biblia.yaml` del personaje | Son de Pixela (p. ej. «padre» y «chido»), no del motor |
| Estilo vs. duras | Duras: fuente, filtro, formato, largo, parecido, emoción, frecuencia. Estilo: se pide regenerar una vez y al segundo intento pasa anotada | Igual que el Director («fallar suave»), pero lo duro nunca suena |
| Candado de filtros de voz | Cuenta en la base, por sesión: 12 líneas sin filtro antes de otra `cibernetica`; si llega antes se degrada a `pensando` | Antes vivía en `fx_gate.json`; ahora sobrevive reinicios sin archivo aparte |
| Transparencia técnica | `limites.yaml` solo bloquea los nombres internos del proveedor y del modelo | La Biblia §3.1 permite hablar de LLM, agentes y cómo se hacen sus canciones |
| Bits y follows | Bits = alerta TOP 0 con su cantidad; follow = alerta de prioridad 3 | «Los cheers son un evento, no un mensaje» |

## Saludo sonidero (2026-12-16)

La receta `personajes/pixela/recetas/sonidero.md` sigue lo que describió el manager:
la música entra, sube al máximo en 3 s y se queda un rato; en cada tramo baja al
70 %, Pixela habla, y al terminar la música vuelve a subir y se queda un ratito.

| Tema | Decisión | Por qué |
|---|---|---|
| Pasos nuevos | `musica`, `volumen: 70% en 1s`, `detener_musica` (migración 0004 reconstruye `pasos` con el nuevo CHECK) | Mezclar en vivo necesita controlar el volumen, y cada cambio se verifica leyendo el volumen real |
| Tramos | `repetir: tramo en tramos` con pasos de guion debajo; el comando `saludo_sonidero` hace un tramo por párrafo | «Y así»: el patrón bajar–hablar–subir se repite por cada parte del saludo |
| Voz | Los tramos van con `[voz: sonidera]` (grave con eco); el anuncio previo va con su voz normal | Lo pidió el manager el 2026-12-12 (auditoría §1.5.4) y así lo hacía el Director |
| Candado | El sonidero cuenta como línea con filtro: una voz robótica justo después se degrada | Igual que el candado del Director |
| Si algo falla | Se apaga la música y se regresa a EN VIVO, con alarma | Nunca dejar una pista colgada al aire |
| Una caída a media mezcla | La pista no vuelve a empezar y ningún tramo se repite | El Conductor pregunta al mundo real antes de repetir |

**Tiempos (regla del manager, 2026-12-16):** la pista suena sola unos 20 s a
todo volumen antes de que hable, y 3 s entre tramos. La voz de los tramos es la
sonidera aprobada (bitácora del 2026-12-12): grave al 60 % (tono 0.40), eco
0.08/0.03 y ganancia 1.9, con sus parámetros en `emociones.yaml`; el adaptador
de voz los aplica tal cual y nunca se degrada.

**Supuestos por confirmar:** la bajada al 70 % y la subida tardan 1 s cada una;
al final la música baja a 0 en 3 s; la pista se llama `sonidero-fondo.mp3`.

### Contradicciones encontradas

1. **Quién es 7r5 — resuelta (2026-12-16).** 7r5 es el manager; al aire se le dice «manager», como a los managers de las VTubers reales. Se actualizó `canon_core.md` (con fecha) y `manager.yaml`; su cuenta de Twitch se reconoce y se registra con rol `manager`.
2. **Saludar otra vez — resuelta (2026-12-16).** Se probó saludar de nuevo a quien regresa y el manager lo quitó el mismo día: un saludo por persona por stream (ver «Un saludo por persona por stream»).
3. **Interrumpir — resuelta (2026-12-16).** No se corta ninguna frase ni el canto: se espera a que termine y se dice. Si estaba cantando, al terminar hace un comentario corto de la canción y en seguida dice lo urgente («¡Gracias por la sub, Pedrito!»). Se actualizó la regla en `canon_core.md`. El paso `ceder` sigue disponible para recetas que quieran soltar la voz a media receta.

## Ritmo del chat (2026-12-16)

Lo pidió el manager: con pocos viewers, hablar más de cada cosa y responder cada
mensaje; con mucha gente, responder solo a algunos y controlarlo. Vive en
`vtshow/nucleo/ritmo.py` y los umbrales en `biblia.yaml` (`ritmo:`).

| Tema | Decisión | Por qué |
|---|---|---|
| Tres modos | **tranquilo** (≤ 3 mensajes/min y ≤ 15 espectadores), **concurrido** (≥ 10 mensajes/min, o 10+ esperando respuesta, o ≥ 40 espectadores con el chat activo), **normal** en medio | Lo que limita es la voz: unas 10–12 líneas por minuto |
| Espectadores | La ingesta los reporta (`POST /audiencia`, por red); se suma la última medición de cada red | 40 personas mirando en silencio no son un chat concurrido: solo pesan si el chat también se mueve |
| Tranquilo | El Cerebro ve todos los mensajes; puede desarrollar su última línea con `continua` (hasta 3 líneas extra; 1 en normal; 0 en concurrido) | «Hablar más de cada cosa», sin inventar temas: cada continuación desciende de un mensaje real o del tema del manager |
| Cuándo no se desarrolla | Si alguien espera respuesta, si no es la última línea o si pasaron más de 2 min | Primero se responde a la gente |
| Concurrido | El Cerebro solo ve los 5 mensajes con más puntaje (preguntas, a quien la menciona, primeros mensajes, fans S/A); lo serio, lo que se escala y el manager siempre se ven | «Responder solo a unos» con un criterio fijo y comprobable |
| Dejar ir | En concurrido, un mensaje que esperó más de 60 s queda «ignorado» (en normal, 180 s; en tranquilo, nunca). Lo serio y el manager nunca. El tiempo que esperó mientras ella cantaba no cuenta | Responder algo de hace 5 minutos confunde al chat; pero cantar no es ignorar a nadie |
| Resumen | El post-stream cuenta los mensajes sin responder | El manager ve cuánta gente se quedó sin respuesta |

## Nada de frases exactas (2026-12-16)

El manager: «no tenemos que tener frases exactas… la receta debe decir
"hacer un comentario sobre la canción que acabo de cantar"». Vive en
`vtshow/nucleo/redacciones.py`.

| Tema | Decisión | Por qué |
|---|---|---|
| Recetas | Paso nuevo `improvisar: <qué decir> [respaldo: @frase]`, con `[incluir: {nombre}]` (nombres que no pueden faltar), `[largo: 90]` («más corto») y `[voz: …]` | La receta describe, el Cerebro escribe con la personalidad de la Biblia |
| Lo que no es receta | Saludos, bits, follows, donaciones y acuses de canción toman su descripción de `biblia.yaml` (`improvisar.descripciones`) | Lo mismo para todo lo que dice; sin descripción, se usa la frase |
| Cuándo se escribe | La redacción se pide al encolar: el comentario de la canción se escribe mientras ella canta | Así casi nunca hay que esperar al LLM |
| Si no llega | Suena el respaldo de `frases.yaml` y la redacción queda «tarde». El respaldo es obligatorio | Nunca hay silencio ni una tarea atorada por el LLM |
| Espera con la voz libre | Si lo primero que va a decir es una redacción recién pedida, la fila espera hasta 2.5 s (`gracia_s`) y nada se le adelanta | Una sub con la voz libre sale en ≤ 2.5 s con palabras propias, o con el respaldo |
| Revisión | Igual que cualquier línea del Cerebro (filtro, formato, largo, que no se repita, estilo) y además que diga cada nombre de `debe_incluir` | «Gracias por la sub» sin «Pedrito» no sirve |
| Saludos que suman nombres | La redacción anterior queda obsoleta y se pide otra con todos los nombres | Nadie se queda fuera del saludo |
| Con mucha gente | Los saludos van directo con la frase (configurable) | No hacer esperar la voz en el momento con más llegadas |
| Después de usarse | Un trigger impide que una redacción usada, tarde u obsoleta cambie de texto o reviva | Lo que se dijo al aire es lo que queda registrado |
| Orden tras cantar | Comentario corto (≤ 90 caracteres) y en seguida lo urgente que llegó | Regla del manager: «sería más corto, luego ya dice "Gracias por la sub, Pedrito"» |

**Supuestos por confirmar:** 2.5 s de espera; «corto» = 90 caracteres; la
despedida tiene que decir la fecha del próximo stream tal cual.

## Un saludo por persona por stream (2026-12-16)

El manager quitó los saludos de regreso («quita los regresos»). A quien llega se
le saluda por su nombre una vez por stream, aunque cambie de red o se reinicie
todo; si vuelve a escribir «hola», es plática y lo contesta el saludo pendiente
o el Cerebro, nunca un segundo saludo. La migración 0007 quita la tabla
`regresos` y `llegadas.visto_en`.

## Mensajes al chat (2026-12-16)

El manager: «deberías poder mandar mensajes al chat, por ejemplo dices algo de
Instagram y pegas el link en el chat». El Director ya lo hacía (`_chat_send`,
`LINKS_DEL_PERSONAJE`); ahora vive en `vtshow/nucleo/chat.py` con una bandeja durable.

| Tema | Decisión | Por qué |
|---|---|---|
| Links | `personajes/pixela/chat.yaml` con los 5 del Director (Instagram, YouTube, Programa de ejemplo, Nube, linktree) y las palabras que los disparan | Son las cuentas públicas del personaje; nunca las del creador |
| Cuándo se pega | Al terminar la frase que menciona la red; el Cerebro también puede pedirlo con `enlace` | Primero lo dice, luego aparece el link |
| Candados | Un link cada 3 min y el mismo no antes de 15 (los del Director); el Cerebro ve en su contexto cuáles están libres | Para que no diga «se los dejo en el chat» si no se va a pegar |
| Recetas | Pasos `chat:` y `enlace:`; la canción avisa «🎵 Sonando…» con cómo pedir una | La voz no espera el envío: queda en la bandeja |
| Manager | Comando `mandar_al_chat` (texto o link de `chat.yaml`) | «Pon en el chat…» desde Muse |
| Seguridad | Filtro de salida en todo; solo links de `chat.yaml` (salvo el manager); en voz nunca se dicta un link; solo con el stream al aire (lo cuida la base) | Ni datos personales ni links ajenos |
| Envío | Lo hace la ingesta (tiene la conexión al chat): toma con lease, uno a la vez por red, 1.5 s entre mensajes, 3 reintentos y alarma; lo que no salió en 2 min caduca | Twitch corta a quien manda muy seguido; un link de hace 5 min ya no sirve |
| Redes | Solo Twitch por ahora (`redes: [twitch]`) | Cada mensaje en YouTube gasta cuota de su API; se activa con una línea |

## Pedidos de canción en lenguaje natural (2026-12-16)

El sistema actual ya no usa comandos: desde el 2026-12-08 «canta X» o «quisiera
escuchar X» crean el pedido (Pilates y Eres mía se perdieron en vivo antes de
eso). v2 hace lo mismo en `vtshow/nucleo/pedidos.py`.

| Tema | Decisión | Por qué |
|---|---|---|
| Comandos | No hacen falta; `!cancion X` sigue sirviendo porque el «!» se ignora | El chat pide como habla; nadie lee las reglas |
| Detección | Determinista: palabras de canto con frontera de palabra («cantes», «cántame», «te avientas», «quiero escuchar», «cover de»…) y limpieza de relleno («porfa», el nombre del personaje) | Gratis, funciona aunque el Cerebro no vea el mensaje (chat concurrido) y se prueba caso por caso |
| Lo que no es pedido | «me encanta cómo cantas», «esa canción es hermosa», «canta algo», «canta una de Juan Gabriel» siguen como plática: el Cerebro responde y pregunta cuál | Mejor preguntar que cocinar una canción que nadie pidió |
| Duplicados | Si ya va en camino: «ya está en la fila». Si ya la cantó hoy: «pídeme otra». Si está cocinada de otro día: se canta sin volver a cocinarla | Reglas del Director; la cocina es lo caro |
| Límites | 5 min entre pedidos (en silencio) y a lo más 2 pendientes por fan; el manager y el equipo sin límites | Igual que el sistema actual |
| Una sola entrada (#174) | Pedir otra vez una canción reutiliza la que hay (mismo título y artista, o mismo link si a uno le falta el título); la que falló se reintenta en la misma entrada | El 2026-12-22 una canción llegó a seis filas, con dos «listas» |
| Otro link del manager | Es otra versión: entrada nueva que, al estar lista, descarta las anteriores y se queda con sus pedidos | Regenerar no debe dejar viva la mala, ni quedarse sin ninguna si la nueva falla |
| `borrar_cancion` | Descarta todas las entradas de ese título (y artista, si se da): no se cocina lo pendiente, no suena lo que esperaba, se corta la que suena y el chat no la revive; una orden nueva del manager sí | Una borrada volvió a sonar sola por su duplicado |
| Cantar o generar (#177) | `pedir_cancion` responde qué hizo: `camino` es `cantar`, `generar` o `ya_se_genera`, con la frase en `detalle` (sin stream abierto no promete que ya suena) | El manager no tiene que saber de antemano cuál de las dos toca |
| `tocar_cancion` (#177) | Solo canta una que está «lista»; si no lo está, la rechaza diciendo por qué y no manda nada a la cocina | Para volver a poner una canción hubo que insertar el pedido a mano en la base |
| «de» en el título (#174) | El chat busca en el catálogo la frase entera y cada corte en «de»/«by»; solo una canción nueva se parte por el primero | «cántame antes de ti» buscaba «antes», de «ti», y volvía a generar la que ya estaba |
| Vetar (#174) | `borrar_cancion` de una que no está la anota como descartada; para borrar y vetar no cuenta lo que va entre paréntesis en el título | Unas filas borradas a mano dejaron sin veto a la que el manager prohibió, y «waka waka» debe vetar «Waka Waka (Esto es África)» |
| Sin aprobación | Como se decidió para v2: el pedido va directo a la cocina | El Director pedía clic del manager; v2 es automático |

## Canto (2026-12-16)

«La parte de canto es importante, arma bien todo eso.» Portado de
`canto_vivo.py` y `expresiones.py` del sistema actual, y de «Cómo generamos las
canciones de Pixela» (2026-12-16). Código: `vtshow/nucleo/canto.py`, paso
`cantar` del Conductor y `canto.yaml` del personaje.

| Tema | Decisión | Por qué |
|---|---|---|
| El plan | Al encolar la canción, el Núcleo arma el plan completo: mezcla, voz guía, letra con tiempos, caras cada 14 s, balanceo al BPM y cierre. Es determinista | Todo lo que va a pasar se puede revisar antes de que suene |
| Voz guía | Solo mueve la boca; si la escena reporta que salió al aire, la canción se corta en ese momento, sin reintento y con alarma crítica | Una guía al aire suena a dos voces encimadas |
| Adelanto de la guía | 630 ms, un solo valor global (el «−0.63 s» que 7r5 fijó a oído) | La boca abre por umbral y los ataques cruzan tarde |
| Caras por género | Ranchera: charro y texana. Corrido: texana. Cumbia, rock y metal: las suyas. Por tramos si cambia a mitad. Nunca la misma seguida | La rotación por género del sistema actual |
| Sin género | No se inventa: rotación general sin sombrero y aviso «pendiente de género». El manager lo pone con `genero_cancion` y las que aún no empiezan se vuelven a planear | Regla del sistema actual: el género nunca se inventa |
| Nunca dos veces | Si el Conductor cae a media canción, el siguiente sigue vigilando la misma; si deja de sonar o no termina a tiempo, la tarea falla sin volver a empezar | Repetir media canción es peor que cortarla |
| Fin | «Terminó» sostenido 2 s; luego se quita la letra, se apaga la guía y la cara vuelve a feliz, todo leído de vuelta | Un medio que se reinicia no cierra la canción |
| Canción cortada | Si la saltan, falla o sale la guía al aire, el avatar vuelve a la misma cara de reposo (`expresion_final` de `canto.yaml`), leída de vuelta; si no vuelve tras tres intentos, aviso (#175) | En la prueba del 2026-12-22 una canción saltada dejó la cara de canto puesta en EN VIVO |
| Evidencia | Líneas de letra mostradas, cambios de cara, desfase máximo del balanceo, guía nunca al aire, cara final | La simulación revisa cada canción con esto |
| Mientras canta | El chat se contesta por texto (`respuestas_texto`, solo con una canción sonando); lo contestado así no se repite en voz | Regla del manager (2026-12-08): no hablar encima de la canción |
| Lo que falta | Sin guía la boca sigue la mezcla; sin letra no hay karaoke; sin BPM no hay balanceo. Se canta igual, con aviso | Mejor cantar con menos que no cantar |
| La cocina entrega | Mezcla y guía con su SHA-256, duración, BPM, desfase, género, tramos y letra; la base rechaza una letra desordenada o más larga que la canción | Nada a medias en el karaoke |

## Avatar: los estados reales del modelo (2026-12-16)

`vtshow arte extraer <modelo.pngRemix> --personaje <slug>` lee el proyecto de
PNGTuber Remix (formato de Godot) y deja en `datos/arte/<slug>/<modelo>/` cada
capa PNG tal cual y `avatar_capas.json` (por estado: capas, centro, z, si se ve
callada o hablando, cuadros de animación, movimiento). En el repo solo queda
`arte/manifiesto.yaml` con el SHA-256 de cada archivo; `vtshow arte verificar`
revisa que el NAS tenga exactamente esos.

| Tema | Decisión | Por qué |
|---|---|---|
| Nombres | `avatar.yaml` lista los 40 estados del modelo v11 con su nombre exacto («charro grito», «leyendo chat») | Antes eran nombres inventados que el modelo no tenía |
| Emociones | El Cerebro sigue hablando en emociones (`neutral`, `saludando`, `cibernetica`…); `avatar.yaml` las traduce al estado real y el avatar solo recibe estados | Un nombre desconocido nunca llega al avatar: cae a la base, feliz |
| «normal» | Ya no existe en el modelo (7r5 lo quitó el 2026-12-10): `neutral` es feliz | La base del show es feliz |
| Revisión | La extracción se renderizó estado por estado contra el modelo original: idéntica al pixel | Antes de construir el avatar web sobre ella |

## Avatar web (2026-12-16)

Código: `vtshow/avatar/` (el motor puro `web/motor.js`, la página `web/avatar.js`, el servidor, el adaptador
`AvatarWeb` y la revisión del arte); parámetros: `avatar.yaml` (respiración, boca, balanceo de reserva, memoria,
sincronía). Todo se probó con un modelo sintético de 40 estados (`pruebas/modelo_falso.py`): el modelo real de
130 MB no está en el repo ni en el entorno de pruebas.

| Tema | Decisión | Por qué |
|---|---|---|
| Un motor puro | Qué se ve y cuándo (`caraEn`, `letraEn`, `balanceo`, `pose`, la boca, la caché de imágenes) vive en `motor.js` sin DOM, sin audio y sin reloj: el tiempo entra como argumento | Se prueba en Node con tiempos exactos y se simula una canción entera cuadro a cuadro |
| El reloj es el del audio | `cursor = ctx.currentTime − outputLatency − t0` (+ `sincronia.ajuste_ms`); la mezcla se agenda 0.25 s adelante. Nada se mide con `setTimeout` | Letra, caras y balanceo siguen lo que suena, aunque el dibujo pierda cuadros |
| La boca: una sola reproducción | Al cantar sigue la **envolvente que mide la cocina** (`plan.boca`: un byte por 20 ms, 0 = cerrada, 255 = la voz más fuerte), leída con el cursor de la mezcla (`cursor + boca_adelanto_ms`). La guía ni se baja: `boca_por = «envolvente»` | El manager (2026-12-16): la causa del desfase eran dos reproducciones que arrancan con latencias distintas; con un solo reloj no hay offset que compensar |
| La guía, de respaldo | Si el plan no trae envolvente (`boca_por = «guia»`), la guía se baja, se verifica su SHA-256, se decodifica solo para sacar un RMS (ventanas de 10 ms) y se descarta; se lee en `cursor + guia_adelanto_ms` (el 630 ms). Nunca hay un nodo suyo conectado a la salida; `guia_al_aire` se reporta de lo que está conectado de verdad | Una guía al aire suena a dos voces: que sea estructuralmente imposible, no solo vigilada. Sin guía, la boca sigue la mezcla |
| La boca, binaria | Abre al cruzar el umbral, cierra bajo `umbral − histeresis` y no cambia más seguido que `suavizado_ms`. Dos juegos de umbrales en `avatar.yaml`: `umbral_envolvente` 0.06 / `histeresis_envolvente` 0.02 (la envolvente es relativa a la voz más fuerte; el par salió del veredicto a oído del manager en el #20, 2026-12-21: el más sensible de los medidos en el PR #113) y `umbral` 0.08 / `histeresis` 0.02 (volumen absoluto: la voz que habla y la guía de respaldo) | La cocina ya pone en 0 lo que está −26 dB bajo la voz fuerte; `avatar.yaml` manda sobre los `sensibilidad`/`retardo` del Remix, que se guardan pero no se usan |
| Balanceo | `x = rampa·amplitud·sen(2πφ)`, `y = −rampa·rebote·\|sen(πφ)\|`, `φ = (t − desfase)/(tiempo/golpes)`; rampa de 2 tiempos al entrar y al salir. La cara sin perfil usa el `por_defecto` del plan y, si no, el de `avatar.yaml` | El perfil por cara es de `canto.yaml`; sin rampa el avatar salta al empezar y al cerrar. Un perfil roto no hace desaparecer al avatar (había un NaN: ya se atrapa) |
| Movimiento del modelo | Cada estado trae `movimiento{callada,hablando}`; «Wobble» es un seno por eje (amplitud y frecuencia en Hz); «Float» es un vaivén lento con números del paquete (`flotar`, #21). Un tipo que no conocemos se dibuja como Wobble y sale como aviso | Mejor mover que congelar, pero que se note |
| Memoria | Los PNG se decodifican ya al tamaño de pantalla y se guardan con un presupuesto en bytes (LRU, lo fijado nunca se suelta). Lo fijado es la base, la cara actual y las dos que siguen; la que sigue se precarga 4 s antes. Si lo fijado solo no cabe, se queda y se avisa | El modelo real pesa 130 MB y la RAM del pod es finita |
| Una imagen que falta | El estado nuevo no se muestra hasta tener todas sus capas: se queda la cara anterior, el error se reporta y el avatar nunca se pinta a medias | Mejor la cara de antes que una cara rota en el aire |
| Una canción no vuelve a empezar | La página recuerda las claves que ya empezaron a sonar (aunque se cierren) e ignora duplicados y reintentos; una carga fallida sí se puede reintentar | Mismo principio que el Conductor: repetir media canción es peor que cortarla |
| El navegador manda | Si el audio está bloqueado (autoplay), la página dice que no puede y el paso `cantar` falla; no finge. El pod tiene que lanzar Chromium con `--autoplay-policy=no-user-gesture-required` | Fingir que canta dejaría la letra y la boca moviéndose sin sonido |
| La página no confía en el plan | `validarPlan` revisa rutas (sin `..`, sin URLs, solo mp3/wav/ogg/flac/m4a), SHA-256, tiempos, caras y perfiles antes de bajar nada; el servidor revisa lo suyo (estado desconocido → 409, campos de más → 422) | Defensa en las dos puntas |
| Servidor | Solo 127.0.0.1 y sin tokens (vive en el pod); sirve las capas y el audio con lista blanca de extensiones y sin salirse de su carpeta. `/audio/{ref}` toma la raíz `datos/personajes/<slug>` | Lo que no se sirve no se puede filtrar |
| Estado viejo | Un reporte de hace más de 3 s se lee como «desconocido»: el Conductor no da por bueno un avatar que no contesta | Verificar contra el mundo real, no contra lo último que se dijo |
| Probado | 45 pruebas del motor (Node), 37 del servidor, 31 en Chromium real (los 40 estados píxel por píxel, canción completa con la boca por la envolvente y por la guía, corte, SHA alterado, autoplay bloqueado), 3 de punta a punta con el Núcleo y el Conductor reales (la boca por la envolvente de la cocina y por la guía de respaldo), una simulación de canciones de 3-4 min en 5 géneros y 161 mutaciones a propósito (124 del motor, 25 de la página, 12 de la simulación). Al romper cosas sobrevivieron más de 20: ahora cada una tiene su prueba | Regla del manager: cada regla nueva se rompe a propósito |

### Lo que apareció al probar

- Un balanceo con una cara sin `golpes_por_tiempo` daba NaN y el avatar desaparecía: ahora el perfil de reserva trae uno por tiempo y el motor lo atrapa.
- `AudioContext.resume()` con el autoplay bloqueado no falla: se queda colgado. `audioListo()` espera 1.5 s y avisa.
- Al cambiar de cara el balanceo cambia de perfil en el mismo cuadro (salto de unos 5 px que coincide con el cambio de imagen). No es feo, pero no es continuo: si 7r5 lo ve, se hace continuo guardando la fase.
- El Conductor espera 3 s a que la escena confirme (`espera_escena_ms`): bajar la mezcla y la guía tarda más. Para `cantar` hay que subirlo o mandar `precargar` antes: la prueba de punta a punta lo sube a 5 s con archivos locales; con el NAS por la red hay que medirlo (el hito 2).

### Pendiente de calibrar (con el modelo real y a oído)

1. **Ajuste fino de la boca (`boca_adelanto_ms`, 0):** con la envolvente de la cocina ya no hay un −0.63 s que acertar; queda solo el retardo del códec y de la salida, que se calibra escuchando. El 630 ms (`guia_adelanto_ms`) solo vale para canciones sin envolvente: ahí el motor lee la guía en `cursor + 630`. (El signo quedó confirmado en código contra el sistema en vivo el 2026-12-20: no se invierte, y el manager aprobó el 2026-12-22 un clip de la boca movida por la guía. Ver «Confirmado con el modelo real».) **La parte del códec ya se midió** (2026-12-20, `vtshow boca calibrar`, #20): en 6 canciones reales ya cocinadas, la mezcla MP3 decodificada suena **+5 ms** después de la guía (±5 ms; correlación de ataques y GCC-PHAT por ventanas, el mismo número en las 6) — el decodificador compensa el retardo del códec con la cabecera del MP3. Es menos que un paso de la envolvente (20 ms) y que un cuadro a 30 fps (33 ms): el `boca_adelanto_ms` que compensa lo medido es ≈ −5, despreciable, y el 0 actual ya está bien a nivel de archivo. Lo que queda por calibrar a oído es solo el retardo de la salida del pod (navegador/HDMI/tele), que no está en los archivos: candidatos −20, 0 y +20. **Decidido a oído por el manager (2026-12-21, #20) con los clips de comparación: se queda en 0.**
2. **Amplitud del balanceo:** hoy es el pico a cada lado (± `amplitud_px`); si en el canto en vivo era pico a pico, se divide a la mitad en `canto.yaml`. (Confirmado el 2026-12-20: en vivo también era «px a cada lado»; no se divide nada. Ver «Confirmado con el modelo real».)
3. **«Wobble» del Remix:** la fórmula (seno por eje, Hz) es nuestra lectura; hay que compararla con el modelo real, y qué hacen los tipos que no sean Wobble.
4. **Umbrales de la boca:** el absoluto (0.08) salió del canto en vivo sobre otra normalización de la señal, y el de la envolvente (0.12 / 0.04 de la voz más fuerte) es una primera estimación: probar con una canción real. **Ya probado sobre envolventes reales** (2026-12-20, `vtshow boca calibrar`, #20): 6 canciones, 432 ataques de voz. Con 0.12/0.04 la voz fuerte se cubre al 99.2 % y el ataque mediano abre en 20 ms (un paso), pero el **13.7 % de los ataques se pierde entero** — frases suaves que nunca llegan al umbral, sobre todo en baladas (25 % en dos de las seis canciones). Con 0.08/0.03 los ataques perdidos bajan a 9.3 % y con 0.06/0.02 a 4.9 %, sin abrir de más (57 % del tiempo contra 53 %) y con menos aperturas por minuto (57–59 contra 65: la boca aguanta abierta entre sílabas en vez de parpadear). La voz suave sostenida que se pierde es ≤ 0.7 % con cualquier candidato. Candidatos que quedan para la decisión a oído del manager: **0.12 (hoy), 0.08 y 0.06**. **Decidido a oído por el manager (2026-12-21, #20): queda 0.06/0.02**, el más sensible, aplicado como valor por defecto en `BocaYaml`.
5. **Sincronía de imagen y sonido:** `sincronia.ajuste_ms` (0 por defecto) compensa la latencia del pod; se mide en el hito 2 con el video real.
6. **Memoria con las capas reales:** el presupuesto de 256 MB era una suposición. Medido el 2026-12-20 (ver «Confirmado con el modelo real»): en el peor caso de lo fijado (hasta seis estados) alcanza con ~1.6× de holgura; queda solo la foto de RSS por proceso, que sale del informe por programa de la medición del issue #19.
7. **`/audio` y la cocina:** el avatar lee el audio de `datos/personajes/<slug>/` (`canciones/…`). La raíz está confirmada en código y en el compose del pod; la carpeta de canciones aún no existe en la PC (ver «Confirmado con el modelo real»).
8. **Frecuencia del balanceo en el `canto.yaml` privado:** los valores portados (`golpes = 1/bps`) hacen el vaivén al doble de la frecuencia del canto en vivo. Pendiente explícito para el paquete privado: pasar los valores a `golpes_por_tiempo = 1/(2·bps)` o confirmarlos a propósito cuando el manager lo vea al BPM de tres canciones; no se cierra con el issue #21. **Confirmado y aplicado (2026-12-21, #56):** el manager vio con clips el pulso de las dos canciones lentas («Amor eterno» y «Corazón partío»; la propina, «Waka Waka», quedó sin veredicto ese día y la aprobó a 127 BPM el 2026-12-22) y decidió el pulso lento con el balanceo dividido entre 2 — la referencia queda en 0.5 vaivenes por tiempo (un vaivén completo cada dos golpes, el valor que ya traían «cantando dulce» y «cantando sentida»); en `canto.yaml` todo lo que iba a 1 baja a 0.5 y lo que iba a 2 baja a 1, y la plantilla hereda el 0.5 por defecto.

### Confirmado con el modelo real (2026-12-20, issue #21)

Medido sobre el paquete real servido en la PC (40 estados), sin levantar el pod: la medición del issue #19
estaba por arrancar en la misma máquina y esta foto no la necesitaba.

- **Memoria:** el modelo real trae 105 capas únicas (109 referencias desde los 40 estados, 178 cuadros).
  Decodificadas a tamaño natural suman 753.9 MB: no caben todas a la vez en el presupuesto de 256 MB, ni
  hace falta — la caché es LRU y lo fijado no se suelta. Lo fijado es hasta seis estados: la base, la cara
  actual, la pedida y tres expresiones del plan (`fijarCache` toma la vigente y las dos que siguen).
  El estado más pesado suma 26.3 MB decodificado, así que el peor caso de lo
  fijado es ≤ 6 × 26.3 ≈ 158 MB: no pasa el presupuesto, el aviso de `excedido` no se dispara con este
  modelo y sobra ~1.6×. El calentamiento llena hasta el 60 % (153.6 MB) y para, por diseño. El paquete real no
  redefine `memoria.presupuesto_mb`: queda el default de 256, sin cambios. El pod entero con este modelo
  en la escena EN VIVO ya se midió el 2026-12-17 (3 h): 1810 → 1829 MB, máximo 1865.
- **Amplitud del balanceo:** la convención es la misma que en el canto en vivo, cuyo propio código la
  documenta: «amp = px a cada lado». El motor aplica ±`amplitud_px`: es pico en los dos sistemas y no se
  divide nada en `canto.yaml`. Lo que sí cambió al portar es la frecuencia: el sistema viejo contaba
  tiempos por lado (`bps`: un vaivén completo cada 2·bps tiempos) y el motor cuenta vaivenes completos
  por tiempo (`golpes_por_tiempo`); los valores portados (`golpes = 1/bps`) hacen el vaivén al doble de
  frecuencia que en vivo. La conversión fiel es `golpes_por_tiempo = 1/(2·bps)`. Queda como pendiente
  explícito para el `canto.yaml` privado (donde viven los valores, sin código que cambiar aquí): pasar a
  `1/(2·bps)` o confirmarlo a propósito cuando el manager lo vea; ver el punto 8 de «Pendiente de calibrar».
- **Signo de la guía:** no se invierte. El sistema en vivo arrancaba la guía adelantada en contenido
  0.63 s (valor fijado a oído por el manager el 2026-12-02: retraso −0.63, «la guía arranca 0.63 s
  adelantada»). La web no toca la guía: lee su RMS en `cursor + guia_adelanto_ms`, que adelanta la boca
  los mismos 630 ms sobre la mezcla. Invertir el signo la atrasaría 630 ms, lo contrario de lo afinado.
  El manager miró un clip de la boca movida por la guía el 2026-12-22 y quedó bien.
- **«Wobble» y el único «Float»:** los 40 estados traen movimiento propio; 79 de las 80 fases son
  «Wobble» y una sola es «Float» (en callada, amplitud vertical de 80.7 px a 10 Hz). Se dibujaba como
  Wobble con esos mismos números y el manager, mirando el clip del #21 (2026-12-22), dijo «se ve que
  tiembla mucho». Desde entonces «Float» es un **vaivén lento**: 16 px como máximo (nunca más que lo
  que trae el modelo) y 4 s por vaivén, ajustable en `avatar.yaml` (`flotar: {amplitud_px,
  periodo_ms}`). La frecuencia del modelo no se usa. No es la fórmula del Remix (no la tenemos): son
  números propios, que el manager aprobó el 2026-12-23 mirando un clip nuevo
  («se ve bien»).
- **Sincronía:** el paquete real no redefine `sincronia.ajuste_ms` (default 0). Con la página real el
  pod midió un desfase final de −25 ms el 2026-12-17 (umbral < 100 ms): no hay corrección que meter por
  ahora; la calibración fina sigue en el issue #20 y la remedición en el #19.
- **Raíz de audio:** confirmada en código (`vtshow/avatar/servidor.py`: `/audio/<ref>` sale de
  `datos/personajes/<slug>`) y en el pod (`compose.escenas.yaml` monta ahí, en solo lectura, la carpeta
  de canciones de la cocina: `VTSHOW_CANCIONES_HOST`, obligatoria y sin crearla si falta). Pero hoy esa
  carpeta no existe todavía en la PC ni hay `.env` del pod con escenas: nace con la primera entrega real
  de la cocina del sistema nuevo o al armar el pod del primer stream. En el NAS, el `datos/personajes/`
  del Núcleo v2 solo trae la base: tampoco hay `canciones/` aún.

## La memoria de la página al cantar (issue #183) (2026-12-22)

La medición de 30 min en CANTO no aprobó por memoria (+143.9 MB/h de Chromium). La causa: la página guardaba, sin soltarla nunca, la mezcla decodificada de **cada** canción cargada; son unos 69 MB por cada 3 minutos de estéreo.
Ahora al cargar una canción suelta las anteriores, menos la que está sonando. Medido en el sandbox con 8 canciones de 3 min (con el personaje de ejemplo, renderer de Chromium): antes 226 → 781 MB, sin parar; después 223 → 307 MB con la primera y +7 MB por cada una de las siguientes.
Lo que no se sabe: si esos +7 MB por canción se estabilizan, y si la re-medición en la PC cumple ≤ 5 %/h con el arte real.

## Cocina: una a la vez, y una atorada no se reintenta sola (2026-12-16)

Lección del 2026-12-15 (dos puentes lanzaron cocinas en paralelo y marcaron en
error una canción cuya cocina seguía viva). Migración `anfitrion/0003`.

| Tema | Decisión | Por qué |
|---|---|---|
| Si la cocina deja de latir | El trabajo queda «atorado», con alarma crítica; sigue contando como la cocina viva, así que nadie más cocina | El proceso puede seguir vivo en la PC |
| Si vuelve a latir | El mismo trabajador la retoma y entrega; otro no se la puede apropiar | No se pierde una canción por un corte de red |
| Destrabar | Solo el manager: `destrabar_cocina` con «reintentar» o «descartar» (riesgo medio) | Nunca un timeout silencioso |

## Adaptador de la cocina en la PC (2026-12-16)

`vtshow cocina servir` envuelve a `cocina_completa.py` (decisión N7: la cocina sigue fuera del runtime; este
paquete la corre como proceso, no la importa). Código: `vtshow/cocina/`; guía de uso: `docs/cocina-pc.md`.

| Tema | Decisión | Por qué |
|---|---|---|
| Qué se envuelve | `python cocina_completa.py <n> <link>`, con su salida a un archivo; se lee su última línea JSON con `ok` | Es el contrato que ya usa el lanzador viejo; el adaptador no cambia una línea de la cocina |
| Número de cocina | `base_id (1000) + trabajo`, no el id de la canción | Los ids de v2 empiezan en 1 y la cocina reutiliza `trabajo/cancion-<n>/audio.m4a` si existe: una canción nueva con el número 3 habría cocinado la 3 del sistema anterior |
| Qué le falta a la API | `cocina/tomar` ahora trae `cancion` (título, artista, link, género) y hay `GET /v1/cocina/{id}` (solo lectura) | Sin título ni link la cocina no sabe qué cocinar; el `GET` deja que una cocina atorada pregunte si el manager ya decidió **sin latir** (latir la «revive») |
| Latido | Late solo si la cocina **avanza** (CPU de su árbol, salida o archivos nuevos). Sin avance en `sin_progreso_s` deja de latir | Si latiera siempre, una cocina colgada nunca quedaría atorada y bloquearía todo en silencio |
| Atorada | Ni se mata ni se reintenta sola. Si el manager descarta o regresa el trabajo, el adaptador detiene la cocina; si vuelve a avanzar, vuelve a latir | «Si deja de latir queda atorada y solo el manager destraba. Nunca un timeout silencioso» |
| Una a la vez | Candado del sistema (en Windows el mutex del lanzador viejo, de la sesión, **más** el mismo con `Global\`) + ningún proceso de cocina vivo; si no se puede verificar, no se toma. Un python que no se puede mirar (otro nivel de permisos) con la carpeta de trabajo moviéndose en los últimos `sin_progreso_s` cuenta como cocina viva; lo que dejó esta misma instancia no | En la PC real una cocina lanzada por SSH (sesión 0, administrador) no se veía: el mutex era de otra sesión y su línea de comando no se podía leer, y el adaptador la ignoraba en silencio | La regla del 2026-12-15: el puente verifica en la PC antes de lanzar cualquier cocina |
| Carpeta reutilizada | Se deja una marca con el video en `cancion-<n>/`; solo se reutiliza si es el mismo, si no se aparta | Una base reiniciada o restaurada vuelve a numerar trabajos desde 1: sin esto se cocinaría el audio cacheado de otra canción |
| Prueba sin el NAS | `vtshow cocina probar`: Núcleo efímero + la cocina real de la PC | Probar la cocina, la búsqueda y la guía no debe esperar al despliegue del Núcleo |
| Reinicios | Diario atómico del trabajo en curso (pid + hora de inicio); al volver se retoma, se entrega lo que dejó o se detiene si ya no es nuestro | La cocina tarda minutos y sobrevive al adaptador; un reinicio no debe perder ni duplicar una canción |
| Entrega | Dos copias de la mezcla con el mismo SHA-256 leído de nuevo del disco; la voz guía copiada y verificada; si algo no coincide, falla y no hay «lista» | «Sin esto, no está entregada». La copia con nombre la hace el adaptador (la de la cocina depende de la fila local del sistema anterior; si dejó una suelta, se renombra, no se duplica) |
| Letra | Segundos → milisegundos, ordenada, recortada a la duración, líneas inservibles descartadas con aviso, sin karaoke si pasa de 400 líneas | La base rechaza lo desordenado o más largo que la canción; mejor cantar sin karaoke con aviso que no cantar |
| Fallas al entregar | Un error inesperado al verificar o copiar (p. ej. `PermissionError` en Windows) cierra el trabajo como fallido **con su causa** y deja lo cocinado en disco; no se reintenta en bucle. Copiar/renombrar reintenta unos segundos si otro programa tiene el archivo abierto | En la PC real una canción de 11 min se cocinó y el adaptador reintentó para siempre el copiado sin reportar nada |
| Núcleo de una versión anterior | Si `cocina/tomar` llega sin el bloque `cancion`, el adaptador se detiene con un mensaje claro y **no** cierra el trabajo (queda tomado: vence, se atora y se repone con `destrabar_cocina`); `cancion: null` (el Núcleo no la tiene) sigue cerrando solo ese pedido como fallido | El 2026-12-16 el NAS corría un Núcleo anterior al adaptador: contestaba la fila cruda y el adaptador cerró 14 pedidos como fallidos en un segundo. Un error de versión no debe gastar pedidos; el contrato de la ruta lo prueba la API real (`test_tomar_por_http_trae_la_cancion_en_el_cuerpo`) |
| Consola y carpetas temporales en Windows | Todo comando de `vtshow` reconfigura stdout/stderr a UTF-8 al arrancar; `simular` (y `cocina probar`) cierran las bases del Núcleo efímero antes de borrar su carpeta | En la PC la consola venía en cp1252 y el primer ✓ reventaba; y una base abierta no se puede borrar en Windows (WinError 32): `simular` y `cocina probar` salían con error aunque todo hubiera salido bien. Parche que Muse escribió en la PC; aquí con pruebas que se rompen a propósito |
| Letra cortada o en bloques | Se entrega, pero con aviso al manager si termina mucho antes que la canción o trae líneas de más de 15 s | Nada se arregla en silencio; el karaoke en bloques o cortado es peor que uno bueno y el manager debe enterarse |
| Letra de internet | Primero LRCLIB (título, artista, duración): solo una letra con tiempos y de la misma grabación; se alinea con la envolvente de la voz y se acepta solo con encaje claro (puntaje, pico sobre el ruido y las dos mitades por separado); si no, o si falla internet, la transcripción de la cocina. Va con aviso, no se guarda en el repo y se apaga con `letra_por_internet: false`. **Encendida por defecto**: decisión del manager el 2026-12-16 (noche, hora de México), «por ahora» | Pregunta del manager: «no puedes buscarla en internet y mapear con lo que se transcribe?». Probado en la PC con una canción de 6:49: 34 líneas hasta 5:51 contra 6 bloques que acababan en 3:45. LRCLIB no declara licencia para las letras: usarla es decisión del manager y se puede apagar. Los umbrales se calibraron con canciones sintéticas y una real; si una edición distinta encaja por casualidad, el aviso y las dos mitades son la defensa |
| Segunda señal de la letra de internet (#59) | `alinear` recibe también lo que Whisper sí oyó (`letra_oida.py`): cada palabra oída cuenta si está en una línea de la letra a ±3 s, con el desfase de la voz, y se compara con la coincidencia de los demás desfases. **Solo descarta** (el texto contradice el desfase de la voz); con poco oído vale solo la voz; nunca rescata lo que la voz rechaza. Umbrales provisionales (35 %, pico 4, 15 puntos de ventaja, 30 palabras) hasta medirlos con canciones reales (`vtshow cocina medir-letra`) | En 17 canciones la voz sola aceptó 5 y rechazó 12 por «no encaja con la voz»; aflojar el umbral con los mismos datos y sin oído no es medir. Whisper falla mucho cantando, pero lo que acierta cae donde se canta: es una segunda fuente independiente que ya traía la cocina. Las palabras comunes coinciden con cualquier letra, por eso se compara contra los demás desfases y no se usa la coincidencia sola. Pruebas con letras inventadas (la letra real no vive en el repo) y mutaciones |
| La letra: la de internet o ninguna (#60) | Con `letra_por_internet` encendida la transcripción de la cocina ya no se muestra: solo comprueba y, sin alineador, coloca. Se prueban candidatas (misma grabación, otra duración, otro artista) y se usa la primera que se compruebe; si ninguna, sin letra. **Decisión del manager, 2026-12-22**; reemplaza el «si no, la transcripción» de las dos filas de arriba | Con un cover salió la letra transcrita, mal oída. «Que todo sea automático y sin tantas fallas»: mejor sin letra que con una equivocada |
| Tiempos de la letra (#60) | Alineación forzada (stable-ts, Whisper `small`, MIT) contra la voz **original** de Demucs, en un programa y un venv aparte; la letra viaja por stdin. La alineación no decide si la letra es de la canción: eso es antes | Medido en la PC: error mediano 0.1–0.2 s; el desfase global con la envolvente rechazaba las canciones reales. Se descartaron wav2vec2 (p90 de 5–7 s) y el modelo MMS_FA (licencia no comercial) |
| Sin animación de color y líneas en pedazos | La línea sale entera y de un solo color; las de más de 44 letras se parten en la cocina, cada pedazo con su hora y al menos un segundo en pantalla, y la página no cambia | El manager: el relleno de color «da más problemas» y una línea demasiado larga no se lee en vivo |
| Rehacer solo la letra (#60) | `vtshow cocina rehacer-letra` pone la letra de ahora a lo ya cocinado desde la voz original guardada en la PC, por dos rutas nuevas con el token de la cocina; no toca audio ni vuelve a cocinar, y lo que está en la fila se vuelve a planear | Volver a cocinar tarda unos 20 minutos por canción y cambia el audio que el manager ya oyó |
| Interruptor de la letra de internet | El adaptador relee la línea `letra_por_internet` de `cocina-pc.yaml` antes de cada canción; un archivo roto o con un valor raro no cambia nada | El manager quiere poder pedirle a Muse que la apague a medio stream; reiniciar el adaptador no es opción con una cocina en marcha. Lo hace una línea de archivo, sin comando nuevo ni API |
| Sin ventanas en Windows | yt-dlp, ffprobe y la cocina se lanzan con `CREATE_NO_WINDOW`; un recorrido del código falla si un `subprocess` nuevo de `vtshow/cocina/` no lo decide | El manager: las ventanas «estorban solo visualmente». Con el adaptador sin consola, cada ffprobe o yt-dlp abría la suya |
| Lo que arranca solo, sin consola | `pyproject.toml` declara `vtshoww` (gui-script: el mismo `vtshow`, sin consola) y la guía registra la tarea de la cocina con él, sin envolverla en `powershell` | La tarea envuelta en PowerShell dejaba una ventana negra y vacía; cerrarla tumba la cocina (#191). Esconderla con `-WindowStyle Hidden` no siempre funciona en Windows 11; un programa sin consola no tiene qué esconder |
| Avisos | El resultado puede traer `avisos`; el Núcleo levanta una alarma de aviso por canción | Sin guía, BPM fuera de rango o sin letra se canta igual, pero el manager se entera |
| Género | Se busca por internet (MusicBrainz) con título y artista, solo si la grabación **coincide**; la PC reporta etiquetas con votos y el **Núcleo** elige la primera con rotación propia en el personaje (canción antes que artista, luego votos). El del manager siempre gana (`genero_fuente`: `manager`/`internet`/`cocina`); sin coincidencia o sin rotación no se inventa y se avisa qué etiquetas se vieron | Pregunta del manager (2026-12-16): «con una llamada api o buscar en internet». Quién decide qué es «ranchera» para el personaje es el personaje, no la PC; y el género nunca se inventa |
| Boca | La cocina mide la voz guía **una vez** (nivel cada 20 ms) y entrega la envolvente (`canciones.boca`, migración 0009); la escena la lee con el cursor de la mezcla. La guía queda de respaldo (con `guia_adelanto_ms`) para canciones sin envolvente; `boca_adelanto_ms` (0) es el único ajuste fino | Respuesta del manager: el desfase salía de dos reproducciones que arrancan con latencias distintas y «si puedes arreglarlo, mejor». Con un solo reloj no hay latencia aparte que compensar con un número fijo. La mezcla se arma con ambas pistas desde el segundo 0, así que la guía ya está en la línea de tiempo de la mezcla |
| Octava del BPM (#57) | Al entregar, el adaptador reestima el tempo desde la envolvente de la voz (intervalos entre inicios plegados solo al rango amplio de periodos de 40–250 BPM — 240–1500 ms, más de dos octavas, NO a una sola octava —; la mediana manda) y compara con el medido y sus octavas: si la envolvente apoya el medido, queda; si apoya la otra octava con claridad, se corrige con aviso SOLO si el medido está fuera del rango conservador 70–140 y la corrección cae dentro de él (si el medido ya está en 70–140, se queda aunque la envolvente apunte a otra octava, y va dudoso con aviso); si nada lo confirma, la canción se entrega con aviso «BPM dudoso» SIEMPRE que no sea seguro — también cuando el medido ya cae en 70–140: el valor conservador es el medido, pero el aviso va igual — y el balanceo usa el medido plegado al rango conservador 70–140. El pliegue amplio tiene una limitación deliberada: un intervalo de dos tiempos dentro del rango no se pliega al tiempo (a 86 BPM, 1395 ms se quedan en 1395 ms y apoyan 43), así que una voz que mezcla negras y blancas baja la claridad en vez de apoyar un solo tempo. Código: `vtshow/cocina/bpm.py` | Los datos de #56: el estimador NO sale siempre al doble (de 8 canciones: 4 bien, 1 cerca, 1 error confirmado a la mitad — 63 contra 127 publicado — y 2 dudosas hasta en las fuentes). Plegar siempre rompería las buenas; no hacer nada deja el error en el balanceo. La envolvente es la única segunda señal disponible al entregar, y donde no alcanza, manda el valor conservador con aviso, no el silencio. La guarda de la corrección y el aviso siempre salen de la revisión del PR #114 (2026-12-20): la envolvente se equivoca de octava igual que el estimador — sus inicios siguen el canto, no el pulso: en blancas «apoya» la mitad y en corcheas el doble — y sin guarda «corregía» BPM buenos (86→43, 120→60, 100→200, 110→220) |
| Envolvente inservible | Guía ilegible, en silencio o que no dura lo de la mezcla (±2 s): se entrega igual, sin envolvente, con aviso; el Núcleo vuelve a validar y descarta una que no cuadre | Una mejora de la boca no debe tumbar una canción de 20 minutos de cocina |
| Servicio externo | MusicBrainz: una petición por segundo, `User-Agent` propio sin contacto inventado (`contacto` opcional), tiempo máximo total, un reintento tras 429/503. Si falla, aviso y la entrega sigue | Un servicio de terceros no puede frenar ni tumbar la cocina; y no se manda ningún dato del proyecto fuera |
| Fuente | Con link: solo YouTube, un video suelto, no en vivo, 45 s–12 min, normalizado a `watch?v=<id>`. Sin link: búsqueda y subida claramente oficial; si no, `no_encontrada` | «Un link cualquiera no basta». Sin aprobación del manager, un fan podría mandar cualquier URL |
| Audio antes que video (#173) | Entre las subidas oficiales: primero la que dura como la grabación, luego la que no es video clip, luego la más oficial; si solo sale el video se busca además «… audio» | El 2026-12-22 se cocinó un video musical con intro hablado |
| Intro que no es la canción (#173) | Tras cocinar, se rechaza solo si la mezcla dura 15 s o más que las grabaciones conocidas Y (la letra se oye tarde o al principio se dice algo que no está en ella); se cocina otra fuente una vez | La duración sola daría falsos rechazos (otra edición, final largo) y cada intento cuesta una cocina entera |
| Seguridad | Título, artista y link de un fan van como argumento (nunca por un shell), con `--` antes del link; el título del archivo se limpia (rutas, nombres reservados de Windows, control) | Es texto de un fan que acaba en nombres de archivo y en una línea de comandos |
| Token | Solo en una variable de entorno; el YAML rechaza un campo `token` | Un secreto no vive en un archivo |

**Confirmado por el manager (2026-12-16):** la voz guía es la voz convertida y nivelada que deja la cocina, no el
`vocals.wav` de Demucs; el género se averigua por API/internet; el desfase de la boca se arregla de raíz.
**Por confirmar:** 15 s entre latidos, 15 min sin avance, 45 s–12 min de duración; y que MusicBrainz responda
como su documentación (se verifica en vivo con `vtshow cocina revisar --buscar … --artista …`).

## Pod de stream (hito 2) (2026-12-17)

`vtshow pod servir` es el contenedor que dibuja la escena y la manda a un RTMP **local**. Código: `vtshow/pod/`;
guía de uso y de medición: `docs/pod-pc.md`; imagen y compose: `despliegue/pod/`.

| Tema | Decisión | Por qué |
|---|---|---|
| Destino | Solo `rtmp://` a localhost, red privada o un nombre de servicio sin puntos (`mediamtx`). Otro destino: el pod no arranca (código 3) salvo `VTSHOW_POD_PERMITIR_REMOTO=1`; el error nunca escribe la clave | El hito 2 «nunca transmite a Twitch». Un nombre con puntos es de internet; `rtmps` es el de Twitch |
| Un solo programa que supervisa | Un supervisor en Python (`vtshow pod servir`) arranca Xvfb → PulseAudio (sumidero virtual creado por código) → escena → Chromium → FFmpeg, y espera a que cada uno esté **listo**, no solo vivo | Un shell o supervisord no verifica que la pantalla mida lo pedido ni que el sumidero tenga monitor; y un entrypoint en shell se rompe con CRLF en Windows |
| Si algo cae, cae todo | Cualquier pieza que muera, o FFmpeg sin avanzar 30 s, detiene el pod con código 1 y Docker lo reinicia | Un stream «vivo» sin imagen o sin audio es peor que un reinicio visible; y un reinicio descalifica la medición |
| Codificación | x264 en CPU, `veryfast`, 1280×720 a 30 fps, 3000 kbps **fijos** (min = max, `nal-hrd=cbr`), fotograma clave cada 2 s sin claves extra (`sc_threshold 0`), AAC 160 kbps 48 kHz | Lo que pide el documento de diseño y lo que Twitch pide al ingestar |
| Dónde corre el medidor | Corre **dentro** del pod (`docker compose exec`), escribe datos crudos y el veredicto sale de `informe` | Los umbrales se pueden ajustar sin repetir 2 horas; y el cgroup del contenedor es lo que cuesta de verdad |
| Sin burbuja de traducir | El supervisor escribe el perfil de Chromium (`translate.enabled=false`, español nunca se ofrece traducir) antes de abrirlo, en cada arranque, y borra candados viejos | `--disable-features=Translate` no bastó: con la página del avatar web (español, sin `<meta name="google" content="notranslate">`) la burbuja «Choose Language to Translate to» salió sobre el stream. Una política administrada (`/etc/chromium/policies`) no hizo efecto en el Chromium de pruebas; el perfil sí |
| Sin tope de CPU | El pod no lleva `cpus` ni `mem_limit` en el compose | Un tope falsearía el criterio; los límites de la máquina van en `.wslconfig` |
| MediaMTX | Imagen fija `1.22.1`, solo RTMP; la API (9997) abierta a la red de Docker, sin publicar | Por defecto MediaMTX solo deja usar su API desde 127.0.0.1: el medidor corre en otro contenedor y recibía 401 (se comprobó con una IP no local) |

**«Sostenida» y «estable» las propuso Claude y las confirmó el manager el 2026-12-18** (issue 16; son las que ya
usaron las mediciones aprobadas del 2026-12-17, sin cambios, así que `vtshow/pod/criterio.py` no se tocó). El
documento dice «CPU sostenida del pod ≤ 25 %» y «memoria estable, sin crecer hora tras hora»: sostenida = la
**peor ventana de 5 min**, no el promedio (un promedio de 2 h esconde un tramo de una hora a 44 %); estable =
pendiente de mínimos cuadrados ≤ 5 % por hora sobre la ventana evaluada, tras el calentamiento (10 min, o el declarado si es más largo). Las dos son
ajustables (`--cpu-max`, `--memoria-max-pct-h`, `Umbrales`).
**El calentamiento se declara antes de medir** y no se ajusta después de ver los datos (en las corridas aprobadas:
3 h totales, 1 h de calentamiento, se evalúan las últimas 2 h). El escalón único de FFmpeg (+~135 MB a los ~50 min,
luego plano): si cae dentro del calentamiento declarado no cuenta; si cae ya en la ventana evaluada cuenta contra
la pendiente — la regla no se afloja para que pase (esto cierra la alternativa que el issue 15 dejaba abierta).
**Condiciones que agregué** a los cuatro umbrales, porque sin ellas un número no prueba nada, también confirmadas:
2 h completas, sin reinicios, la cocina activa (≥ 5 % de CPU de la máquina en promedio en ≥ 50 % de las ventanas de
10 min, según el registro de la PC) y el perfil del stream. Si falta alguna el resultado es «no concluyente», y
**nunca se aprueba por falta de datos**. Los 16 hilos por defecto (`VTSHOW_POD_HILOS_MAQUINA`) son los de la PC del
manager y quedan como están.

**La página viva es condición del veredicto (#125, 2026-12-21).** La medición del 17 dic salió aprobada con la
página de escenas sin reportar desde los ~57 min (#65): con el renderer congelado, FFmpeg sigue mandando el
último cuadro y CPU, memoria y fotogramas se ven normales. Desde #125, `evaluar` da «no concluyente» si la
página no reportó fresca en más del 2 % de las muestras (las de error cuentan como no viva) o si su `edad_ms`
pasó de 10 s durante una ventana de 5 min; los números viven en `Umbrales` (`pagina_no_viva_max_pct`,
`pagina_edad_max_ms`, `pagina_edad_ventana_s`) y el manager los confirma. En vivo, el supervisor del pod vigila
la misma señal: más de 30 s sin reportar fresca levanta la alarma `pagina_sin_reportar` en el Núcleo y la
sonda de Docker pasa a no sano, sin reiniciar FFmpeg ni la pestaña; si la página vuelve, la alarma se resuelve.

**El reposo.** Si FFmpeg empieza a capturar mientras Chromium todavía abre la escena, el desfase de audio y video
queda en ≈ −770 ms (el audio sale antes que la imagen) y los primeros segundos duplican o descartan ~20 fotogramas.
Con una espera de 8 s entre «Chromium ya pinta» y FFmpeg (`VTSHOW_POD_REPOSO_S`) el desfase baja a ≈ −120 ms y el
arranque a 5/3 fotogramas. `-use_wallclock_as_timestamps 1` en la entrada de audio se probó y se descartó: cambió el
signo del desfase (+810 ms) y causó «Non-monotonic DTS». Una captura sin Chromium (destello de la raíz de X + pitido
de `pacat`) dio −71 ms, así que la tubería (x11grab, Pulse, FFmpeg, RTMP, MediaMTX) aporta poco y lo demás es la
página y Chromium.
**`VTSHOW_POD_AUDIO_RETARDO_MS`** (`-itsoffset` en la entrada de audio) corrige un desfase **constante**: con 120 ms
el del sandbox pasó de −120 a ≈ −15 ms. Vale 0 por defecto porque el valor depende de la máquina: se ajusta con el
número medido en la PC del manager (paso «Calibrar» de `docs/pod-pc.md`), no con el de un sandbox de 4 hilos. En el
runner del CI, sin ajuste, salió −152 ms: el desfase del audio adelantado es **sistemático en los dos entornos**, así
que sin calibrar es probable que el pod no pase el umbral de 100 ms aunque esté sano. En una observación de 14 minutos (una medida
cada 90 s) el desfase osciló entre −39 y +20 ms sin tendencia, así que no se agregó ninguna corrección de deriva; la
medición de 2 horas lo vuelve a mirar (al inicio, cada 30 min y al final).

**Resolución del desfase:** ±20 ms (un fotograma de video dura 33 ms y el audio se mira en ventanas de 10 ms): sobra
para el umbral de 100 ms y no sirve para afinar a 5 ms. El destello y el pitido son de la página de prueba; la del
avatar tendrá que ofrecer los suyos (contrato en `docs/pod-pc.md`).

**La primera medición de 2 h (PC del manager, 2026-12-16): no aprobada.** Pasaron la CPU sostenida (12.9 % de la máquina; límite 25 %),
los fotogramas (17 descartados de 211,984) y el desfase (+18 ms al final; serie −13…+24 y −35). Fallaron: la memoria
(+84 MB/h, +13.5 %/h: de 626 a 769 MB, máximo 801), la cocina activa (46 % del tiempo; mínimo 50) y la duración, por un
error mío. **Duración:** `medir --horas 2` toma la primera muestra unos milisegundos después de arrancar y el informe
exigía ≥ 7200 s entre la primera y la última, así que una medición apenas por debajo de las 2 h contaba como «prueba corta»: la del manager quedó en 7199.94 s (65 ms
abajo) y el informe lo redondeaba a «120 min». Ahora hay 60 s de tolerancia (`duracion_tolerancia_s`) y el informe dice los
minutos con un decimal. Las pruebas con reloj falso no lo vieron porque ahí la primera muestra sale exactamente en el
instante cero.
**Memoria: un escalón, no una rampa (leídos los datos crudos).** La memoria de trabajo del contenedor estuvo plana en
625–636 MB los primeros 34 min; entre el minuto 34.5 y el 39.3 subió una sola vez +133 MB (casi todo FFmpeg: de 352 a 484 MB
de RSS; Chromium +12) y desde ahí se quedó en 769 MB (±1) durante 80 min (pendiente de la segunda mitad: +0.1 %/h). La
regla «pendiente de toda la ventana después de 10 min» toma ese escalón por una rampa de +13.5 %/h, y así rechazaría
también cualquier calentamiento lento. **Qué causó el escalón no se sabe**: no coincidió con la carga (la PC estuvo al
80–99 % desde el minuto 6 sin que FFmpeg creciera). Hay un solo punto suelto de +30 MB en el minuto 101 (el proceso `python`
del pod pasó de 92 a 140 MB por una muestra), que es el «máximo 801 MB» del informe. Para ver la siguiente vez de qué está
hecho el crecimiento, `medir` ahora guarda el desglose de la memoria del cgroup (`anon`, caché de archivos, compartida,
núcleo) y el informe agrega, **sin cambiar el veredicto**: la memoria por tramos de 15 min, el crecimiento de la primera y
de la segunda mitad, cuánto crece cada programa y cada componente, y la cocina activa por tramos. Qué definición de
«estable» usar (¿medir más horas y evaluar las últimas dos? ¿el pod encendido desde antes?) lo decide el manager mirando
estos números; **no se afloja la regla para que pase**.
**Cocina activa: mi regla cuenta muestras sueltas.** La cocina trabajó todo el tiempo, a ratos (CPU media 15.6 % de la
máquina, picos de 47 %, PC total hasta 99 %): tuvo ≥ 5 % en el 100 % de las ventanas de 10 min y en el 65 % de las de 5 min,
pero solo en el 46 % de las muestras de 10 s, porque entre etapas (descarga, separación, conversión) baja a casi cero.
La condición («≥ 5 % de la máquina durante ≥ 50 % del tiempo») es mía, no del documento de diseño; por ventanas de 10 min es
más fiel a «la cocina estaba trabajando».

**La segunda medición, decidida por el manager (2026-12-17): 3 h, la primera de calentamiento, y la cocina por ventanas de
10 min.** `vtshow pod medir --horas 3 --calentamiento-min 60`: el calentamiento se **declara antes de medir** (queda en
`meta.json`, `plan.calentamiento_s`) para que no se pueda ajustar después de ver los datos; CPU, fotogramas, memoria,
duración (≥ 2 h evaluadas) y cocina se evalúan desde la hora 1; los reinicios y el desfase, en toda la medición. Con
`vtshow pod informe --evaluar-desde-min N` se puede pedir otro inicio al evaluar (y se nota en el informe). La cocina «activa» =
≥ 5 % de CPU de la máquina de promedio en ≥ 50 % de las ventanas de 10 min (`cocina_ventana_s`); el porcentaje por muestras
sueltas sigue en el informe. Los umbrales del documento de diseño no cambian.

**Hallazgo de la segunda medición, a las 2 h (2026-12-17):** el registro de la PC (`vtshow pod anfitrion`) quedó **sin
encabezado** porque el archivo ya existía (vacío) al arrancar y el código solo lo escribía si no existía; el informe
tomaba la primera fila de datos por los nombres de las columnas y decía «no hay registro de la PC» con el registro delante.
Ahora `registrar` escribe el encabezado también en un archivo vacío y `informe.cargar_cocina` lee un registro sin
encabezado (la primera celda es un número) y uno con BOM. Los datos de esa corrida no cambian: solo se vuelve a correr
`vtshow pod informe` con el mismo archivo. Pruebas y 4 mutaciones lo cuidan.

### Resultado de la medición de 3 h (2026-12-17)

PC del manager, Docker Desktop con WSL 2, la cocina real trabajando las 3 h (bucle de `cocina probar`), pod recién
levantado, `vtshow pod medir --horas 3 --calentamiento-min 60`. Cuenta de la hora 1 a la 3. **Aprobado** por el criterio
del documento de diseño, con estas cifras:

| Prueba | Resultado | Umbral |
|---|---|---|
| CPU sostenida (peor ventana de 5 min) | 12.4 % de la máquina (1.99 de 16 hilos; media 10.8 %) | ≤ 25 % |
| Fotogramas perdidos | 16 de 215,287 (0.007 %) | < 0.5 % |
| Desfase audio/video al final | −48 ms (serie −17, −10, −22, −12, −12, −8, −48; resolución ±20 ms) | < 100 ms |
| Memoria | 826 → 829 MB (+2 MB/h) | ≤ 5 %/h |
| Condiciones | 3 h completas, 0 reinicios, perfil 1280×720·30 fps·clave 2 s, cocina activa en el 100 % de las ventanas de 10 min (28.9 % de la máquina de promedio; la PC entera 61 %) | |

- **El informe que dejó la PC decía «no concluyente»** y no lo era: el archivo del registro de la PC quedó sin
  encabezado (ya existía vacío al arrancar el anfitrión) y la imagen no lo leía. Se arregló (vtshow-engine #7) y se
  regeneró el informe con los mismos datos y los mismos umbrales: aprobado.
- **La escena era la de prueba** (avatar de relleno, 10 capas de 640 px). El avatar real con sus capas y la voz gastarán
  más: el hito 3 repite la medición con `VTSHOW_POD_ESCENA_URL` apuntando a la página real.
- **El escalón de memoria de FFmpeg se repitió**: +139 MB en la 1.ª corrida (a ~49 min de vida de FFmpeg) y +135 MB en
  la 2.ª (a ~57 min), en ambas una rampa de ~4 min y luego plano. No coincide con la carga de la PC. Cayó dentro del
  calentamiento y por eso no contó, pero la regla de pendiente lo habría leído como crecimiento de caer después de la
  hora 1. Causa desconocida (sin probar: una cola de ~36 fotogramas crudos de 1280×720). **Hecho (issue 15, parte 1: medir):** de las dos
  corridas, la forma es la misma (dos rampas de +52 y +82 MB, ~4 min en total, luego plano), no cae en un número fijo de
  fotogramas (87,235 y 101,798) ni sigue la carga de la PC, así que la cola de fotogramas no parece la causa. La hipótesis
  que queda son las **páginas enormes transparentes (THP)**: x264 reserva sus búferes grandes con `madvise(MADV_HUGEPAGE)`
  (`common/base.c`, `x264_malloc`, en Linux x86-64) y, con el kernel de WSL2 en modo `madvise`, `khugepaged` (revisa cada 10 s)
  los va juntando en páginas de 2 MB durante la primera hora; la parte de esos búferes que x264 no usa se vuelve residente de
  golpe. **Sin probar en la PC.** Ahora `vtshow pod medir` guarda, en cada muestra, `AnonHugePages` de cada programa
  (`thp_bytes` en `procesos`), `anon_thp` del cgroup (`detalle`) y los contadores del kernel (`thp`: `colapsos` =
  `thp_collapse_alloc`, `fallos` = `thp_fault_alloc`), y en `meta.json` el modo de THP y el ritmo de `khugepaged`; el informe
  trae la sección «Páginas enormes (THP) y el escalón de FFmpeg», que dice el mayor salto de FFmpeg y qué parte de él son
  páginas enormes. Es informativa: no cambia el veredicto, ni la regla de memoria ni el pod. Falta una corrida con esta versión
  (puede ser la de la página real, issue 19) y, si se confirma, solo queda evitar el escalón.
  **Hecho (issue 15, parte 2: evitarlo):** el diagnóstico de solo lectura del 2026-12-20 en la PC mostró que el kernel
  de WSL2 está en modo `always` (no `madvise`, como suponía arriba) y que FFmpeg ya tenía 252 de sus 314 MB anónimos en páginas
  enormes a los 2 min de vida. Desde ahí el pod lanza FFmpeg con `PR_SET_THP_DISABLE` (`vtshow/pod/sin_thp.py`: pone la marca y
  hace `execvp`; el kernel la conserva en el `execve` y la hereda a los hijos), así que ni `always` ni `MADV_HUGEPAGE` le dan
  páginas enormes. Si el kernel lo niega, avisa y FFmpeg arranca igual (sin stream sería peor que con escalón). Se eligió evitar
  el escalón y no cambiar la regla `memoria_estable`, que queda como el manager la confirmó (issue 16). `VTSHOW_POD_FFMPEG_THP=1`
  deja THP para medir el «antes». **Confirmado el 22 dic:** la medición de 3 h del issue 19 con esta versión dio `thp_bytes` de FFmpeg 0 y ningún escalón
  (ver «Resultado de la medición de 3 h con la página real, repetida (2026-12-21/22)»); con eso se cierra el issue 15.
- **El desfase final fue la peor lectura de la serie** (−48 ms; 6 de 7 pares, con 69 ms de dispersión): pasa, pero
  conviene medir más pares al final en la próxima. **Hecho (issue 17):** la lectura final dura 26 s (~12 pares) y va marcada
  `final` en `desfases.jsonl`; el informe muestra mediana, rango y dispersión. Una lectura final con más de 40 ms de
  dispersión entre pares (lo que explica la resolución de ±20 ms) no puede ser el único respaldo del veredicto: se exige también
  que la mediana de las últimas 3 lecturas pase, y si no hay otras lecturas queda «no concluyente». Nunca afloja nada: la
  lectura final sola ya tiene que pasar. Con los datos de esta corrida (−48 ms, 69 ms de dispersión) el respaldo sale −12 ms y sigue aprobado.
- En su momento eran definiciones mías: «sostenida» = peor ventana de 5 min y «estable» = pendiente de toda la ventana ≤ 5 %/h. El manager las confirmó tal cual el 2026-12-18 (issue 16; ver «Pod de stream» arriba).

### Resultado de la medición de 3 h con la página real (2026-12-17): aprobada con salvedad

Misma corrida (`--horas 3 --calentamiento-min 60`, cocina real trabajando), pero el pod transmitiendo el show de un personaje con su arte
real en la escena EN VIVO (escenas web y avatar, `compose.escenas.yaml`). De 15:21 a 18:21 hora de México; la bitácora dice código de salida 0.
La hizo Muse en la PC del manager. El informe dice `VEREDICTO: APROBADO`, con estas cifras:

| Prueba | Resultado | Umbral |
|---|---|---|
| CPU sostenida (peor ventana de 5 min) | 17.5 % de la máquina (2.80 de 16 hilos; media 15.7 %) | ≤ 25 % |
| Fotogramas perdidos | 0 duplicados + 18 descartados de 215,292 | < 0.5 % |
| Desfase audio/video al final | −25 ms (al principio −4; mayor 77) | < 100 ms |
| Memoria | 1810 → 1829 MB, máximo 1865 (+10.0 MB/h, +0.6 %) | ≤ 5 %/h |
| Condiciones | 3 h completas, 0 reinicios, cocina activa | |

Antes de empezar el reloj, el arte (106 archivos) y las escenas (46) coincidían con su manifiesto, la página mostraba «EN VIVO» con `errores: []`,
`avatar_listo: true` y `fondo.sonando: true`, y el desfase calibrado con esta página fue −36 ms.

- **Salvedad: la página dejó de reportar su estado hacia los 57 min** (16:18:38) y no volvió: `edad_ms` valía 244,794 a las 16:22 y 7,742,228 en la
  foto final, con la escena en «EN VIVO». Ninguna medida del informe mira eso, así que no se sabe si la página siguió dibujando o solo dejó de reportar.
  Causa probable, sin probar: `reportar()` espera un `fetch` sin tiempo máximo y una sola petición colgada deja `enVuelo` en `true` para siempre
  (vtshow-engine #65). En vivo, el Conductor vería la escena como caída. **La aprobación del hito 3 queda condicionada a repetir la corrida con la página corregida**, con
  los mismos umbrales.
- **Lo medido es la escena EN VIVO quieta**: sin nadie hablando ni cantando y sin las otras escenas (video, canto; #30).
- La primera calibración de 5 min murió sin informe porque una tarea programada de reconstrucción del pod recreó el contenedor a las 15:10:51, antes de
  empezar el reloj; se repitió y no afectó la corrida de 3 h (el contenedor no se recreó después).

## Las escenas y el avatar dentro del pod (hito 3) (2026-12-17)

El pod transmite el show de un personaje: `despliegue/pod/compose.escenas.yaml` + `vtshow escenas servir`. Guía y lo que no
se probó: `docs/pod-pc.md`, «Las escenas y el avatar de un personaje dentro del pod».

| Tema | Decisión | Por qué |
|---|---|---|
| Un compose que se suma, no uno nuevo | `compose.escenas.yaml` solo agrega variables y montajes al servicio `pod`; el compose del hito 2 queda igual y sigue siendo la medición con la página de prueba | La medición de 2 h y su calibración son de ese pod; las escenas son opcionales y exigen variables (`VTSHOW_PERSONAJE`, `VTSHOW_ARTE_HOST`) en vez de adivinarlas |
| Solo `datos/arte`, nunca `datos/` | Se monta únicamente la carpeta del arte, en solo lectura | `datos/` lleva las bases, la voz y las API keys; el pod muestra páginas web y no tiene por qué verlas |
| Las canciones entran por su carpeta, y solo ella (#25, 2026-12-17) | Se monta solo `datos/personajes/<slug>/canciones` en solo lectura, con la variable obligatoria `VTSHOW_CANCIONES_HOST` (mismo patrón que `VTSHOW_ARTE_HOST`, `create_host_path: false`), en `/datos/personajes/<slug>/canciones`: justo donde el servidor del avatar ya busca el audio, porque la `ref` de la fila es relativa a la carpeta del personaje (`canciones/…`). La página sigue bajando cada archivo por `/audio/<ref>` y verificando su SHA-256 antes de tocar | La cocina y el pod están en la misma PC: montar la carpeta que la cocina ya deja es lo directo, y bajarlas por la API del NAS agregaría una pieza para algo que ya está en el disco. Nunca `datos/` entera ni la carpeta del personaje entera (ahí va también la voz). Sin esa carpeta el pod no canta, así que es obligatoria como el arte |
| Si falta una ruta, no arranca | Los montajes llevan `create_host_path: false` | Con la opción por defecto Docker crea una carpeta vacía donde falta la ruta, y el pod transmitiría una escena sin arte como si nada |
| El arte se verifica al arrancar | Nada nuevo: `vtshow escenas servir` compara cada archivo con su SHA-256 y no se levanta con uno que falta o cambió; lo nuevo es que el motivo del arranque fallido del pod **trae las últimas 20 líneas del registro de la pieza** | El pod que Docker reinicia solo no deja tiempo de entrar a buscar la causa; la causa real (un archivo de arte) estaba solo en `escena.log` |
| La marca de desfase va por defecto | `VTSHOW_POD_ESCENA_URL` = `http://127.0.0.1:8773/?medir=1` | Hoy el único uso del pod es medirlo (el destino tiene que ser local); sin la marca el veredicto queda «no concluyente». Para ver el show sin destello ni pitido se quita del `.env` |
| `vtshow escenas ir` | Pide una escena al show que ya sirve y espera a que **la página** la reporte (reporte de menos de 3 s). Código 0 / 1 / 2 | Hace falta para medir con el avatar en pantalla (el show abre en la escena `inicial`) y para revisar las escenas en el stream; una orden mandada no es una orden cumplida |
| Sin registro de accesos | `escenas servir` corre uvicorn con `access_log=False` | La página reporta su estado cada 250 ms: en un pod que lleva horas al aire son ~4 líneas por segundo que nadie lee y llenan el disco del contenedor |
| Sin puertos publicados | El show (8773) y el avatar (8772) siguen en 127.0.0.1 dentro del pod | No llevan tokens (igual que antes); cuando algo de fuera tenga que mandarle órdenes (el Conductor, hito 5-6) se decide cómo, con autenticación |

**Pruebas.** Con arte de mentiras (un personaje de ejemplo con sus escenas y su avatar de 40 estados, todo generado, con manifiestos
reales): el e2e (`pruebas/test_pod_escenas_e2e.py`: Xvfb, PulseAudio, Chromium, FFmpeg y MediaMTX de verdad) mira cada capa de la escena en
una captura del stream, la música sin silencios, el desfase medible, el cambio de escena, la caída del servidor y el arte incompleto o
cambiado; las comprobaciones de la imagen y de la página se prueban a sí mismas (`pruebas/test_pod_escenas_comprobaciones.py`) y las reglas
del compose y del arranque se rompen a propósito (`pytest -m mutacion pruebas/test_pod_mutaciones.py`). En el CI de la imagen
(`pod.yml`) lo mismo con Docker de verdad, más: el Chromium de la imagen reproduce webm (vp8 y vp9), mp3 y mp4 con H.264 y AAC, y una ruta de arte
que no existe no se crea vacía. El canto desde la carpeta montada aparte se prueba en el mismo e2e (#25): una canción de mentira
(mezcla sin silencios, SHA-256 válido) suena entera dentro del pod y una mezcla alterada en el disco no suena, porque su SHA ya no es el del plan.
**Sin medir ni probar con el arte real.** Con el de verdad (los archivos de las 16 escenas, un modelo de 133 capas, un videoclip de reacción
con sonido) falta: CPU/memoria/fotogramas con esta página (las mediciones de 2 h y de 3 h fueron con la de prueba), lectura desde una carpeta de Windows
montada en Docker Desktop (el show manda `no-cache`: Chromium revalida cada imagen), y la letra del karaoke (en Linux, la del sistema). **Nada de esto está aprobado.**

## Pendientes de verificar antes del primer stream real

- Los nombres reales de las escenas de OBS en `personajes/pixela/escenas.yaml`.
- El resto de la Biblia de Pixela: personalidad pública, canon de stream, módulos, tarjetas, ejemplos y gustos (ver `personajes/pixela/biblia/LEEME.md`).
- ~~Los *scopes* exactos de EventSub para canjes de puntos y mensajes retenidos por AutoMod (hito 5).~~ Verificados el 2026-12-20 contra la documentación oficial de EventSub: ver «Ingesta de Twitch: eventos del #33».
- Que OpenAI responda como supone el falso (ver «Cerebro con OpenAI»): `vtshow cerebro probar --completo` con la key real.
- Meta: probado con su key real el 2026-12-17 (200, caché, esquema); falta ver dónde viene el razonamiento en `usage` y el `finish_reason` de un rechazo (ver «Meta (Muse Ember) como segundo proveedor»).
- **Hito 2:** la primera medición de 2 horas (16 dic) **no aprobó** por mi regla (memoria +13.5 %/h, que en realidad es un escalón único de +133 MB y luego 80 min planos; cocina activa 46 % de las muestras). La de 3 h (17 dic, 11:06 a 14:07 hora de México) **aprobó** con la página de prueba (ver «Resultado de la medición de 3 h»); con la página real del avatar (17 dic, 3 h) también **aprobó, con salvedad** (la página dejó de reportar a ~57 min; ver «Resultado de la medición de 3 h con la página real»); **repetida el 21-22 dic con la página corregida: aprobada, sin congelamiento** (ver «Resultado de la medición de 3 h con la página real, repetida (2026-12-21/22)»).

## Servidor MCP para Muse (2026-12-16)

`vtshow mcp`: el puente del manager por MCP, publicado por un túnel de Cloudflare.

| Tema | Decisión | Por qué |
|---|---|---|
| Capa delgada | Cada herramienta es una ruta de la API, llamada con el token que trajo Muse. El MCP no guarda permisos: los alcances, las reglas (409) y la confirmación del riesgo alto son los de la API | Una sola fuente de permisos: no hay una copia que se desalinee |
| Proceso aparte | Servicio `mcp` en el compose, sin puertos; solo el túnel llega a él. La API sigue privada (tailnet) | Lo que se publica en internet es lo mínimo |
| Transporte | HTTP streamable sin estado con respuestas JSON, SDK oficial de MCP (`mcp>=2.3,<3`): habla desde 2024-11-05 hasta 2026-07-28 | Muse puede usar cualquier versión; sin estado aguanta reinicios y el túnel |
| Autenticación | `Authorization: Bearer <token de muse>`; el MCP lo valida contra `GET /v1/yo` antes de todo. Sin token o falso: 401 | Los mismos tokens de la API, sin OAuth por ahora |
| Riesgo alto | `comando` deja el alto «esperando_confirmacion»; `confirmar_comando` (marcada destructiva) lo ejecuta. Las instrucciones del servidor le dicen a Muse que confirme solo con el sí explícito del manager | Es la regla de la API; el MCP no la puede saltar |
| Comandos | Una herramienta `comando` con el catálogo y sus argumentos en la descripción (`comandos.ARGUMENTOS`), no 24 herramientas | Menos ruido para Muse; una prueba revisa que los argumentos sean los que lee el código |
| Idempotencia | `clave` opcional: si Muse reintenta con la misma, no se repite; sin ella se genera una nueva | Un modelo no siempre recuerda claves |
| Personaje | Si el token es de uno solo, se usa ese; si es de varios, la herramienta pide `personaje` | Listo para un segundo personaje |

**Suposición por confirmar:** que Muse se conecta a servidores MCP remotos por
URL con un token fijo en la cabecera. Si solo acepta OAuth, hay que agregar un
servidor de autorización delante (o Cloudflare Access) sin cambiar las herramientas.

## Cerebro con OpenAI (2026-12-16)

El Cerebro es un cliente más de la API: lee el contexto, pide una línea a OpenAI y la propone. El Núcleo sigue
validando todo (filtro, formato, largo, repetición, frecuencia de tarjetas, emoción); el modelo no tiene más poder
que antes.

| Tema | Decisión | Por qué |
|---|---|---|
| Modelo | `gpt-6-luna` por defecto, configurable en `cerebro.yaml` (con su tabla de precios y su fecha) | `gpt-4o-mini` se apaga el 2027-01-14 y `gpt-5-mini` el 2026-12-11 (documentación de OpenAI consultada el 2026-12-16). Cambiar de modelo es editar un YAML |
| API | Respuestas (`POST /v1/responses`), `store: false`, salida `json_schema` estricta, `max_output_tokens`, `prompt_cache_key` | Lo que dice el personaje no se guarda en OpenAI; la salida estructurada evita parsear texto libre |
| Prompt | Mensaje `developer` fijo (la Biblia por capas en orden de autoridad) y mensaje `user` variable | La caché de OpenAI exige el mismo prefijo: lo fijo va primero y no cambia con el reloj ni entre turnos y redacciones |
| Nunca en vacío | Sin mensajes, tema del manager ni línea que seguir no hay llamada; el mismo trabajo (su «firma») no se pide dos veces; un mensaje se intenta a lo más 2 veces y luego se ignora; un tema, a lo más cada 10 min | El 2026-12-14 el Cerebro llamó 8,515 veces sin nada que decir (≈ $8.50 de $50) |
| Presupuesto | Tope diario ($1) y mensual ($15), 15 llamadas por minuto y 500 por hora. Antes de cada llamada se pregunta al Núcleo con la cota de lo que costaría (sin caché y con toda la salida); llegar al tope ya es no poder gastar. Avisos al 80 % y al tope | El que gasta no es el que decide si puede: el límite vive en el Núcleo, aunque el Cerebro falle o se reinicie |
| Libro del gasto | `consumo_llm`, solo se agrega; el Núcleo calcula el costo en micro-USD, siempre redondeado hacia arriba. Cada intento HTTP queda anotado, también los que fallan, sin texto de nadie | Un costo subestimado deja pasar de más; un libro editable no sirve para auditar |
| Un intento por llamada | Sin reintentos dentro de una llamada: el siguiente ciclo es el reintento | Un bucle de reintentos con un error constante es como se gasta de más |
| Corta-circuito | 4 fallas seguidas abren el circuito con alarma crítica, pausa de 60 s que se duplica hasta 15 min; una key mala o sin saldo (401/403/404/cuota) abre de golpe por 15 min; un éxito lo cierra y resuelve la alarma | Si OpenAI cae no se insiste; las frases de respaldo cubren la voz |
| Memoria de streams | SQLite FTS5 (`unicode61`, sin acentos), sin vectores, con k = 3 y topes por caracteres. Se importa por bloques: los términos protegidos pasan a «el manager», se quitan URLs y correos, se excluyen DMs y claves, y solo entran las secciones de stream | La Biblia dice que no es un RAG de vectores; sin servicio extra que cuidar. Lo que no se puede decir nunca llega al modelo |
| La key | `datos/secretos/openai.yaml` (0600) o `OPENAI_API_KEY_FILE`; nunca variable de entorno plana, nunca en el repo, en logs, en alarmas ni en el libro. El objeto `Llave` no se imprime, copia ni serializa; los logs pasan por un filtro que la tacha | Una key filtrada se paga; el chat y los logs son lo primero que se comparte al pedir ayuda |
| Pruebas | OpenAI falso que exige el contrato de la API (llave, modelo, esquema estricto, `store: false`, tope de salida) e inyecta fallas; mutaciones (`pytest -m mutacion`: se rompe cada regla y su prueba debe fallar) | Una prueba que nunca ha fallado no demuestra nada |

**Verificado contra la API real (17 dic, una llamada; 22 dic, precios y caché contra la documentación de OpenAI)** (issue #36):
la API responde 200 con la key real; los campos de uso son `input_tokens`, `input_tokens_details.cached_tokens`,
`input_tokens_details.cache_write_tokens` (+ `cache_write_tokens_details`), `output_tokens`,
`output_tokens_details.reasoning_tokens` y `total_tokens`; `gpt-6-luna` aceptó el esquema estricto con el esfuerzo de
razonamiento pedido y devolvió una acción válida. El costo que calculó el Núcleo (0.000864 USD con 8 241 de entrada y 79 de
salida) coincide con la fórmula de entonces.

**La diferencia que apareció (22 dic): escribir en la caché se cobra aparte.** El falso (y el cliente) solo conocían `cached_tokens`.
La documentación de OpenAI (página de precios, página del modelo y guía de caché) dice que lo que la API **escribe** en la caché del
prompt se cobra a **1.25×** la entrada normal con la vida por defecto de 30 min (`prompt_cache_options.ttl: "30m"`; con `"12h"`, 2.5×; aquí
no se pide), que `input_tokens` incluye lo leído (`cached_tokens`, 0.1×) y lo escrito (`cache_write_tokens`), y que cada token
de entrada se cobra a una sola tarifa (no es un cargo adicional). Hasta entonces el Núcleo contaba lo escrito como entrada normal:
el gasto contra los topes quedaba corto en un 25 % de lo escrito (en la llamada del 17 dic, el costo anotado fue 0.000864 USD; si todo
lo escrito se cobró a 1.25×, lo real era mayor). Ahora: `Precio.escritura` (si el yaml no la pone vale 1.25× la entrada, para no
subestimar con paquetes escritos antes), el libro anota `escritos_tokens` (migración 0011), el costo suma lo escrito a su
tarifa, la cota por llamada supone toda la entrada escrita, y el falso devuelve `cache_write_tokens` (lo no leído de la caché que cabe
en bloques de 128 se escribe). Los precios de `gpt-6-luna` (0.10 / 0.01 / 0.50, escritura 0.125 USD por millón) se confirmaron en la
página de precios de OpenAI el 22 dic (`precios_al`); `gpt-4o-mini` ya no aparece en ella y se apaga el 2027-01-14.

**Verificado el 2026-12-22** (issue #36, con la key real en el NAS): la corrida completa de `vtshow cerebro probar --completo`
(perfil `gpt`, dos llamadas reales, las dos con http 200) dio los números que faltaban. La primera llamada: 8 494 tokens de entrada,
0 leídos de la caché y 8 491 escritos en ella, 82 de salida, costo 0.001103 USD. La segunda: los mismos 8 494 de entrada, con 8 491
leídos de la caché (99.96 %), 82 de salida, costo 0.000127 USD (unas 8.7 veces menos que la primera). Costo total de la corrida:
0.001230 USD. La forma de `cache_write_tokens_details` ya es conocida: trae `ttl_12h_tokens` y `ttl_30m_tokens` (el cliente no la
usa; `probar` solo imprime sus nombres).

**Sigue sin verificar:** las dos llamadas de `--completo` mandan el mismo mensaje, así que la segunda mide la caché de una repetición
exacta y no cuánto se escribe de nuevo cuando cambia la parte variable de un turno; ese gasto sigue sin medirse (el libro anota los
`escritos_tokens` de cada llamada, así que un show de verdad lo dirá). El razonamiento vino en 0 (`reasoning_tokens`), así que la
corrida no muestra si va dentro de `output_tokens` o aparte. Tampoco se probó cómo responde un rechazo del modelo (#37 cubre el de
Meta) ni si conviene `prompt_cache_options` explícito para escribir solo lo fijo.

## Meta (Muse Ember) como segundo proveedor del Cerebro (2026-12-16)

Pedido del manager: poder cambiar entre GPT y Muse Ember y probar los dos. Se hizo con **perfiles** en `cerebro.yaml`
(`perfil: gpt` / `perfil: ember`), no con un segundo Cerebro: el prompt, el presupuesto, el corta-circuito, el libro del
gasto, la memoria y las reglas del Núcleo son los mismos; solo cambia el cliente HTTP (`cliente_openai.py` /
`cliente_meta.py`, los dos con `armar()` e `intentar()`) y la key. Fuente: documentación oficial de Meta
(`dev.meta.ai`, páginas de estructurado, caché, errores, precios y autenticación; precios vigentes al 2026-12-16).

| Tema | Decisión | Por qué |
|---|---|---|
| Cambiar de LLM | `perfil:` en `cerebro.yaml` y reiniciar; los campos del perfil pasan por encima de los de arriba. Todos los perfiles se validan al cargar el paquete | El día del cambio no debe ser el día que se descubre que el perfil está roto. Un nombre mal escrito dentro de un perfil es un error (con Meta, un `razonamiento` perdido sería el máximo) |
| Probar el otro | `vtshow cerebro probar --perfil ember` y `--todos` (cada perfil, salta el que no tenga key) | Comparar texto, costo y caché sin tocar el que está en uso |
| Topes | Los mismos y compartidos: lo gastado con OpenAI cuenta para Meta y al revés | Cambiar de proveedor no puede reiniciar el tope del día |
| API de Meta | Chat Completions (`POST https://api.meta.ai/v1/chat/completions`), la mejor documentada. `response_format` json_schema estricto, `max_completion_tokens`, `reasoning_effort`, `prompt_cache_key` | Meta también ofrece Responses y Messages; no se usan |
| Diferencias que dan 400 | `max_completion_tokens` (no `max_output_tokens`), sin `store`, sin `stop`/`n`/`frequency_penalty`/`text`/`input`, `reasoning_effort` nunca `none` | El servidor falso de Meta las exige igual que la API |
| Razonamiento | Siempre explícito (`low`); `none` y null no pasan la validación con Meta | Sin mandarlo Ember piensa al `max`: lento, caro y puede dar 504 |
| Tope de salida de Ember | 1 200 tokens (500 en gpt) y 30 s de espera | El razonamiento cuenta dentro del tope: con 500 se podría acabar pensando. Cuesta menos de $0.0005 por llamada en el peor caso |
| Nulos del esquema | `anyOf: [{type, ...}, {type: null}]` en la petición a Meta; OpenAI conserva la unión de tipos | Meta documenta `anyOf` bajo la raíz y no menciona la unión con null |
| Errores | 401, 402 (sin saldo o facturación), 403 y 404 (modelo) abren el circuito de golpe 15 min; 429 respeta `Retry-After`; 500, 503 y 504 cuentan y a la cuarta se corta | Mismo criterio que con OpenAI. El texto del error nunca se copia, solo `estado:código` |
| Keys | `datos/secretos/meta.yaml` (0600) o `META_API_KEY_FILE`; la de un proveedor jamás se manda al otro. Se tacha lo que parezca `LLM_<n>_…` además de `sk-…` | Mismas razones que la de OpenAI |
| Compose | `cerebro` (OpenAI) y `cerebro-meta`, cada uno con su perfil de compose y montando solo su key; el que no coincide con el `perfil:` sale con 2 y no llama a nadie | Montar las dos keys en un contenedor no hace falta y una faltante rompería el arranque |
| Precios | `muse-ember-1.1` $0.07 / $0.002 / $0.35 y `muse-ember-1.0` $0.10 / $0.004 / $0.50 por millón | Página de precios de Meta, modo Standard (el contenido no se usa para entrenar) |
| Al aire | `limites.yaml` bloquea los nombres internos del proveedor y del modelo, y el prompt le prohíbe al modelo decir qué modelo es | Ni el proveedor ni el modelo se nombran al aire |

**Costo de la palabra suelta:** «Ember» y «Muse» sin acompañante bloquean también a un fan que se llame así (el
Cerebro reescribe sin el nombre o ignora ese mensaje). «Meta» sola NO se bloquea (es una palabra normal: «mi meta»);
«Meta AI» y «Meta Muse» sí. Si el manager prefiere lo contrario, es una línea de `limites.yaml`.

**Verificado con la key real** (primera prueba en el NAS, 2026-12-17, `vtshow cerebro probar --perfil ember --completo`,
costo $0.0008): la key `LLM_…` en `Authorization: Bearer` es aceptada; el esquema estricto con `anyOf` para los nulos
es aceptado (200, y la respuesta se entiende); `usage` trae `prompt_tokens`, `completion_tokens`, `total_tokens`,
`prompt_tokens_details.cached_tokens` y `completion_tokens_details.reasoning_tokens`; **`prompt_tokens` incluye lo
cacheado** (la misma entrada de 8 344 tokens salió con 0 y luego con 8 308 de caché) y la caché sí baja el costo
(de $0.000699 a $0.000085 con los precios de Ember 1.1: cuadra al centavo con la cuenta del código).

**Sin verificar contra la API real** (el falso solo comprueba que mi código cumple el contrato como lo entendí):

- Si `completion_tokens` incluye los tokens de razonamiento. La prueba solo mostró los NOMBRES de los campos; ahora
  `probar` imprime también los conteos y dice dónde viene el razonamiento. Mientras tanto el cliente se cubre en los dos
  casos: si el total demuestra que el razonamiento va aparte (total = entrada + salida + razonamiento), lo suma a la
  salida; si ya viene dentro, no lo cuenta doble. En la primera prueba, 327 tokens de salida para una frase corta
  sugieren que ya va dentro.
- Los valores de `finish_reason` fuera de `stop`/`length` y cómo responde un rechazo (`message.refusal` o
  `content_filter` están contemplados; cualquier otro valor se anota como `json_invalido`).
- Que el formato de la key (`LLM_<número>_…`) sea siempre ese: lo conocido sale de un ejemplo de su documentación y de
  la primera key real. Aunque no lo fuera, la key exacta se tacha por su valor.

## Voz (2026-12-16)

Hito 3, la voz: ElevenLabs con caché, y una voz local para probar sin keys. Código en `vtshow/voz/`,
`vtshow/adaptadores/voz.py` y `vtshow/api/voz.py`.

| Tema | Decisión | Por qué |
|---|---|---|
| Dónde se sintetiza | En el Núcleo (rutas `voz/*`, alcance `voz` del Conductor); quien reproduce recibe el WAV ya hecho | Lo decidido en el hito 1: la caché vive en un solo lugar y el pod queda tonto |
| Formato | ElevenLabs `mp3_44100_128` (MP3, 44.1 kHz, 128 kbps), decodificado a PCM al entrar con ffmpeg (la imagen del Núcleo lo trae instalado) | Decisión del manager en el #22 (2026-12-19): comparación ciega de 3 frases, 2 de 3 por el MP3, y cierre por lo técnico — pesa ~3× menos que el `pcm_22050`, cuesta lo mismo por carácter y no corta los agudos en ~11 kHz. Sin normalización de volumen: nadie oyó diferencia y la voz limpia sigue saliendo tal cual la entrega el proveedor |
| Modelo | `flash` es `eleven_flash_v2_5`, con `language_code` = `es` (multilingual_v2 no lo acepta y no se manda) | Es el modelo que hoy transmite |
| Voz por defecto | Sin key de ElevenLabs, sin el id de la voz o con `VTSHOW_VOZ=local`: voz local de pruebas (`espeak-ng` si está, si no un murmullo). Nunca sale a la red | Lo pidió el manager para probar en local sin keys |
| Que se note | La voz de pruebas viaja marcada (`de_pruebas`): cabecera, `voz estado`, y una alarma `aviso` `voz_de_pruebas` la primera vez que suena en el Núcleo | Que no se transmita con la voz chafa sin saberlo |
| Dónde viven los secretos | `datos/secretos/elevenlabs.yaml` (`api_key`) o `ELEVENLABS_API_KEY`; el id de la voz en `datos/secretos/<slug>.yaml` (`voz.secreto_voz_id`) | La key es de la cuenta y la voz es del personaje; ninguna entra al repo y `validar` lo revisa |
| Caché | Dos niveles: «limpio» (lo que entrega el proveedor, lo único que cuesta) y «fx» (esa voz con su filtro). Clave = SHA-256 de proveedor+voz+modelo+texto (y filtro, parámetros y `FX_VERSION`) | Lo ya dicho no se paga dos veces y reajustar un filtro cuesta cero, como en el reproductor de siempre |
| Caché sin sorpresas | el audio (`.mp3` o `.wav`, ver «Tope de la caché de audio») + su `.json` con SHA-256, largo y formato; se escribe en archivo temporal y se renombra, el `.json` va al final; lo que no coincide se borra y se pide de nuevo; no guarda el texto; `podar()` borra primero lo que se rehace gratis | Un audio cortado en disco sonaría cortado al aire; en la caché hay nombres de fans |
| Caché a 44.1 kHz (costo del #22) | El WAV cacheado a 44.1 kHz pesa el doble por segundo que el de 22.05 kHz, así que un mismo `max_cache_bytes` guarda la mitad de voz; el «~3× menos peso» de la fila «Formato» es solo de la descarga (MP3 contra `pcm_22050`), no de la caché. Además, como el formato entra en la `huella`, cada línea ya cacheada se vuelve a sintetizar y pagar **una sola vez** tras el despliegue del #22. **Tope vigente (#128, 21 dic):** 2 GB por personaje (ver «Tope de la caché de audio» abajo); el manager lo cambia cuando quiera. | La caché era WAV decodificado, no el MP3 descargado; anotarlo evita contar el ahorro de descarga como si fuera también de disco. **Superado el 22 dic (#128):** el `limpio` de ElevenLabs ya se guarda como el MP3 que llegó |
| Nada se corta | El proveedor se acepta solo si el audio dura al menos 30 ms por letra y no es silencio (si no, se reintenta); `ClienteVoz` exige que el SHA-256 y la duración que manda el servidor coincidan; `estado()` dice «terminado» hasta el último milisegundo; solo `detener()` interrumpe, y solo lo llama el Conductor al interrumpir una tarea | Regla del manager: ninguna frase ni canto se corta |
| Una vez por clave | `VozReal.reproducir` no vuelve a empezar una clave que ya suena o ya sonó | Un Conductor que se reinicia pregunta primero (`estado`) y nunca repite una frase |
| Si ElevenLabs falla | 3 intentos (0.5 s y 1.5 s de espera) para 429, 5xx y red caída; sin reintento para key rechazada o petición inválida. Si no se logra, la línea suena con la **voz local de respaldo** (decisión del manager, #23): el audio de respaldo se guarda con la clave de la voz local, nunca con la del proveedor (al volver, la línea se le pide a la voz real), el `Dicho` lo marca (`de_respaldo`), el estado cuenta caídas y líneas con respaldo, y el Núcleo levanta la alarma `voz_en_respaldo`. Si también cae la local, la línea falla con su código como antes | El manager decidió (2026-12-18) que el default ante una caída a media transmisión es el TTS local: mejor la voz chafa que el silencio |
| Voz sonidera | `grave_eco` con los parámetros de `emociones.yaml` tal cual: remuestreo a 0.40 y vuelta a la duración original (tono grave a velocidad normal), eco de 0.08 y 0.03, ganancia 1.9 recortada a ±31000. Orden: tono, eco, ganancia | Es la voz aprobada el 2026-12-12; el orden y el recorte son los del reproductor de siempre |
| Volver a la duración | Se alinea la onda de cada ventana con la anterior (WSOLA). El reproductor de siempre traslapaba ventanas sin alinear | Sin alinear, las ventanas se restan entre sí y el 0.40 se deshace (medido: 66 Hz en vez de 80 Hz) |
| Cola del eco | El audio dura la frase más el último retardo de eco; no se recorta | Ninguna frase se corta, tampoco su eco |
| Filtros de la Biblia | `grave_eco`, `aguda` (sorpresa, 1.16) y `robotico` (cibernética); un filtro o parámetro que no existe es un error de `vtshow validar` y de la API (422) | Un «tonos» mal escrito dejaría la voz sin su filtro aprobado y nadie lo notaría |
| Pronunciaciones | `voz.pronunciaciones` en `personaje.yaml`: palabra o frase entera, sin mayúsculas, en el orden escrito; no toca `@usuarios`, links ni dominios (`stream` cambia, `@stream` y `twitch.tv/stream` no). Solo cambia lo que va a la voz: el texto que se ve queda igual. Entra en la clave de la caché | Es el filtro R18 del sistema actual, ahora en datos del personaje y no en el motor |
| Receta de Pixela | `voz.ajustes` (estabilidad 0.50, similitud 0.90, estilo 0, potenciar hablante, velocidad 1.0), `flash`, español forzado, sin pitch ni ecualizador, tal cual la fijó el manager (2026-11-25). Van en la petición como `voice_settings` y entran en la huella de la caché; sin `ajustes` vale lo que la voz trae guardado en ElevenLabs | Cambiar un ajuste es otra voz: no se sirve audio pagado con los de antes |
| Volumen | La voz limpia sale **tal cual la entrega el proveedor**: sin ganancia, sin normalizar, sin recorte (lo cuida una prueba, también desde la caché). `vtshow voz medir` compara audios con el «RMS de la voz» (solo ventanas de 20 ms con voz), no con el RMS del archivo | Lo medido en el primer stream de prueba (RMS 0.31 de un «Hola» contra 0.09 de la muestra aprobada) comparaba una palabra con una frase de 6.5 s donde la mitad es pausa. Medidas con la misma regla, las 5 muestras de Flash aprobadas dan entre -17.6 y -13.2 dBFS de voz con picos de -1.4 a -0.3 dBFS: ElevenLabs entrega fuerte y sube con el contenido. Normalizar sería recalibrar el audio que el manager ya calibró, así que no se hace sin que él lo oiga |
| Conductor | Si la voz no puede, una línea simple falla con «la voz no pudo decir la línea: <código>»; un paso de receta se reintenta y, si no, falla con alarma y regresa a EN VIVO | Nunca «sigue como si nada» |
| Simulación | `vtshow simular --voz local` pasa cada línea por la capa de voz real (con la voz de pruebas) y revisa que nada se cortó, que cada audio sonó lo que dura y que los filtros son los del personaje | Es la prueba de que el conjunto funciona, no solo cada pieza |

**Supuestos por confirmar:**

1. **Retardos del eco.** El manager aprobó las ganancias 0.08/0.03; los retardos no estaban escritos. Se usan
   250 y 500 ms (la cola de 0.5 s que midió el reproductor de siempre). Se cambian en `emociones.yaml` con
   `eco_retardos_ms` sin tocar código.
2. **El filtro `robotico`** no tenía definición: es una modulación de 50 Hz mezclada al 60 %, inventada. Afinarla a oído.
3. ~~**Fallar antes que degradar.**~~ Resuelto por el manager (#23, 2026-12-18): si ElevenLabs cae a media
   transmisión, el default es la voz local de respaldo (ver la fila «Si ElevenLabs falla»).
4. **30 ms por letra** como piso de un audio completo (una voz normal dice unas 60). Si una voz muy rápida lo
   dispara, se baja en `proveedores.MS_MINIMOS_POR_LETRA`.
5. **Voz local `es-419`** de `espeak-ng` para `es-MX`.
6. ~~**Formato `pcm_22050`** en vez del `mp3_44100_128` de la receta.~~ Resuelto por el manager (#22, 2026-12-19):
   la comparación ciega de 3 frases en los dos formatos salió 2 de 3 para el MP3 y el cierre fue técnico
   (ver la fila «Formato»). El formato es `mp3_44100_128`; el relleno del codificador MP3 agrega ~25 ms de
   silencio al inicio y ~20 ms al final (un tono de 1000 ms sale con ~1045 ms en total) y no se recorta,
   porque ninguna frase se corta. La boca sigue alineada porque su envolvente se mide del búfer real.
7. **Pronunciación de «7r5».** La tabla del sistema actual dice «siete erre cinco»; se portó tal cual aunque en el aire
   se le dice «manager». Solo suena si alguien escribe ese usuario. Quitarla es borrar tres líneas de `personaje.yaml`.
8. **Espacios dentro del nombre.** La tabla vieja aceptaba «7 r 5» y «nube canal» con cualquier separador; aquí solo
   cuentan las formas escritas en la tabla.

**Falta (no es de este hito):** la bocina del pod (PulseAudio) cuando exista el hito 2: `VozReal` ya le pide el audio al
Núcleo con `ClienteVoz`; solo falta su `Reproductor`. (Que el Cerebro precaliente la voz ya está hecho: ver «Precalentar
la voz desde el Cerebro».)

## Precalentar la voz desde el Cerebro (2026-12-17)

Pedido: que el personaje conteste más rápido y gaste menos. Hoy el audio se sintetiza cuando el Conductor llega a la línea
(ElevenLabs, medio segundo o más con la caché vacía). Ahora el Cerebro, al aceptarle el Núcleo una línea, le pide a la voz
`voz/precalentar` y el audio ya está en la caché cuando se necesita. Código en `vtshow/cerebro/precalentar.py`,
`vtshow/api/voz.py` y los ganchos de `trabajador.py`.

| Tema | Decisión | Por qué |
|---|---|---|
| Qué se precalienta | Cada línea aceptada: la de un turno (`proponer`) y la de una redacción (`redactar`). Nunca lo rechazado, nunca un «callar», nunca la respuesta por texto mientras canta | Solo se adelanta lo que sí se va a decir; una rechazada o un mensaje al chat no llegan a la voz |
| Con qué filtro | Ninguno: se pide el texto solo, que es la voz «limpia» (lo único que cuesta créditos). El filtro (sonidera, eco…) se aplica después en el Núcleo, gratis, y lo decide el Núcleo (puede degradarlo si hubo otro hace poco) | El Cerebro no puede saber el filtro exacto sin copiar reglas del Núcleo y, si se equivocara, se pagaría una voz que nadie usa. Probado: una línea con `grave_eco` llega «desde caché» sin llamar otra vez al proveedor |
| El mismo texto | Se pide letra por letra el mismo texto que el Núcleo aceptó (con los espacios normalizados, como hace la voz). La clave de la caché sale de ese texto ya con pronunciaciones | Si el texto cambiara una coma se pagaría la voz dos veces. La simulación lo comprueba: una línea precalentada nunca se sintetiza otra vez al decirla |
| No bloquea | En el servicio real, un hilo propio con una cola de 8: `pedir` solo encola. Si la voz tarda y la cola se llena, lo que sobra se descarta (esa línea se sintetiza al decirla, como antes) | Una redacción espera a la voz con una gracia de segundos (`improvisar.gracia_s`): precalentar no puede ser lo que la haga llegar tarde. En simulación y pruebas pide en el momento, para que sea determinista |
| No tumba | Todo error (voz caída, Núcleo sin responder, error mío) se traduce a un resultado y se cuenta en las métricas (`voz_*`); nada sube al trabajador. Ni siquiera una alarma que no llega | La línea ya está entregada cuando se pide precalentarla: lo peor que puede pasar es el comportamiento de antes |
| Topes propios | En `cerebro.yaml`, sección `voz`: 120 líneas y 15 000 letras por hora (ventana corrida), cola de 8. Cuentan lo que se pidió, aunque la petición falle (pudo gastar). Lo descartado por cola llena no cuenta | Una línea aceptada que nunca se dice es lo único que puede costar de más, y la simulación de 2 h (230 líneas/h, un estrés) los topa a mitad de camino sin una sola falla. Confirmado con el consumo real el 2026-12-21 (#24): en el show completo de 30 min con el Cerebro vivo se sintetizaron 17 276 caracteres (+3 455 créditos de ElevenLabs y $0.0228 USD de LLM), el tope original de 7 500 letras se alcanzó y la cobertura del precalentado fue 46 % (48/104 líneas); el de líneas (120) no cortó. **Decisión del manager (2026-12-21): el tope de letras sube a 15 000/h y el de líneas se queda en 120/h** |
| Corta-circuito | 3 fallas seguidas: se deja de pedir 2 min (hasta 30, creciendo), con alarma `aviso` «cerebro-voz-precalentar» al manager; al volver a salir bien se cierra. Lo que ya esperaba en la cola no se pide si el circuito se abrió mientras tanto. Una línea que la voz rechaza (sin letras) no cuenta como falla | Es el mismo patrón del corta-circuito del LLM; no insistir contra un ElevenLabs caído |
| Tope duro en el Núcleo | `voz/precalentar` con el alcance nuevo `voz_precalentar` (no con `voz`) tiene un tope duro de letras por hora, `voz.precalentar_max_caracteres_hora` en `personaje.yaml` (30 000 por defecto, el doble del de arriba). Lo que pasa del tope no se sintetiza: la respuesta dice `omitidas` y hay una alarma `aviso` `voz_tope_precalentar`; esas líneas se sintetizan al decirlas. El Conductor no tiene tope | Los topes del lado del Cerebro protegen de un Cerebro con un error; este protege de un token del Cerebro comprometido o de dos Cerebros: el dinero se cuida donde se gasta. En memoria (reiniciar el Núcleo lo borra) |
| Alcance mínimo | El cliente `cerebro` gana `voz_precalentar`: solo `POST voz/precalentar`. No pide audio (`voz/audio`) ni ve el estado de la voz. `voz` sigue siendo del Conductor | Precalentar no necesita leer audio; un token del Cerebro no debe poder hacerlo |
| Tokens viejos | Los tokens guardan sus alcances al crearse: uno del Cerebro anterior a esto NO gana el alcance. Recibe 403; el Cerebro lo avisa una vez (alarma `info`), deja de intentar y todo sigue como antes. Se activa creando un token nuevo (`docs/despliegue-nas.md`) | No ampliar en silencio lo que un token puede hacer |
| Apagarlo | `voz: {activo: false}` en `cerebro.yaml` | Un interruptor, sin tocar código |

**Verificado con el servicio real (2026-12-21, show de prueba de 30 min en el NAS, #24):** con ElevenLabs de verdad,
la línea que alcanza a quedar lista antes de que el Conductor la pida suena en 3–18 ms, contra ~400 ms de una línea
corta y ~630 ms de una de show al sintetizarla al pedirla, y no vuelve a llamar al proveedor: 48 líneas
precalentadas, 48 aciertos de caché y 0 llamadas extra por ellas. De lo precalentado se dijo casi todo: 44 de las 48
sonaron desde la caché y 4 nunca se pidieron (~590 caracteres, ~3 % de lo sintetizado en la corrida). A ritmo de show
en vivo el ahorro de tiempo casi no se ve, por dos cosas medidas: el precalentador es un solo hilo y las redacciones
entregan las líneas en ráfaga, así que el Conductor suele llegar con la síntesis de su línea aún en curso y espera
al candado de esa clave (aceptada → audio listo: mediana 699 ms desde caché contra 641 ms sin precalentar); y el
tope de caracteres del precalentador (7 500/h) se alcanzó en el show (55 pedidos fuera por `voz_tope`), con cobertura
de 48 de 104 líneas sonadas. Los topes se quedan como candado de gasto (en el show mandó el de caracteres, no el de
120 líneas/h); subir el de caracteres es la palanca si se quiere más cobertura.

## Decisiones del manager del 2026-12-16 (respuestas a las preguntas abiertas)

| Tema | Decisión | Dónde queda |
|---|---|---|
| `vaciar_fila` | Baja de riesgo alto a **medio**: se ejecuta y Muse avisa. Siguen en alto `olvidar_persona`, `cortar_stream` y `autorizar_autonomia` | `comandos.CATALOGO`; `test_comandos.py` |
| Ritmo del chat | Confirmado: tranquilo con 3 mensajes/min o menos, concurrido con 10 o más | `personajes/pixela/biblia/biblia.yaml` (`ritmo`) |
| Espera a la redacción | Confirmado: 2.5 s antes de usar el respaldo | `gracia_s` en `vtshow/personajes/biblia.py` |
| Comentario tras la canción | Confirmado: 90 caracteres | `personajes/pixela/recetas/cancion.md` (`[largo: 90]`) |
| Historial con el nombre real del creador | Reescrito el 2026-12-17 (`git filter-repo`): el nombre de pila del creador pasó a «el manager» en prosa y a un nombre ficticio en fixtures, y los commits van con el autor `7r5` y su correo `noreply` de GitHub; las ramas abiertas se rebasaron sobre el historial nuevo | `pruebas/test_personajes_externos.py`, historial de `main` |
| Personajes reales fuera del repo | El motor trae la plantilla y un personaje de ejemplo (`pixela`, inventado); la Biblia, los prompts, los límites y el arte de un personaje real viven en su propio repo privado y se cargan con `VTSHOW_PERSONAJES` | para que el motor pueda ser público sin mostrar cómo funciona un personaje por dentro; `despliegue/compose.yaml` (`VTSHOW_PERSONAJES_HOST`), `docs/despliegue-nas.md` |
| Personajes reales ignorados por git (2026-12-17, #68) | `.gitignore` ignora todo `personajes/` salvo `_plantilla/` y `pixela/`: una carpeta de personaje real en el clon del motor ni se ve con `git add .` | `pruebas/test_gitignore_personajes.py` (`git check-ignore`) |

## Escenas web (hito 4) (2026-12-16)

1. **Copia, no rediseño.** el manager pidió copiar lo que tienen las escenas actuales de OBS: se usan sus
   coordenadas (1920×1080), sus capas en el mismo orden, sus páginas, stickers, música y transición.
2. **Una sola página para todas las escenas**, no una navegación por escena: así el avatar, el chat y las
   páginas persistentes siguen vivos y la transición tapa el cambio. `/escena/<id>` es para revisar una.
3. **Los nombres de escena son los de OBS.** Tres de `escenas.yaml` no coincidían con la colección real
   («YA CASI ESTAMOS EN VIVO», «DESPEDIDA», «DIFICULTADES TÉCNICAS»): quedaron «YA COMENZAMOS», «GRACIAS» y
   «DIFICULTADES TECNICAS».
4. **Nada binario en el repo**, tampoco las láminas (pueden traer nombres de fans): manifiesto con SHA-256 y
   los archivos en `datos/`, como el arte del avatar.
5. **No se hicieron** la encuesta propia (cancelada), la piñata (de única vez), el dueto con Nube (fuera de los
   hitos), las alertas de StreamElements ni la captura del juego. Ver [`escenas.md`](escenas.md).

## El Conductor dentro del pod (issue 26) (2026-12-18)

1. **Un comando, `vtshow conductor`.** Arma `ClienteHttp` (la fila) + `VozReal` (`ClienteVoz` + un
   `ReproductorPod`) + `EscenaWeb`/`AvatarWeb` contra el show del propio pod (`127.0.0.1:8773` y `:8772`) y
   corre el mismo `Conductor` de la simulación: el motor no cambia, cambia el cableado. Vive en
   `vtshow/conductor/servicio.py`, como el Cerebro vive en `vtshow/cerebro/servicio.py`.
2. **El reproductor del pod es la página.** `ReproductorPod` deja el WAV de cada línea en
   `<personaje>/voz/` (la raíz que el servidor del avatar sirve en `/audio/<ref>`, la misma de las canciones)
   y manda `hablar` con la `ref` y el SHA-256 de lo escrito; el fin de la línea se lee del estado que la
   página reporta (`voz_estado`), no de un reloj propio. Escritura atómica (tmp + renombrar): la página
   verifica el SHA-256 al bajar el audio, y un archivo a medias no debe poder sonar.
3. **El token entra como archivo, y el compose del repo no monta el secreto.** El Conductor solo acepta el
   token por `--token-archivo` (o `VTSHOW_TOKEN_CONDUCTOR` fuera del pod): el comando del supervisor lleva
   solo la ruta, el servicio tapa el token en los registros, y el pod no arranca al Conductor si el archivo
   falta o está vacío. El montaje del archivo (bind de solo lectura a `/run/secrets/token_conductor`) se
   hace con un compose propio del despliegue documentado en `docs/pod-pc.md`: ni la ruta de la máquina ni el
   archivo viven en el repo. En `compose.escenas.yaml` solo van las variables que no son el secreto y la
   carpeta `voz/` — la única de escritura del pod, porque es una salida del Conductor y nace vacía.
4. **El Conductor es la única pieza que el supervisor repone.** Las demás siguen tirando el pod al caer
   (una escena reiniciada a media canción sería peor que un pod caído), pero el estado del Conductor vive
   en la fila del Núcleo — lease, recuperación, «¿ya ocurrió?» — así que un proceso nuevo retoma sin repetir
   lo que ya sonó. Tope: 3 reinicios (`VTSHOW_POD_CONDUCTOR_MAX_REINICIOS`), cada uno registrado y contado
   en `pod.json`; agotados, el pod cae y `salud` lo reporta. Por defecto viene **apagado**
   (`VTSHOW_POD_CONDUCTOR=0`): un pod de medición sin NAS no lo puede alimentar, y un Conductor hambriento
   no debe tumbar una medición.
5. **Cantar se precarga y, en el pod, se espera más.** Al tomar la tarea, el Conductor manda
   `precargar` por cada paso `cantar` (la página baja la mezcla y verifica su SHA-256 mientras suena
   la presentación): eso es lo que quita el arranque en frío. (Antes se mandaba al empezar el paso
   `cantar` mismo, y así no adelantaba nada: la descarga era la misma espera, solo que contada como
   parte del paso.) La espera del arranque queda en la de escena (3 s) salvo que se pida
   otra con `espera_canto_ms`; el servicio del pod la pone en 3 s (`--espera-canto-ms`), medido con la
   red real (pod ↔ NAS) en #133.
6. **La API solo por la red privada.** `VTSHOW_API_URL` se valida al configurar el pod: esquema http/https,
   host local, IP privada o nombre de servicio sin puntos, y **sin credenciales en la URL**. El túnel de
   Cloudflare sigue publicando solo el MCP; el pod no publica ningún puerto nuevo.

**No verificado (es de #31, en la PC y el NAS):** el Conductor real contra el Núcleo real por la red
privada, el `espera_canto_ms` medido con esa red, y el pod completo conduciendo un show con el arte de
verdad. Aquí todo corre contra un Núcleo de mentira por HTTP (`pruebas/test_pod_conductor.py`).

## Cortar el stream: el corte se vigila y el pod tiene el suyo (issue #47) (2026-12-20)

El camino del corte ya existía (`cortar_stream`, riesgo alto → confirmar → `cerrar_ahora` → despedida →
sesión terminada); lo que faltaba era que el corte quedara **verificado, medido y con un respaldo local**:

1. **El Núcleo vigila el corte como vigila el show.** Mientras la sesión está en «cierre», el Programador
   sigue corriendo `salud.revisar`: un Conductor que muere a media despedida alarma por su latido igual que
   en vivo (antes el cierre no se revisaba y la sesión esperaba en silencio al tope de 15 min). Y una
   despedida que no termina en `CORTE_ALARMA_MS` (5 min) levanta su propia alarma crítica
   (`corte-sin-terminar-<sesión>`, sin duplicarse entre ticks y resuelta cuando el cierre acaba): la
   despedida sana tarda segundos, así que 5 min sin terminar es algo atascado, no un cierre lento.
   El tope duro de `CIERRE_MAXIMO_MS` (15 min) sigue cerrando la sesión pase lo que pase.
2. **El corte se mide, en la simulación y en el pod.** La simulación puede agendar el corte
   (`Escenario.cortar_en_ms`: comando + confirmación, el camino del MCP) y el reporte anota dos tiempos:
   de la confirmación a que **la voz se calla** — eso es la salida deteniéndose — y de la confirmación a la
   sesión terminada, que incluye la pausa de la escena de despedida que pida la receta (la de pixela: 120 s).
   Medido en la prueba de aceptación: la voz se calla a los **3.5 s** del corte y la sesión termina a los
   124 s (los 120 s de la pausa + la despedida). En el pod, el estado (`pod.json`) anota `corte_en_epoch` y
   `corte_ms`: cuánto tardó FFmpeg en detenerse desde que se pidió el corte directo.
3. **El pod tiene su propio corte, sin Núcleo ni Conductor.** Si aparece el archivo `corte` en la carpeta
   del corte, el supervisor detiene el pod entero en su siguiente vuelta (1 s) —a FFmpeg primero— y
   sale con código 0 y fase «cortado». Lo deja `vtshow pod cortar`, que solo necesita las carpetas (un
   botón de emergencia no depende de que el resto de la configuración valide). En el despliegue la
   carpeta del corte es un volumen de Docker: el archivo se deja y se quita también desde el host con
   `docker compose run` (ver el punto 5 y `docs/pod-pc.md`). Es el corte que queda cuando el Conductor
   o el NAS no responden, porque no pasa por ninguno de los dos ni por la red.
4. **Correcciones de la review de este PR (2026-12-20).** El corte del manager ahora detiene la salida:
   salta las canciones de cierre, interrumpe lo que suena y suspende la autorización de autonomía del
   turno (lo que el relé de #103 vigila para mandar a Twitch). El tope de 15 min y la alarma de corte
   atorado cuentan desde el corte / desde que la despedida se toma, no desde el fin programado ni desde
   encolar el cierre, y terminar la sesión (también por el tope) resuelve la alarma. Y el corte del pod
   sobrevive a los reinicios: un `corte` presente al arrancar impide transmitir hasta que el manager lo
   quite (`vtshow pod reanudar`), y el servicio del pod pasa a `restart: on-failure` para que una salida
   0 no reviva sola.
5. **Correcciones de la re-review de este PR (2026-12-20).** Suspender el turno ya no es revocar la
   semana: `suspender_turno` parte cada autorización alrededor del turno cortado (el resto de la semana
   sigue autorizada) y registra la suspensión en `suspensiones_turno` — esa es la señal explícita de
   «cortada» que el relé debe consultar para cortar de inmediato, distinta de un fallo de red
   (su exposición en `/autonomia` y la lectura del relé son de este PR: punto 7). El instante del corte se lee de la base (el
   `creada_en` de la suspensión del turno), no de la memoria del Programador: un reinicio del
   Núcleo a media despedida ya no reinicia el tope de 15 min. Y el archivo `corte` del pod se mueve a
   un volumen de Docker (`VTSHOW_POD_CORTE_DIR=/corte`): `vtshow pod reanudar` se puede correr con el
   contenedor detenido vía `docker compose run --rm --no-deps pod vtshow pod reanudar` (comparte el
   volumen; `docker exec` no corre en un contenedor detenido), y el servicio del pod vuelve a
   `restart: unless-stopped` — tras reiniciar la PC vuelve solo, y si hay corte pedido, arranca y
   lo ve sin transmitir (que se quede esperando en vez de salir con 0 lo cierra el punto 7).
6. **«Ninguna frase se corta» también tras una caída.** Nueva prueba: el Conductor se cae con una línea
   simple sonando (no una canción) y el siguiente la deja terminar — la línea se dice una sola vez y
   entera. Solo un corte pedido (interrumpir, silenciar, saltar) rompe una frase, como ya era la regla.
7. **Segunda re-review de este PR (2026-12-20).** Cuatro cierres:
   - **La suspensión dura hasta que la sesión termina, no hasta el fin programado.** Con un corte a un
     minuto del fin, al pasar el fin el tramo de autorización de después volvía a cubrir el instante y
     la suspensión dejaba de verse: el relé no cortaba nunca. `suspender_turno` ahora parte la
     autorización y registra la suspensión hasta `max(fin, corte + CIERRE_MAXIMO_MS)`.
   - **La señal del corte se expone en `/autonomia` (con #103 ya en main).** El endpoint de #103
     solo devolvía `vigente`/`hasta` y nadie consultaba la suspensión: ahora la respuesta suma
     `cortada: true` cuando hay una suspensión vigente, desde `Anfitrion.estado_autonomia`
     (`vigente`/`hasta`/`cortada`), y `AutorizacionApi` del relé la trata como negativa
     confirmada: corta en esa misma revisión, sin contar fallos. En la mezcla con #103,
     `escribir_estado` del pod conservó AMBOS: los campos `corte_*` de este PR y el
     `destino_efectivo` de #103.
   - **`unless-stopped` ya no borra la medición del corte ni entra en ciclo.** El arranque con un
     corte pedido ya no sale con 0 (Docker levantaba el mismo contenedor una y otra vez, y cada
     arranque reescribía `pod.json` con `corte_ms` en None): se queda esperando sin transmitir, el
     arranque relee el estado previo para conservar `corte_ms`/`corte_en_epoch`, y al quitarse el
     corte arranca la salida en el mismo proceso.
   - **La migración de suspensiones se renumeró a `0005`:** al mezclar con main, el `0004` del
     anfitrión ya era `0004_reprogramar_modo` (#27); ambas conviven y el esquema queda en 2.0.4.
8. **Tercera re-review de este PR (2026-12-20).** Un corte durante la espera al aire nunca cortaba
   la salida: la rama de `cerrar_ahora` para «al_aire_en_espera» no llamaba a `suspender_turno`, y
   `/autonomia` seguía dando `vigente: True, cortada: False` con el stream ya en la escena de
   espera. Ahora esa rama también suspende el turno, y `suspender_turno` acepta `aire_desde`: la
   suspensión y el hueco en la autorización empiezan en `min(aire_desde, inicio_programado)` —o en
   el instante del corte si es anterior—, no en el inicio programado, para que el tramo de antes
   no cubra la ventana al aire. Prueba nueva: corte en la escena de espera → `cortada: True` y
   `vigente: False` desde el corte y hasta que la sesión termina.
## La salida a Twitch del pod: un relé local con la clave fuera de FFmpeg (issue #96) (2026-12-20)

1. **FFmpeg transmite al relé, nunca a Twitch.** Su destino es `rtmp://127.0.0.1:<puerto>/app/PON-AQUI-LA-CLAVE`:
   el marcador ocupa el lugar de la clave en el argv y en los registros, y el relé (`vtshow/pod/twitch.py`)
   lo sustituye por la clave **a nivel de mensaje RTMP** (corrección de la review del PR #103, que
   demostró con ffmpeg real que la sustitución de bytes crudos corrompía el mensaje y solo tocaba el
   primer comando): parsea los chunks, reensambla el mensaje y reescribe el playpath en
   `releaseStream`, `FCPublish` y `publish` recalculando los largos AMF y de mensaje. La clave se lee una
   sola vez de su secreto montado y solo vive en la memoria del relé.
2. **La retención es solo el prefijo posible del marcador, con soltura por tiempo.** El intento
   anterior (#89) retenía siempre `len(marcador)-1` bytes y trababa el handshake RTMP; aquí se retiene
   como mucho la cola que es prefijo del marcador y se suelta si no llega nada nuevo en 0,5 s — con
   `select` sobre sockets bloqueantes, porque la review del #103 demostró que poner ese 0,5 s como
   timeout del socket también le aplicaba a `sendall` y una congestión de Twitch tumbaba la sesión.
   El sentido Twitch→FFmpeg también se filtra (clave→marcador, todas las apariciones) para que
   `ffmpeg.log` nunca la vea.
3. **Sin timeout heredado.** El timeout es solo de conexión; la sesión abierta queda sin timeout de
   lectura y con keepalive TCP (en #89 el `timeout=15` cortaba la sesión con Twitch callado).
4. **La autorización es la tabla `autorizaciones`, no un JSON a mano.** El Núcleo expone
   `GET /v1/personajes/<slug>/autonomia` (alcance de solo lectura `autonomia` —lo trae el token del
   Conductor y el del cliente `pod`; `observar` sigue valiendo para el manager—) sobre
   `Anfitrion.autorizacion_actual`; el relé la exige para arrancar y la revigila cada 30 s: si la
   consulta contesta bien `vigente: false` (revocada o vencida), corta en esa misma revisión y
   registra el motivo; los 3 fallos seguidos son solo para consultas que no se pudieron hacer
   (red, token o respuesta sin `vigente`), para que un tropiezo de red no tumbe un stream. La de
   otro personaje no sirve.
5. **El relé es una pieza más del supervisor** (`rele-twitch`, un proceso `python -m vtshow.pod.twitch`
   con solo rutas de secretos en su argv), antes de FFmpeg y sin reinicios silenciosos: si cae, cae el
   pod, como las demás piezas que pintan o suenan.

## El espejo a YouTube: un repartidor local y el mismo relé por destino (issue #100) (2026-12-20)

1. **Una sola codificación: FFmpeg transmite al repartidor, no a dos destinos.** Con el espejo
   encendido (`VTSHOW_POD_YOUTUBE=1`), el destino de FFmpeg es el repartidor local
   (`vtshow/pod/reparto.py`, pieza `repartidor` del supervisor): copia cada mensaje RTMP a los dos
   relés con el parser y el troceador del propio relé. La alternativa del muxer `tee` de FFmpeg se
   descartó: el tee no reconecta un destino caído por su cuenta ni avisa al Núcleo, y dos procesos
   FFmpeg codificando por separado costarían el doble de CPU en la PC del show.
2. **Cada destino, su relé y su clave.** El relé del #96 se generalizó (`ReleTwitch` con `nombre` y
   avisos de caída/recuperación): Twitch y YouTube son dos procesos de la misma pieza, cada uno con
   su clave de su secreto montado y la misma autorización de autonomía. El repartidor no conoce
   ninguna clave: reparte mensajes con el marcador, como FFmpeg.
3. **El principal manda; el espejo nunca tumba nada.** Si el relé de Twitch no acepta o se cae más
   de la espera del principal, el repartidor cierra la conexión de FFmpeg y el pod actúa como
   cuando el relé rechazaba la conexión directa. Si YouTube se cae, solo se descartan sus mensajes
   y se reconecta con espera creciente; al volver recibe el preámbulo de la sesión y sigue con el
   vivo. Las respuestas del destino principal vuelven a FFmpeg; las del espejo se drenan.
4. **La caída de YouTube es una alarma del Núcleo, `salida_youtube`.** El relé de YouTube la levanta
   al perder el remoto y la resuelve al recuperarlo, por `POST …/pod/alarmas` con el alcance nuevo
   `pod_alarmas` (prefijo `pod-`, como el `cerebro-` del Cerebro): lo traen los tokens `pod` y
   `conductor` creados desde este cambio; uno anterior hay que reponerlo. Avisar nunca corta la
   salida: si la API no contesta, el aviso se pierde y queda en el registro del relé.
5. **El destino de YouTube se valida contra el ingest oficial.** Solo `rtmps://` a
   `a.rtmps.youtube.com` o `b.rtmps.youtube.com` (los hosts de la documentación de YouTube Live):
   otro host es un «no arrancó» del pod, no una sorpresa al aire. El perfil de codificación no
   cambia: 720p30 con fotograma clave cada 2 s cumple la ingesta de ambos servicios.

## Ingesta de Twitch: eventos del #33 (2026-12-20)

Además del chat (#32), la sesión de EventSub se suscribe a los eventos de
comunidad y dinero, y cada notificación se convierte al tipo del Núcleo que
le toca. Tabla verificada contra la documentación oficial de EventSub de
Twitch (dev.twitch.tv, «EventSub Subscription Types») el **2026-12-20**:

| Tipo EventSub | Versión | Scope del token de usuario | Condición | Tipo del Núcleo |
|---|---|---|---|---|
| `channel.chat.message` | 1 | `user:read:chat` (+ `user:bot`/`channel:bot`) | `broadcaster_user_id`, `user_id` | `chat` (#32) |
| `channel.follow` | 2 | `moderator:read:followers` | `broadcaster_user_id`, `moderator_user_id` | `follow` |
| `channel.subscribe` | 1 | `channel:read:subscriptions` | `broadcaster_user_id` | `sub` |
| `channel.subscription.gift` | 1 | `channel:read:subscriptions` | `broadcaster_user_id` | `sub` (con `cantidad` = total) |
| `channel.subscription.message` | 1 | `channel:read:subscriptions` | `broadcaster_user_id` | `sub` (con el texto del mensaje) |
| `channel.cheer` | 1 | `bits:read` | `broadcaster_user_id` | `bits` (con `cantidad` = bits) |
| `channel.raid` | 1 | — (ninguno) | `to_broadcaster_user_id` | `raid` (con `cantidad` = viewers) |
| `channel.channel_points_custom_reward_redemption.add` | 1 | `channel:read:redemptions` (o `channel:manage:redemptions`) | `broadcaster_user_id` | `canje` |
| `automod.message.hold` | 2 | `moderator:manage:automod` | `broadcaster_user_id`, `moderator_user_id` | `automod_retenido` |

Decisiones:

| Tema | Decisión | Por qué |
|---|---|---|
| `moderator_user_id` | El **bot** (`bot_id`), que es moderador del canal (corrección de la review del #106: antes decía el propio canal) | Twitch exige que el usuario del token sea el `moderator_user_id` de follows y AutoMod; ese token es el del bot |
| Token por tipo | Subs, regalos, resubs, bits y canjes se suscriben con el token **del canal** (`canal_access_token`/`canal_refresh_token` en el mismo `twitch.yaml`); chat, follow, raid y AutoMod van con el del bot | Es lo que exige la documentación de cada tipo; con el token equivocado Helix da 403. El OAuth del canal lo provee el manager: sin él, esos tipos fallan por separado y quedan registrados como pendientes, sin tumbar la sesión |
| Suscripción fallida | Cada tipo se suscribe por separado: un fallo (403, scope faltante, 409) se registra y se devuelve en la lista de fallos, y la sesión (chat incluido) sigue viva | Antes el primer 403 lanzaba en el welcome, cerraba el socket y la reconexión repetía el bucle con cero mensajes de chat |
| Excepciones al aislamiento | `ErrorIrreparable` sube siempre (el servicio para) y el fallo de `channel.chat.message` es fatal para la sesión (el bucle de entrada reconecta en fresco) | Seguir con credenciales muertas no sirve, y una sesión sin chat quedaría zombi: Twitch no cierra el socket mientras otra suscripción viva (re-review del #106) |
| Alerta del regalo | El regalo usa su propia receta y frase de respaldo `sub_regalo` (`{nombre}` y `{cantidad}` = el total regalado); la frase `sub` no lleva `{cantidad}` y quien regala no se suscribió: se le agradece el regalo, no una suscripción | Un regalo de 5 no puede sonar igual que una sub suelta, y el respaldo de la frase `sub` sonaba «gracias por la sub» también para un regalo (re-review del #106) |
| Frases `raid`/`canje` | No son obligatorias, pero si existen se validan sus variables (`raid`: `nombre`, `cantidad`; `canje`: `nombre`) | Una variable mal escrita (p. ej. `{viewers}`) pasaba `validar` y reventaba con KeyError al formatear la frase en vivo, matando el bucle de entrada (re-review del #106) |
| Raids y canjes | Se agradecen por nombre en vivo, como subs y bits: `raid` con prioridad 2 (frase con `{cantidad}` = viewers) y `canje` con prioridad 3; un personaje sin frases de ese tipo registra el evento sin alerta hablada | #33 lo pide; antes `PRIORIDAD_ALERTA` no los tenía y nunca se agradecían (re-review del #106) |
| Alarma de suscripción fallida | **Pendiente:** hoy el fallo de un tipo solo queda en el log y en `fallos_suscripcion`. Al mergear el #107 se conecta a `cliente.alarma` (`/ingesta/alarmas`) | #107 aún no entra a main; conectar antes dejaría el PR apoyado en una API que no existe en la rama base |
| Sub regalada por receptor | `channel.subscribe` con `is_gift=true` se descarta; el agradecimiento es el de `channel.subscription.gift`, con `cantidad` = total | Twitch manda un subscribe por cada receptor: convertirlos daría una alerta por persona (un regalo de 3 dio 4 alertas) |
| Anónimos | Un cheer o regalo con `is_anonymous` se mapea a la identidad fija «Anónimo» (`anonimo`) | Twitch manda los campos de usuario en null y el Núcleo reventaba (CHECK de nombre); el evento se perdía y el bucle de entrada moría |
| Id de deduplicación | El id propio del evento si lo trae (`message_id` del chat, `id` del canje); si no, el `message_id` de la metadata de EventSub. El retenido usa `automod:<message_id>` | Una reentrega trae el mismo id: el registro de vistos y el Núcleo deduplican. El prefijo evita que un mensaje retenido y luego aprobado por un mod se descarte como duplicado de su propio retenido |
| Evento sin id | No se convierte | Sin id no hay idempotencia posible; mejor perderlo que agradecerlo dos veces |
| Retenido por AutoMod | Llega como `automod_retenido`: el Núcleo lo registra restringido y avisa al manager; nunca sale al aire | Es la regla que ya tenía `vtshow/nucleo/eventos.py` |
| Scopes | En el OAuth del **bot**: `moderator:read:followers` y `moderator:manage:automod` (más los del #32). En el OAuth del **canal**: `channel:read:subscriptions`, `bits:read` y `channel:read:redemptions` | Cada scope vive en el token que Twitch exige para su tipo; sin él Helix rechaza solo esa suscripción |

## La API sin token: solo su salud (issue #131) (2026-12-21)

| Tema | Decisión | Por qué |
|---|---|---|
| Rutas sin token | De todas las rutas de la API solo `GET /v1/salud` contesta 200 sin token; `/docs`, `/redoc`, `/openapi.json` y `/docs/oauth2-redirect` no existen salvo con `--docs` o `VTSHOW_API_DOCS=1` (desarrollo) | El puerto 8770 se publica en la red del NAS: sin token no hay por qué contar las rutas ni sus parámetros |
| `/v1/salud` | Responde `{"ok", "version"}`, sin la lista de personajes | La lista la da `/v1/yo`, que sí exige token; nadie en el código leía `personajes` de la salud |
| Interfaz de la API | `VTSHOW_API_BIND` en `.env`, con `0.0.0.0` por defecto | Es lo que el NAS ya hacía: cambiar el valor por defecto cortaría a quien llega por la LAN. El manager la cierra a la tailnet poniendo ahí la IP del NAS (ver `docs/despliegue-nas.md`) |

## Nombres reales fuera del árbol (issue #124) (2026-12-21)

| Tema | Decisión | Por qué |
|---|---|---|
| Nombre del canal en el árbol | Se quita también del árbol, sin excepción (decisión del manager, 2026-12-21): en la prosa se dice «el canal» y en los valores de ejemplo va `<canal>` | El repo es público y la regla de nombres reales no distingue entre el nombre del manager, el del personaje o el del canal |
| Mutex de la cocina en el ejemplo | El ejemplo trae `<canal>Cocina-Global` como marcador: el valor real debe coincidir con el mutex del lanzador viejo y solo vive en la copia local de la PC, nunca en el repo | Cambiar el mutex real sin coordinarlo con el lanzador viejo rompería el cuidado mutuo entre la cocina nueva y la vieja |

## Tope de la caché de audio (issue #128) (2026-12-21)

| Tema | Decisión | Por qué |
|---|---|---|
| Tope | `voz.cache_max_mb` del paquete del personaje, **2048 MB por defecto**; `VTSHOW_VOZ_CACHE_MAX_MB` lo cambia sin tocar el paquete y gana; `0` es «sin tope» a propósito. Un valor que no es un entero se rechaza con un error claro | `max_cache_bytes` existía pero nadie lo pasaba: la caché (WAV a 44,1 kHz, ~90 KB por segundo, ~40 MB por hora de show con el tope de letras del Cerebro) crecía sin límite en el disco del NAS. 2 GB eran ~50 horas de voz; con el `limpio` en MP3 (22 dic, más abajo) son unas 5 veces más |
| Cuándo se poda | Al arrancar el servicio; después, al guardar un audio: si la caché pasó del tope por más del 10 %, o si hace una hora que no se poda. Nunca más de una vez por minuto, y una a la vez | Un Núcleo que lleva días arriba tiene que podar también; el 10 % evita borrar en cada línea y el mínimo de un minuto evita recorrer el disco sin parar cuando lo protegido solo ya pasa del tope |
| Qué se poda | Primero los `fx` (se rehacen gratis), luego los `limpio` menos usados (`leer` renueva la fecha). **Nada guardado o usado en la última hora**: es lo que el Cerebro precalentó y el Conductor está por decir | El Núcleo no guarda la fila de audio; «lo usado hace una hora» protege las líneas precalentadas sin acoplar la caché con la fila. Si lo protegido solo ya pasa del tope, la caché queda más grande hasta que envejezca |
| Ver el peso | `vtshow voz estado` dice audios, MB, tope y porcentaje (sin podar); `GET /v1/personajes/<slug>/voz/estado` trae `cache.tope_bytes`, `podas` y `audios_podados` | Saber si el NAS se va llenando sin entrar a contarlo a mano |
| MP3 en vez de WAV | **Decidido por el manager el 22 dic («128 mp3»).** El `limpio` que el proveedor entregó como MP3 se guarda **tal cual llegó** (`.mp3`, unos 16 KB por segundo contra ~88 KB del WAV a 44,1 kHz: ~5 veces menos) y cada lectura lo decodifica con ffmpeg a las mismas muestras que se oyeron la primera vez | El ahorro de disco es real y no cambia lo que suena: es el mismo archivo que el manager aprobó en la comparación ciega del #22. El costo es un ffmpeg por lectura (decenas de ms), que el Cerebro ya paga al precalentar |
| Qué sigue en WAV | El `fx` (sale de un filtro, no es lo que mandó el proveedor), la voz local y todo lo guardado antes de este cambio. Un `Audio` solo trae su MP3 (`Audio.mp3`) si ES la decodificación de ese MP3; cualquier audio calculado a partir de él sale sin MP3 | Volver a codificar un `fx` a MP3 sería una segunda generación con pérdida que nadie aprobó, y el desfase del relleno del codificador (~25 ms) se sumaría. Los `fx` se rehacen gratis y son lo primero que la poda se lleva |
| Entradas de antes | Las `.wav` guardadas antes del cambio siguen sirviendo (el `.json` sin `formato` es `wav`), cuentan para el tope y se podan igual. Si una clave se guarda en otro formato, el archivo de la otra forma se borra: queda uno solo, el que dice el `.json` | No se tira ni se vuelve a pagar nada por el cambio |
| Si ffmpeg falla al leer | Sin ffmpeg, o si decodifica a otra duración (más de 100 ms de diferencia con la guardada), la caché responde «no está» **sin borrar** el MP3 (los bytes siguen cuadrando con su SHA-256) y cuenta un corrupto; el servicio pide la línea otra vez y su `guardar` reemplaza el archivo. Un MP3 cortado o alterado (SHA-256 o largo distintos) sí se borra, como el WAV | Un fallo del decodificador no es un archivo dañado, y lo que costó créditos no se tira por eso |
| Ver el formato | `vtshow voz estado` dice cuántos audios van en MP3 (`N audios (M en MP3)`) y `cache.mp3` en la API | Comprobar que el ahorro pasa |

## El token de la cocina, en un archivo (issue #130) (2026-12-21)

| Tema | Decisión | Por qué |
|---|---|---|
| Dónde vive | `token_archivo` en `cocina-pc.yaml` (o `--token-archivo` en `cocina servir`, `probar` y `revisar`); la variable `token_env` queda como último recurso y `revisar`/`setup` lo avisan | El 17 dic el token apareció en cuatro registros de un instalador que copiaba el entorno de Windows y hubo que rotarlo; el Conductor, la ingesta y el pod ya leían el suyo de un archivo |
| Prioridad | `--token-archivo` > `token_archivo` > variable. Con archivo configurado **solo** se mira el archivo: vacío, ausente, ilegible, en UTF-16 o con más de una línea es un error claro, no un regreso en silencio a la variable | Caer a la variable escondería una configuración rota y mantendría el token donde se quería sacar |
| Lo que se acepta | Texto simple con o sin BOM (el `Set-Content` de Windows PowerShell 5 lo agrega); el `>` de PowerShell escribe UTF-16 y se rechaza diciendo cómo guardarlo | Los dos modos de equivocarse al crearlo a mano en Windows |
| Permisos | `revisar` y `setup --cocina-config` revisan el archivo: en Windows con `icacls` (sin herencia y sin grupos amplios, en inglés y en español; imprime el `icacls … /inheritance:r /grant:r` que lo arregla), en POSIX modo 600. Si no se pueden leer los permisos, es un aviso, nunca un «bien» inventado | «Solo del usuario» es lo que protege al token de otros programas; `icacls` se corre sin ventana (regla de la PC) |
| El valor | Nunca sale: ni en errores, ni en `repr`, ni en lo que imprimen `revisar` y `setup` | Es el mismo secreto que se rotó |

## CI estable y qué hacer cuando `main` se pone en rojo (issue #126) (2026-12-21)

Del 17 al 21 de diciembre `ci` de `main` falló 8 veces sin que nada del código hubiera cambiado. Dos causas se corrigieron (#121, #123); este es el resto: medir, no suponer, y una regla para no mezclar encima de un rojo.

| Tema | Decisión | Por qué |
|---|---|---|
| Medir la inestabilidad | `estabilidad.yml` corre cada noche (03:17 hora de la Ciudad de México) y a mano la suite completa **5 veces** sobre `main`, con el mismo `-n logical` de `ci` y en 3.12 y 3.13; una corrida que falla no detiene a las demás. El resumen de la corrida (y el artefacto con los junit) lista las pruebas que fallaron al menos una vez, con cuántas veces de 5; el workflow queda en rojo si alguna lo hizo | Con una sola corrida por PR una prueba que falla 1 de cada 10 se ve como mala suerte. Cinco corridas seguidas lo vuelven un número |
| Quién mira ese rojo | Quien lo vea abre (o actualiza) un issue con el nombre de la prueba y el mensaje; arreglar la prueba (casi siempre quitar un reloj real) va antes que cualquier otro trabajo de CI | Una prueba inestable que se tolera hace que el verde de `ci` deje de significar algo |
| `main` en rojo | **No se mezcla ningún otro PR hasta que `main` vuelva a verde**, salvo el PR que lo arregla. Es lo que ya cuidaban las revisiones; ahora queda escrito | Mezclar encima de un rojo esconde si el siguiente PR rompió algo y deja a todos sin saber qué es culpa de quién |
| Repetir un job fallido | Se puede, pero se anota en el PR con el **nombre de la prueba que falló** y el enlace a la corrida; sin esa nota no hay repetición | Repetir en silencio es justo lo que dejó pasar 8 rojos sin que nadie supiera cuáles pruebas eran |
| El límite de 80 ms del balanceo | Se prueba con un desfase inyectado en el mundo falso (`test_la_regla_de_los_80_ms_es_exacta_con_un_reloj_falso`: 79, 80 y −80 no avisan; 81, −81 y 150 sí), sin navegador ni reloj real. La prueba con la página real sigue, con holgura (`deriva_maxima_ms` 250 en la copia del plan), porque comprueba el camino entero y no la precisión | La precisión del balanceo medida con un reloj real depende de qué tan cargada vaya la máquina, y esa prueba fue una de las que dejó `main` en rojo |
| De dónde sale el «81 ms fuera del ritmo» | `deriva_ms` que reporta la página es el **intervalo más largo entre dos cuadros dibujados en los últimos 2 s** (no una medida del balanceo contra el audio): el aviso del Conductor dice «el balanceo va N ms fuera del ritmo» cuando un cuadro tarda más de 80 ms. Con Chromium sin GPU en un runner de 2 hilos un cuadro de 81 ms es posible con la canción cantándose bien; en el pod real (65–130 % de CPU) es lo mismo, y por eso el aviso se queda en 80 | Era la pregunta pendiente de #126: el retraso no es del balanceo, es la cadencia de cuadros bajo carga |
| Pruebas del avatar sin reloj de pared | La muestra de las pruebas de canto se toma **dentro de cada cuadro** (se envuelve `dibujar` y se lee el cursor en el mismo turno que dibujó la línea, la cara, la boca y la pose), no con un `setInterval` aparte: antes el cursor era del reloj del audio y todo lo demás del último cuadro, y con la máquina cargada ese cuadro iba 100 ms o más atrás («x a 3599 ms»). Que la canción se vio entera se comprueba por el cursor (primera muestra < 500 ms, última > 8,5 s), no por cuántas muestras salieron. Las cotas de «el cambio llegó a tiempo» suman el cuadro más largo que se vio (`cuadro_mas_largo_ms`, ~17 ms sin carga): la página solo cambia la cara o la boca en un cuadro. La boca de la voz que habla se prueba por **orden de eventos** (se abre una sola vez con la ráfaga y termina cerrada), no por segundos con la boca abierta | Se comprobó atrasando 130 ms uno de cada 12 cuadros de la página: las pruebas viejas fallaban en las muestras, las nuevas pasan, y siguen fallando si se rompe la regla (cara 300 ms tarde, letra 200 ms tarde, voz sin boca, boca fija) |
| Pruebas del relé de Twitch (autorización) | La autorización de las pruebas que cortan por vencimiento, negativa o fallos sin confirmar la mueve la **prueba**, cuando la conexión ya está en pie (una bandera), no el número de la llamada ni un reloj de pared; y «sigue en pie» espera a que el vigilante haga más consultas en vez de dormir. Antes, con `revision_s=0.05`, tres fallos eran 0,15 s: con la máquina cargada el relé cortaba la conexión en pleno handshake y el cliente de la prueba veía «cerró con 0 de 3073 bytes» (`test_tres_fallos_sin_confirmar_si_cortan` falló en el CI de #163, sin tocar el relé) | Se comprobó con un ingest que tarda 300 ms en contestar: las pruebas viejas fallaban, las nuevas pasan, y siguen fallando si se rompe la regla (un fallo ya corta, la negativa cuenta como fallo, nunca corta, el vencimiento no corta) |

## `espera_canto_ms`: cómo se mide (issue #133) (2026-12-21)

| Tema | Decisión | Por qué |
|---|---|---|
| Qué se anota | Por cada paso «cantar» el Conductor puede anotar una línea JSON (`--registro-esperas`, `VTSHOW_CONDUCTOR_ESPERAS`, en el pod `VTSHOW_POD_CONDUCTOR_ESPERAS`): `arranque_ms` (de `cantar` a «reproduciendo»), `desde_precarga_ms`, `espera_ms`, `resultado` (`arranco`/`agotada`), título y hora. Apagado por defecto | El issue pedía guardar la espera en un archivo; el Conductor no la anotaba en ningún lado |
| Qué NO se mide | El instante en que la página «confirma precargar»: la página no lo expone y el Conductor la sondea cada 250 ms | Se anota lo que el Conductor sí ve; `desde_precarga_ms` acota la bajada de la mezcla sin tocar la página |
| El anotado no tumba el show | Si no se puede escribir, se avisa una vez y la canción sigue | Es una medición, no parte del show |
| Veredicto | `vtshow conductor-esperas ARCHIVO`: mínimo, mediana, p95 (rango más cercano) y máximo; el p95 por encima del **60 %** de la espera, o cualquier `agotada`, dice «corta»; por debajo del **20 %**, «holgada» | El 60 % es el del issue; el 20 % es mi criterio para «sobra mucho» y se puede mover con una prueba |
| Valor actual | **3 s** (antes 5 s). Medido el 2026-12-22 con el pod de la PC y el Núcleo del NAS, 10 canciones distintas: arranque mín. 510, mediana 510, p95 y máx. 521 ms; con las repeticiones del día (14 arranques) mediana 512, p95 y máx. 763 ms; ninguna agotada. Presentación→canto: 7,1 a 14,5 s | Con 3 s el p95 es el 25 % de la espera: unas 4 veces de margen (con 5 s era el 15 %, «holgada» según el propio resumen). Todas las medidas llevaban presentación antes de cantar; si un arranque pasa de 3 s, el Conductor lo corta y reintenta, con la mezcla ya bajada |

## La copia de los respaldos fuera del pool (issue #127) (2026-12-21)

| Tema | Decisión | Por qué |
|---|---|---|
| Qué se entrega | El mecanismo, apagado: `vtshow copiar-respaldos` y el servicio `copia-fuera` (perfil de compose, no arranca solo). **El destino lo elige el manager**: sin eso no hay copia fuera del pool y `docs/despliegue-nas.md` lo sigue diciendo | El issue pide una decisión del manager (disco externo, otro equipo o nube cifrada); no se adivina |
| Qué se copia | El respaldo más reciente de cada base, no las 72 horarias: una al día, verificada (`integrity_check` del origen, SHA-256 idéntico y `integrity_check` de la copia antes de darla por buena), con 14 días de retención y las 3 más nuevas siempre | Lo que se quiere salvar de una falla del pool es la última foto buena, no el histórico por hora |
| Alarma | Healthcheck del servicio: edad de la última copia **completa** > 26 h = `unhealthy`; una base que falla no adelanta la edad. No es una alarma del Núcleo | El servicio `respaldo` se vigila igual (#66); una alarma del Núcleo pediría un token y un alcance nuevos para un job de afuera. Si el manager quiere verla en la salud del Núcleo, es el siguiente paso |
| Cifrado | No se cifra en esta herramienta; el destino lo cifra (volumen cifrado) si no es de confianza | Cifrar con una clave nuestra sin decidir dónde vive esa clave sería peor que no cifrar |
| Lo que sigue abierto | Elegir destino, correr la primera copia en el NAS, probar la alarma apagando el servicio y restaurar desde la copia con los conteos de filas | Es el «Hecho cuando» del issue: necesita el NAS |

## La guía de instalación y la CLI no se desfasan (issue #134, parte que se puede ver sin la NAS ni la PC) (2026-12-21)

| Tema | Decisión | Por qué |
|---|---|---|
| Qué se revisa sin máquinas | `pruebas/test_docs_comandos.py` pasa cada línea `vtshow …` de un bloque de código de `docs/*.md` y del README por el analizador de la CLI (sin ejecutar nada) y falla si una opción o un subcomando ya no existe. 63 comandos hoy, todos válidos | Una guía con un comando que ya no existe se descubre el día de instalar; esto lo descubre en el PR |
| Qué NO valida | Que el comando haga lo que la guía dice en la NAS, la PC o una instalación limpia (túnel, `VTSHOW_MCP_BIND`, pod, cocina real, ingesta real) | Eso es lo que pide #134 y solo se prueba ahí: lo hace Muse con los pasos de la guía, anotando ✓/✗ por paso |

## La copia en la nube: Google Drive cifrado por nosotros (issue #127, segunda parte) (2026-12-22)

| Tema | Decisión | Por qué |
|---|---|---|
| Destino | Google Drive, elegido por el manager el 21 dic 2026 | Era la decisión que faltaba en #127 (disco externo, otro equipo o nube); la nube sale de la casa y del NAS, sin comprar nada |
| Cifrado | Del lado nuestro, con `rclone crypt` (contenido, nombres de archivo y de carpeta) y dos frases largas (clave y sal) que el manager guarda **fuera del NAS**. Google solo ve archivos ilegibles | Las bases traen datos de fans. Sin las frases no hay forma de abrir la copia: se dice en la guía y en la pantalla de configuración, no se esconde |
| Permiso de Google | `drive.file` (solo ve lo que la propia herramienta sube), pedido una vez desde la PC del manager con `rclone authorize`; el código se pega solo en la terminal del NAS | Un fallo o una filtración no toca el resto de su Drive. El código y las frases nunca pasan por un chat, un issue ni el repo, ni por Muse |
| Cómo se sube | Servicio `copia-nube` (apagado, perfil propio): toma la carpeta de paso que deja `copia-fuera` y la sube cada hora con `rclone copy --immutable` (si algo ya existe distinto, falla en vez de pisarlo) | `copia-fuera` ya sabe sacar una copia sana y verificada; la nube solo la lleva. La carpeta de paso ya no tiene que estar fuera del pool |
| Qué cuenta como «subida» | Solo si, después de subir, `rclone cryptcheck --one-way` confirma que lo de Drive descifra a lo mismo que la carpeta de paso. Si falla, `copia_ms` NO avanza | Subir sin comprobar es la «copia» que no se puede abrir el día que hace falta |
| Retención | La misma de la carpeta de paso: 14 días y siempre las 3 más nuevas por base; se poda la nube solo después de una subida verificada | Una falla de subida no debe vaciar la nube |
| Alarma | Salud del servicio = edad de la última copia **verificada en la nube** (tope 26 h), leída de `copia-nube.json` en el volumen `nube-estado`. Una subida que falla no la rejuvenece | Mismo criterio que `copia-fuera`; el estado va en un volumen aparte porque la carpeta de paso se monta de solo lectura |
| Quién configura | `vtshow nube-configurar` lo corre el manager en una terminal real: pide el código de Google y las frases (o las genera y las muestra una vez), escribe `rclone.conf` (0600, fuera del repo) y **se prueba solo** (sube, comprueba, confirma que el nombre en Drive no se lee y borra la prueba) | Que ningún secreto pase por Muse ni por un archivo del repo |
| rclone | En la imagen `despliegue/Dockerfile.nube` (Núcleo + rclone 1.68.2 con su SHA-256 por arquitectura, `despliegue/rclone.version`); en CI, la misma versión con el mismo instalador | Una versión fija y comprobada; si cambia el hash, la imagen no se construye |
| Qué NO está probado | La conversación real con Google (el permiso, la cuota, los límites de la API): las pruebas usan `rclone` de verdad con un almacenamiento local en lugar de Drive, con el mismo `crypt`. Falta, en el NAS: configurar, la primera subida, la alarma apagando el servicio y restaurar desde Drive con los conteos de filas | Solo se prueba con la cuenta real: `Refs #127`, no `Closes` |

## La fuga de descriptores del renderer de Chromium: la causa era `Cache-Control: no-store` (issue #116) (2026-12-22)

| Tema | Decisión | Por qué |
|---|---|---|
| Causa | Con `Cache-Control: no-store` en la respuesta, el Chromium deja abierta una región de memoria compartida (`memfd`) de **2 MiB por cada petición** que hace la página, aunque la respuesta pese 11 bytes. La página reporta su estado cada 250 ms (la escena y el avatar): unos 480 descriptores por minuto sin meseta, y unos 1 000 MB por minuto de memoria compartida reservada (sin tocar, pero mapeada) | Medido el 22 dic en Chromium 158.0.8127.88 (el de Playwright) con Xvfb y los mismos flags del pod, con la página real y arte de mentiras: 124 → 284 `memfd` en 20 s, todos de 2 097 152 bytes. Quitar `fetch` de la página en caliente detuvo la fuga; en una página mínima con un servidor de prueba la causa quedó en esa sola cabecera (HTTP/1.1 sin ella, o con `nosniff`, no la deja; `no-cache` y `max-age=0, must-revalidate` tampoco) |
| Arreglo | Los dos servidores (escenas y avatar) mandan `Cache-Control: no-cache` en lugar de `no-store`: se revalida siempre (ETag y Last-Modified de `FileResponse`), nunca se sirve una copia vieja, y no se deja el descriptor | Pedía lo mismo que `no-store` para el arte (que cambia en el disco entre una escena y otra) sin la fuga. Con el arreglo, la página real quedó en 4 `memfd` planos durante más de 2 minutos |
| Qué NO prueba | Que el Chromium del pod (el de la imagen Debian) quede plano durante 3 h: eso lo dice la medición con la sección «Descriptores del renderer de Chromium» del informe | Lo vigila ahora `pod.yml` con el Chromium de la imagen (45 s sin crecer más de 40 descriptores), y la medición de 3 h del 21-22 dic lo confirmó: descriptores del renderer 74 → 76, +0 por hora (ver «Resultado de la medición de 3 h con la página real, repetida (2026-12-21/22)») |
| Por qué no basta `ulimits` | El tope de 1 048 576 del PR #115 solo retrasaba el SIGTRAP; la fuga también puede agotar los mapeos de memoria del proceso (`vm.max_map_count`, 65 530 por defecto) mucho antes: ~8 por segundo llenan eso en ~2 h | Es una hipótesis aún sin medir en la PC; si la página se congela antes, es el primer lugar donde mirar |

## Resultado de la medición de 3 h con la página real, repetida (2026-12-21/22): aprobada, sin congelamiento (issues #19 y #15)

Misma corrida de 17 dic con la página real (`--horas 3 --calentamiento-min 60`, retardo de 150 ms, cocina real trabajando, escena EN VIVO quieta), ahora con
`main` en 33810b4 (trae #119, #125 y #155): pod recreado a las 23:26 hora de México, arte (106 archivos) y escenas (46) coincidiendo con su manifiesto,
calibración previa −2 ms. De 23:35 a 02:35 hora de México. La hizo Muse en la PC del manager; el código de salida fue 0 y el informe dice
`VEREDICTO: APROBADO — todas las medidas pasan en una medición completa, con la cocina activa`. Las cifras son las que ella copió del informe en #19 y #15
(la carpeta `2026-12-21-3h-escenas-noche` se queda en la PC y no se mira desde aquí).

| Prueba | Resultado | Umbral |
|---|---|---|
| CPU sostenida (peor ventana de 5 min) | 18.2 % de la máquina (media 15.5 %) | ≤ 25 % |
| Fotogramas perdidos | 0 duplicados + 2 descartados de 215 303 | < 0.5 % |
| Desfase audio/video al final | −26 ms (al principio −18; mayor 46) | < 100 ms |
| Memoria | 878 → 878 MB, máximo 915 (+1.1 MB/h) | ≤ 5 %/h |
| Página viva (#125) | fresca en 1 075 de 1 075 muestras (0.0 % sin reportar); `edad_ms` mayor 270 | ≤ 2 % sin reportar; `edad_ms` ≤ 10 s en ventanas de 5 min |
| Condiciones | 3 h completas, 0 reinicios, cocina activa en el 100 % de las ventanas de 10 min (29.0 % de la máquina de promedio) | |

- **Lo que esto cierra.** La condición que dejó #65 («repetir la corrida con la página corregida, con los mismos umbrales») queda cumplida: aprobada y con la página
  reportando todo el tiempo. El avatar y las escenas dentro del pod quedan aprobados para la escena EN VIVO quieta; las otras escenas (video, canto) siguen en #30.
- **#15, el escalón de FFmpeg: no apareció.** Páginas enormes de FFmpeg 0 MB al empezar y 0 MB al terminar (la memoria anónima del contenedor en páginas enormes, 4 → 4 MB;
  `khugepaged` no juntó ninguna), ningún salto de 20 MB o más en 6 min, FFmpeg con 298 MB residentes y +0 MB/h. La memoria del contenedor por tramos de 15 min fue plana
  (872 → 879 MB). Es coherente con la explicación de THP, pero es una sola corrida con el arreglo: si el escalón reaparece, #15 se reabre.
- **Descriptores del renderer (#116):** 74 al empezar, 76 al terminar (máximo 76), +0 por hora; al final 35 archivos, 20 sockets, 16 `anon_inode` y 5 `memfd_shm`.
  La fuga de `no-store` quedó arreglada también en 3 h.
- **Lo que NO se sabe:** por qué se congeló la página hacia los 30 min en la corrida del 21 dic (13:26 a 16:26, no concluyente), que corrió con un `main` anterior a #155.
  No se reprodujo en 45 min del 22 dic (con #155), en esta corrida de 3 h, ni en el sandbox. Lo único que cambió entre una y otra son #119, #125 y #155; no se puede
  afirmar que alguno de ellos fue la causa. Si en vivo vuelve a pasar, el supervisor lo avisa (alarma `pagina_sin_reportar`, sonda no sana) y la medición queda
  «no concluyente» en vez de aprobada.
- **Lo medido sigue siendo la escena EN VIVO quieta**: sin nadie hablando ni cantando y sin las otras escenas.
