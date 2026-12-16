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
| Preflight | Hoy revisa frenos viejos y que el pod sondee la fila | Ruteo de audio, escena inicial y OBS se agregan como chequeos en los hitos 2–3 |
| Manager en canciones | Una canción pedida por el manager se presenta «para todos» | Su alias público no se usa como destinatario |
| `reprogramar_inicio` | `modo` se registra y regresa en el resultado; quien lo ejecuta es el pod (hito 2+) | El Núcleo solo mueve el turno y la sesión |
| Respaldos | Servicio aparte en Compose que lee las bases con la API de respaldo de SQLite | Es la única excepción a «solo el Núcleo abre las bases», y solo lee |
| Ranking de fans | Tabla lista, cálculo pendiente | La fórmula y los niveles viven hoy en el sistema actual; se portan con `fans.json` en el hito 5 |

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
| Una a la vez | Candado del sistema (en Windows el mismo mutex del lanzador viejo) + ningún proceso de cocina vivo; si no se puede verificar, no se toma | La regla del 2026-12-15: el puente verifica en la PC antes de lanzar cualquier cocina |
| Carpeta reutilizada | Se deja una marca con el video en `cancion-<n>/`; solo se reutiliza si es el mismo, si no se aparta | Una base reiniciada o restaurada vuelve a numerar trabajos desde 1: sin esto se cocinaría el audio cacheado de otra canción |
| Prueba sin el NAS | `vtshow cocina probar`: Núcleo efímero + la cocina real de la PC | Probar la cocina, la búsqueda y la guía no debe esperar al despliegue del Núcleo |
| Reinicios | Diario atómico del trabajo en curso (pid + hora de inicio); al volver se retoma, se entrega lo que dejó o se detiene si ya no es nuestro | La cocina tarda minutos y sobrevive al adaptador; un reinicio no debe perder ni duplicar una canción |
| Entrega | Dos copias de la mezcla con el mismo SHA-256 leído de nuevo del disco; la voz guía copiada y verificada; si algo no coincide, falla y no hay «lista» | «Sin esto, no está entregada». La copia con nombre la hace el adaptador (la de la cocina depende de la fila local del sistema anterior; si dejó una suelta, se renombra, no se duplica) |
| Letra | Segundos → milisegundos, ordenada, recortada a la duración, líneas inservibles descartadas con aviso, sin karaoke si pasa de 400 líneas | La base rechaza lo desordenado o más largo que la canción; mejor cantar sin karaoke con aviso que no cantar |
| Avisos | El resultado puede traer `avisos`; el Núcleo levanta una alarma de aviso por canción | Sin guía, BPM fuera de rango o sin letra se canta igual, pero el manager se entera |
| Género | Se busca por internet (MusicBrainz) con título y artista, solo si la grabación **coincide**; la PC reporta etiquetas con votos y el **Núcleo** elige la primera con rotación propia en el personaje (canción antes que artista, luego votos). El del manager siempre gana (`genero_fuente`: `manager`/`internet`/`cocina`); sin coincidencia o sin rotación no se inventa y se avisa qué etiquetas se vieron | Pregunta del manager (2026-12-16): «con una llamada api o buscar en internet». Quién decide qué es «ranchera» para el personaje es el personaje, no la PC; y el género nunca se inventa |
| Boca | La cocina mide la voz guía **una vez** (nivel cada 20 ms) y entrega la envolvente (`canciones.boca`, migración 0008); la escena la lee con el cursor de la mezcla. La guía queda de respaldo (con `guia_adelanto_ms`) para canciones sin envolvente; `boca_adelanto_ms` (0) es el único ajuste fino | Respuesta del manager: el desfase salía de dos reproducciones que arrancan con latencias distintas y «si puedes arreglarlo, mejor». Con un solo reloj no hay latencia aparte que compensar con un número fijo. La mezcla se arma con ambas pistas desde el segundo 0, así que la guía ya está en la línea de tiempo de la mezcla |
| Envolvente inservible | Guía ilegible, en silencio o que no dura lo de la mezcla (±2 s): se entrega igual, sin envolvente, con aviso; el Núcleo vuelve a validar y descarta una que no cuadre | Una mejora de la boca no debe tumbar una canción de 20 minutos de cocina |
| Servicio externo | MusicBrainz: una petición por segundo, `User-Agent` propio sin contacto inventado (`contacto` opcional), tiempo máximo total, un reintento tras 429/503. Si falla, aviso y la entrega sigue | Un servicio de terceros no puede frenar ni tumbar la cocina; y no se manda ningún dato del proyecto fuera |
| Fuente | Con link: solo YouTube, un video suelto, no en vivo, 45 s–12 min, normalizado a `watch?v=<id>`. Sin link: búsqueda y subida claramente oficial; si no, `no_encontrada` | «Un link cualquiera no basta». Sin aprobación del manager, un fan podría mandar cualquier URL |
| Seguridad | Título, artista y link de un fan van como argumento (nunca por un shell), con `--` antes del link; el título del archivo se limpia (rutas, nombres reservados de Windows, control) | Es texto de un fan que acaba en nombres de archivo y en una línea de comandos |
| Token | Solo en una variable de entorno; el YAML rechaza un campo `token` | Un secreto no vive en un archivo |

**Confirmado por el manager (2026-12-16):** la voz guía es la voz convertida y nivelada que deja la cocina, no el
`vocals.wav` de Demucs; el género se averigua por API/internet; el desfase de la boca se arregla de raíz.
**Por confirmar:** 15 s entre latidos, 15 min sin avance, 45 s–12 min de duración; y que MusicBrainz responda
como su documentación (se verifica en vivo con `vtshow cocina revisar --buscar … --artista …`).

## Pendientes de verificar antes del primer stream real

- Los nombres reales de las escenas de OBS en `personajes/pixela/escenas.yaml`.
- El resto de la Biblia de Pixela: personalidad pública, canon de stream, módulos, tarjetas, ejemplos y gustos (ver `personajes/pixela/biblia/LEEME.md`).
- Los *scopes* exactos de EventSub para canjes de puntos y mensajes retenidos por AutoMod (hito 5).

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
