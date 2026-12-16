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

## Pendientes de verificar antes del primer stream real

- Los nombres reales de las escenas de OBS en `personajes/pixela/escenas.yaml`.
- El canon de Pixela en `personajes/pixela/personalidad.md` (hoy es un resumen).
- Los *scopes* exactos de EventSub para canjes de puntos y mensajes retenidos por AutoMod (hito 5).
