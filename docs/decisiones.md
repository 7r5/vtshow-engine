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

### Contradicciones encontradas (pendientes de decisión del manager)

1. **Quién es 7r5.** `canon_core.md` dice que 7r5 es su *moderador*, anónimo, y que si preguntan quién la creó desvíe; el documento de la Biblia (§3.1) dice que si preguntan por su creador o manager dice «7r5» abiertamente. La personalidad pública manda, pero no está en el repo.
2. **Saludar otra vez.** `canon_core.md`: «a quien llega se le saluda cada vez que entra o saluda». vtshow v2 saluda una vez por sesión (los «hola» siguientes los responde el Cerebro como chat normal).
3. **Interrumpir.** `canon_core.md`: un follow, sub o donación «detiene la frase en curso». vtshow v2 no corta a media frase: la alerta salta la fila y sale al terminar la línea en curso (unos segundos).

## Pendientes de verificar antes del primer stream real

- Los nombres reales de las escenas de OBS en `personajes/pixela/escenas.yaml`.
- El resto de la Biblia de Pixela: personalidad pública, canon de stream, módulos, tarjetas, ejemplos y gustos (ver `personajes/pixela/biblia/LEEME.md`).
- Los *scopes* exactos de EventSub para canjes de puntos y mensajes retenidos por AutoMod (hito 5).
