# Importar la comunidad del sistema actual (`fans.json`)

El sistema actual guarda su comunidad en un archivo `fans.json`. Ese archivo
es **dato de fans**: vive fuera del repo (en el NAS del manager) y jamás entra
al repo, a un issue, al CI ni a los logs. Este documento describe solo su
**estructura** (nombres de campos y tipos), con un ejemplo inventado.

```bash
vtshow comunidad importar <fans.json> --personaje <slug> [--revisar]
```

- `--revisar` no escribe nada: imprime solo conteos (personas, identidades,
  interacciones, DMs descartadas, temas, reglas, vínculos). Nunca nombres.
- Sin `--revisar` importa a la base del personaje, pasando por las funciones
  de `vtshow/nucleo/comunidad.py` (nada de SQL directo).
- Es idempotente: reimportar el mismo archivo no duplica personas,
  identidades, interacciones, temas ni reglas.

## Formato del archivo

Raíz: `account` (str), `generated_at` (str), `followers_snapshot` (obj),
`interactions[]`, `people[]`, `notas_cobertura[]` (str),
`identidades_entre_redes` (obj).

`people[]` — siempre: `key`, `username`, `name`, `first_seen`, `last_seen`,
`notas`. Casi siempre: `platform_ids` (obj plataforma→id), `platforms[]`,
`profile_url`, `role` (`fan` / `equipo_lunika` / `manager` / `propia`),
`tags[]`, `temas[]`, `identidad_unificada` (obj), `propuestas_conversacion[]`.

`interactions[]` — siempre: `id`, `author_username`, `author_name` (puede ser
null), `created_at`, `platform`, `source`, `text`, `replies[]`,
`rika_reply_status`, `temas[]`. Casi siempre: `author_id`, `sentiment`,
`tags[]`, `post_id`, `post_url`, `post_caption_short`, `comment_id`,
`rika_reply`. Plataformas: instagram, threads, youtube, facebook, tiktok,
twitch, ko-fi.

`identidades_entre_redes`: `descripcion`, `alcance_todas_las_redes`,
`reglas[]`, `vinculos_confirmados[]`, `vinculos_probables[]`,
`no_confundir[]`, `sin_vinculo_conocido[]`, `actualizado`. Cada vínculo trae
dos referencias a personas (por `key`, por usuario o por plataforma e id, en
las formas que usa el archivo).

Ejemplo **inventado** (nadie aquí existe):

```json
{
  "account": "cuenta_ejemplo",
  "generated_at": "2026-01-01T00:00:00Z",
  "people": [
    {"key": "fan_ejemplo", "username": "fan_ejemplo", "name": "Fan Ejemplo",
     "first_seen": "2026-01-01", "last_seen": "2026-01-02", "notas": "…",
     "platform_ids": {"instagram": "111"}, "platforms": ["instagram"],
     "role": "fan", "tags": [], "temas": ["videojuegos"]}
  ],
  "interactions": [
    {"id": "i1", "author_username": "fan_ejemplo", "author_name": "Fan Ejemplo",
     "author_id": "111", "created_at": "2026-01-01T10:00:00Z",
     "platform": "instagram", "source": "comentario", "text": "hola",
     "replies": [], "rika_reply_status": "enviada", "temas": ["videojuegos"]}
  ],
  "identidades_entre_redes": {"vinculos_confirmados": [], "vinculos_probables": [],
                              "no_confundir": []}
}
```

## Qué entra y qué no

| Del archivo | A la base del personaje |
|---|---|
| `people[]` (key, username, name, role) | persona e identidades por red (`platform_ids`); `ko-fi` entra como `kofi` y una red desconocida como `otra` |
| `role` | `fan`, `manager`, `equipo` (de `equipo_lunika`) o `propia`; equipo/propia/otra VTuber llevan además la regla `no_es_fan` |
| `tags[]` y `reglas[]` de la persona | reglas del motor cuando la etiqueta es una de las suyas: `no_recordar`, `ignorar_tema` (o `ignorar_tema:<tema>`), `tono_serio` → `tono_serio_y_escalar`, `permiso_contenido`, `no_es_fan` |
| `temas[]` de la persona | temas del fan, colgados de una de sus interacciones públicas importadas; sin ninguna, se cuentan como saltados |
| `interactions[]` públicas | interacciones (`source` decide el tipo: post, respuesta de hilo, chat, reacción; el resto, comentario) |
| interacciones con `source` de DM | **no se importan**: ni el texto ni la interacción |
| interacciones de alguien con `no_recordar` | se registran **sin texto** y restringidas |
| `vinculos_confirmados/probables/no_confundir` | vínculos entre identidades; el confirmado fusiona a las dos personas en una canónica. La `evidencia` original **no** se copia: el vínculo lleva una nota fija de que salió de esta importación |
| `nombre_real_privado`, `notas`, `nota*`/`note`, `evidencia` | **nunca** salen del sistema actual: el importador ni los lee |

El resumen del comando trae solo conteos y la huella corta del archivo:
ningún nombre, texto ni nota del `fans.json` aparece en la salida, en un log
o en un error del importador.
