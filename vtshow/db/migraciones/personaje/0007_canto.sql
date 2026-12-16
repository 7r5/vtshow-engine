-- vtshow · personaje · 0007
-- El canto completo (regla del manager, 2026-12-16: «la parte de canto es
-- importante, arma bien todo eso»), portado del canto en vivo del sistema actual:
-- 1. Cada canción trae, además de la mezcla, la voz guía (el stem seco que mueve
--    la boca y nunca sale al aire), su género (y tramos de género) para la
--    rotación de expresiones con sombrero, y su letra con tiempos (karaoke).
-- 2. Paso `cantar` en las recetas, con el plan de canto que arma el Núcleo.
-- 3. Mientras canta, el personaje contesta el chat por texto: los mensajes al
--    chat aceptan origen 'cerebro'.
-- 4. Sin saludos de regreso (el manager los quitó, 2026-12-16): un saludo por
--    persona por stream. Se va la tabla `regresos` y `llegadas.visto_en`.

DROP TABLE regresos;
ALTER TABLE llegadas DROP COLUMN visto_en;

ALTER TABLE canciones ADD COLUMN guia_ref TEXT;
ALTER TABLE canciones ADD COLUMN guia_sha256 TEXT
  CONSTRAINT cancion_guia_con_sha CHECK (guia_ref IS NULL OR guia_sha256 IS NOT NULL);
ALTER TABLE canciones ADD COLUMN genero TEXT;
ALTER TABLE canciones ADD COLUMN tramos TEXT
  CONSTRAINT cancion_tramos_json CHECK (tramos IS NULL OR (json_valid(tramos) AND json_type(tramos) = 'array'));

CREATE TABLE letras (
  cancion_id  INTEGER NOT NULL REFERENCES canciones(id),
  n           INTEGER NOT NULL CHECK (n >= 1),
  inicio_ms   INTEGER NOT NULL CHECK (inicio_ms >= 0),
  fin_ms      INTEGER NOT NULL,
  texto       TEXT NOT NULL CHECK (length(trim(texto)) > 0),
  PRIMARY KEY (cancion_id, n),
  CONSTRAINT letra_dura_algo CHECK (fin_ms > inicio_ms)
) STRICT;

-- La letra va en orden y dentro de la canción: un karaoke desordenado no se muestra.
CREATE TRIGGER tr_letra_en_orden BEFORE INSERT ON letras
WHEN EXISTS (SELECT 1 FROM letras l WHERE l.cancion_id = NEW.cancion_id AND l.n < NEW.n AND l.inicio_ms > NEW.inicio_ms)
  OR NEW.fin_ms > COALESCE((SELECT duracion_ms FROM canciones WHERE id = NEW.cancion_id), NEW.fin_ms)
BEGIN
  SELECT RAISE(ABORT, 'letra: las líneas van en orden y dentro de la canción');
END;

-- mensajes_chat con origen 'cerebro' (respuestas por texto mientras canta).
DROP TRIGGER tr_chat_solo_al_aire;
DROP INDEX uq_un_envio_por_red;
DROP INDEX ix_chat_pendientes;
CREATE TABLE mensajes_chat_nueva (
  id                  INTEGER PRIMARY KEY,
  sesion_id           INTEGER NOT NULL REFERENCES sesiones(id),
  red                 TEXT NOT NULL,
  texto               TEXT NOT NULL CHECK (length(trim(texto)) > 0 AND length(texto) <= 500),
  origen              TEXT NOT NULL CHECK (origen IN ('enlace','receta','manager','cerebro')),
  enlace              TEXT,                    -- clave de chat.yaml cuando es un link
  tarea_id            INTEGER REFERENCES tareas(id),
  clave_idempotencia  TEXT NOT NULL UNIQUE,
  estado              TEXT NOT NULL DEFAULT 'pendiente'
                        CHECK (estado IN ('pendiente','enviando','enviado','fallido','caducado','cancelado')),
  lease_dueno         TEXT,
  lease_hasta         INTEGER,
  intentos            INTEGER NOT NULL DEFAULT 0,
  creado_en           INTEGER NOT NULL,
  caduca_en           INTEGER NOT NULL,
  enviado_en          INTEGER,
  error               TEXT,
  CONSTRAINT chat_enviado_con_fecha CHECK (estado <> 'enviado' OR enviado_en IS NOT NULL),
  CONSTRAINT chat_enviando_con_lease CHECK (estado <> 'enviando' OR (lease_dueno IS NOT NULL AND lease_hasta IS NOT NULL)),
  CONSTRAINT chat_enlace_con_clave CHECK ((origen = 'enlace') = (enlace IS NOT NULL))
) STRICT;
INSERT INTO mensajes_chat_nueva SELECT * FROM mensajes_chat;
DROP TABLE mensajes_chat;
ALTER TABLE mensajes_chat_nueva RENAME TO mensajes_chat;
CREATE INDEX ix_chat_pendientes ON mensajes_chat (red, estado, creado_en) WHERE estado = 'pendiente';
CREATE UNIQUE INDEX uq_un_envio_por_red ON mensajes_chat (red) WHERE estado = 'enviando';
CREATE TRIGGER tr_chat_solo_al_aire BEFORE INSERT ON mensajes_chat
WHEN (SELECT estado FROM sesiones WHERE id = NEW.sesion_id) NOT IN ('en_vivo','cierre')
BEGIN
  SELECT RAISE(ABORT, 'chat: solo se escribe al chat con el stream al aire');
END;

DROP TRIGGER tr_pasos_en_orden;
DROP TRIGGER tr_tarea_compuesta_completa;
DROP INDEX uq_un_paso_en_curso;

CREATE TABLE pasos_nueva (
  id            INTEGER PRIMARY KEY,
  tarea_id      INTEGER NOT NULL REFERENCES tareas(id),
  n             INTEGER NOT NULL CHECK (n >= 1),
  tipo          TEXT NOT NULL CHECK (tipo IN ('decir','esperar_fin_audio','escena',
                                              'reproducir_medio','expresion','celebracion',
                                              'saludar_llegados','pausa',
                                              'musica','volumen','detener_musica','chat','cantar')),
  texto         TEXT,
  parametros    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(parametros)),
  estado        TEXT NOT NULL DEFAULT 'pendiente'
                  CHECK (estado IN ('pendiente','en_curso','verificando','hecho','fallido','saltado')),
  obligatorio   INTEGER NOT NULL DEFAULT 1 CHECK (obligatorio IN (0,1)),
  intentos      INTEGER NOT NULL DEFAULT 0,
  max_intentos  INTEGER NOT NULL DEFAULT 3 CHECK (max_intentos >= 1),
  verificacion  TEXT CHECK (verificacion IS NULL OR json_valid(verificacion)),
  empezado_en   INTEGER,
  terminado_en  INTEGER,
  UNIQUE (tarea_id, n),
  CONSTRAINT paso_decir_requiere_texto CHECK (tipo <> 'decir' OR texto IS NOT NULL),
  CONSTRAINT paso_chat_requiere_texto CHECK (tipo <> 'chat' OR texto IS NOT NULL),
  CONSTRAINT paso_cantar_requiere_plan CHECK (tipo <> 'cantar' OR json_extract(parametros, '$.plan.mezcla') IS NOT NULL),
  CONSTRAINT paso_obligatorio_no_se_salta CHECK (estado <> 'saltado' OR obligatorio = 0),
  CONSTRAINT paso_hecho_requiere_evidencia
    CHECK (estado <> 'hecho' OR tipo = 'pausa' OR verificacion IS NOT NULL),
  CONSTRAINT paso_volumen_requiere_nivel
    CHECK (tipo <> 'volumen' OR json_extract(parametros, '$.nivel') BETWEEN 0 AND 1)
) STRICT;

INSERT INTO pasos_nueva (id, tarea_id, n, tipo, texto, parametros, estado, obligatorio, intentos, max_intentos,
                         verificacion, empezado_en, terminado_en)
SELECT id, tarea_id, n, tipo, texto, parametros, estado, obligatorio, intentos, max_intentos,
       verificacion, empezado_en, terminado_en FROM pasos;
DROP TABLE pasos;
ALTER TABLE pasos_nueva RENAME TO pasos;

CREATE UNIQUE INDEX uq_un_paso_en_curso
  ON pasos (tarea_id) WHERE estado IN ('en_curso','verificando');

CREATE TRIGGER tr_pasos_en_orden
BEFORE UPDATE OF estado ON pasos
WHEN NEW.estado = 'en_curso' AND EXISTS (
  SELECT 1 FROM pasos p
  WHERE p.tarea_id = NEW.tarea_id AND p.n < NEW.n AND p.estado NOT IN ('hecho','saltado'))
BEGIN
  SELECT RAISE(ABORT, 'receta: los pasos se ejecutan en orden');
END;

CREATE TRIGGER tr_tarea_compuesta_completa
BEFORE UPDATE OF estado ON tareas
WHEN NEW.estado = 'hecha' AND EXISTS (
  SELECT 1 FROM pasos WHERE tarea_id = NEW.id AND estado NOT IN ('hecho','saltado'))
BEGIN
  SELECT RAISE(ABORT, 'receta: no se puede cerrar una tarea con pasos sin terminar');
END;

UPDATE meta SET valor = '2.0.6' WHERE clave = 'schema_version';
