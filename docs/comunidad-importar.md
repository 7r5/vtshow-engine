# Importar la comunidad del sistema actual (archivo de comunidad)

El sistema actual guarda su comunidad en un archivo JSON. Ese archivo es
**dato de fans**: vive fuera del repo (donde lo deje el manager) y jamás entra
al repo, a un issue, al CI ni a los logs. Este documento describe solo su
**estructura** (nombres de campos y tipos), con un ejemplo inventado, de forma
genérica: no corresponde a ningún personaje ni equipo concreto.

```bash
vtshow comunidad importar <archivo.json> --personaje <slug> [--revisar] [--mapeo-roles JSON]
```

- `--revisar` no escribe nada: valida el archivo e imprime solo conteos.
- `--mapeo-roles JSON` traduce roles propios del sistema de origen a los genéricos del esquema, p. ej. `--mapeo-roles '{"staff_interno": "equipo"}'`. Sin la opción, un rol desconocido entra como `fan`.
- Sin `--revisar` importa a la base del personaje. Todo el archivo se valida
  **antes** de escribir, y la escritura va en **una sola transacción**: un
  error deja la base exactamente como estaba.
- Las escrituras pasan por las funciones de `vtshow/nucleo/comunidad.py`
  (nada de SQL directo para escribir).
- Es idempotente: reimportar el mismo archivo no duplica personas,
  identidades, interacciones, temas ni reglas.
- El archivo se lee con `utf-8-sig`, así que el BOM que agrega Windows no
  estorba. Cualquier error del comando se imprime sin traceback y sin
  contenido del archivo: solo el tipo de problema y la posición.

## Formato del archivo

Raíz (objeto): `account` (str), `generated_at` (str), `people[]`,
`interactions[]`, `identidades_entre_redes` (obj). Las secciones pueden
faltar; lo que falta cuenta como vacío.

`people[]` — cada persona es un objeto con:

| Campo | Tipo | Notas |
|---|---|---|
| `key` | str | Llave estable de la persona en el archivo. Una llave duplicada rechaza el archivo. Si falta, se construye una con el `username` más la red o los `platform_ids`, para que el mismo username en dos redes nunca sea la misma persona. |
| `username` | str | Nombre de usuario visible. |
| `name` | str | Nombre público. Si no es texto, el archivo se rechaza. |
| `platform_ids` | obj plataforma→id | Si no es un objeto, el archivo se rechaza. |
| `platforms` | lista de str | Redes donde la persona aparece. |
| `role` | str | Rol en el sistema de origen (ver mapeo de roles). |
| `tags` / `reglas` | lista | Etiquetas y reglas; solo entran las reglas genéricas del motor. |
| `temas` | lista de str | Temas de la persona; un tema vacío o que no sea texto rechaza el archivo. |
| `cumpleanos` | obj `{dia, mes}` | Opcional; sin año. |

También puede traer campos privados (`notas`, nombres reales, etc.): el
importador **no los lee** y nunca llegan a la base.

`interactions[]` — cada interacción es un objeto con: `id` (o `comment_id` /
`message_id`), `author_username`, `author_name`, `author_id`, `created_at`,
`platform`, `source`, `text`, `post_url` (texto; otro tipo rechaza el
archivo), `sentiment`, `temas[]`. Puede traer campos extra propios del
sistema de origen (respuestas del personaje, notas internas, etc.): no se
importan.

`identidades_entre_redes`: `vinculos_confirmados[]`, `vinculos_probables[]`,
`no_confundir[]`. Cada vínculo trae dos referencias a personas: por `key`,
por usuario, o por plataforma e id, en un objeto (`{"a": …, "b": …}`) o en
una lista de dos.

Ejemplo **inventado** (nadie aquí existe):

```json
{
  "account": "cuenta_ejemplo",
  "generated_at": "2026-01-01T00:00:00Z",
  "people": [
    {"key": "fan_ejemplo", "username": "fan_ejemplo", "name": "Fan Ejemplo",
     "platform_ids": {"instagram": "111"}, "platforms": ["instagram"],
     "role": "fan", "tags": [], "temas": ["videojuegos"]}
  ],
  "interactions": [
    {"id": "i1", "author_username": "fan_ejemplo", "author_name": "Fan Ejemplo",
     "author_id": "111", "created_at": "2026-01-01T10:00:00Z",
     "platform": "instagram", "source": "comentario", "text": "hola",
     "post_url": "https://ejemplo.invalid/p/1", "sentiment": "positivo", "temas": []}
  ],
  "identidades_entre_redes": {"vinculos_confirmados": [], "vinculos_probables": [],
                              "no_confundir": []}
}
```

## Qué entra y qué no

| Del archivo | A la base del personaje |
|---|---|
| `people[]` | persona e identidades por red (`platform_ids`); `ko-fi` entra como `kofi` y una red desconocida como `otra`, con el id prefijado por su plataforma (`bluesky:123`), así dos plataformas desconocidas con el mismo id no colisionan. Sin `platform_ids`, la persona recibe una identidad estable: red `otra`, id = su `key`. |
| `role` | Solo los roles genéricos del esquema: `fan`, `manager`, `equipo`, `propia`, `otra_vtuber`. Un rol propio del sistema de origen se traduce con `mapeo_roles` (en la CLI: `--mapeo-roles JSON`); sin mapeo, un rol desconocido entra como `fan`. Equipo/propia/otra VTuber llevan además la regla `no_es_fan`. Reimportar revierte el rol al del archivo (equipo → fan también), pero solo si la entrada trae `role`: sin `role` no se pisa el rol que ya hubiera en el Núcleo. Si un vínculo confirmado une a dos personas, se decide un solo rol para la canónica después de vincular: gana cualquier rol distinto de `fan` sobre `fan`, así reimportar deja el rol estable. |
| `tags[]` y `reglas[]` | Reglas del motor cuando la etiqueta es una de las suyas: `no_recordar`, `ignorar_tema` (o `ignorar_tema:<tema>`), `tono_serio` → `tono_serio_y_escalar`, `permiso_contenido`, `no_es_fan`. |
| `temas[]` de la persona | Temas del fan, colgados de una de sus interacciones públicas importadas; sin ninguna, se cuentan como saltados. |
| `interactions[]` con fuente pública conocida | Interacciones. La fuente decide el tipo según la lista blanca: comentario, publicación/post, chat del stream, respuesta de hilo, reacción. |
| interacciones con cualquier otra fuente | **No se importan** (ni el texto ni la interacción) y solo se cuentan: la privacidad es por **lista blanca**, así que una fuente privada (DM, whisper, mensaje directo, inbox…) o simplemente desconocida nunca entra como comentario público. |
| interacciones sin `id`/`comment_id`/`message_id` | Se saltan y se cuentan; nunca se colapsan en un id `"None"` compartido. |
| interacciones sin `author_id` | No se inventa un id de plataforma con el username: se reutiliza una identidad ya existente de esa persona **en la red de la interacción**, o se salta y se cuenta si no hay ninguna en esa red. |
| `cumpleanos` | Se valida contra el calendario (sin año): el 31 de febrero rechaza el archivo al validar, antes de escribir; el 29 de febrero sí vale. |
| interacciones de alguien con `no_recordar` | Se registran **sin texto ni url** y restringidas. Si la regla se agrega **después** de una primera importación, al reimportar se borran el texto y la url de lo ya guardado y se marca restringido. |
| `sentiment` | Se traduce a `positivo` / `neutral` / `negativo` / `vulgar` (acepta equivalentes en inglés); cualquier otro valor se descarta (queda sin clasificación), nunca rompe el CHECK. |
| identidad por username | Solo se busca **dentro de la misma red**: si `(red, id)` no existe, una identidad con ese usuario en esa misma red reutiliza a su persona; el mismo username en dos redes son dos personas distintas. |
| `vinculos_confirmados/probables/no_confundir` | Vínculos entre identidades; el confirmado fusiona a las dos personas en una canónica. Una referencia **sin plataforma** reutiliza una identidad ya existente de la persona: no se inventa ningún id. Si el username de una referencia sin plataforma empata con más de una persona, la referencia no se resuelve: el vínculo se salta y se cuenta en `vinculos_saltados`. La `evidencia` original **no** se copia: el vínculo lleva una nota fija de que salió de esta importación. |
| campos privados (notas, nombres reales, evidencia…) | **Nunca** salen del sistema actual: el importador ni los lee. |

El resumen del comando trae solo conteos: ningún nombre, texto ni nota del
archivo aparece en la salida, en un log o en un error del importador.
