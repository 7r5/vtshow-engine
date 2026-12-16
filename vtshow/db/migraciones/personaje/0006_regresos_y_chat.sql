-- vtshow · personaje · 0006
-- 1. Volver a saludar (regla del manager, 2026-12-16: «el enfoque al público es
--    cercano»): a quien regresa tras un rato, o vuelve a decir «hola», se le
--    saluda otra vez, con tope por persona. `llegadas.visto_en` guarda la
--    última vez que se le vio en el stream; cada regreso queda en `regresos`.
-- 2. Mensajes al chat: el personaje escribe en el chat como la cuenta del canal (links
--    de sus redes cuando las menciona, avisos de las recetas, lo que pida el
--    manager). Bandeja durable con lease: la ingesta los toma y los manda.
-- 3. Paso `chat` en las recetas (se reconstruye `pasos` para el nuevo CHECK,
--    igual que en 0004).

ALTER TABLE llegadas ADD COLUMN visto_en INTEGER;

CREATE TABLE regresos (
  id               INTEGER PRIMARY KEY,
  sesion_id        INTEGER NOT NULL REFERENCES sesiones(id),
  persona_id       INTEGER NOT NULL REFERENCES personas(id),
  llegada_id       INTEGER NOT NULL REFERENCES llegadas(id),
  regreso_en       INTEGER NOT NULL,
  ausente_ms       INTEGER NOT NULL CHECK (ausente_ms >= 0),
  motivo           TEXT NOT NULL CHECK (motivo IN ('volvio','saludo_otra_vez')),
  saludo_tarea_id  INTEGER REFERENCES tareas(id),
  saludado_en      INTEGER,
  CONSTRAINT regreso_saludado_requiere_tarea CHECK (saludado_en IS NULL OR saludo_tarea_id IS NOT NULL)
) STRICT;
CREATE INDEX ix_regresos ON regresos (sesion_id, persona_id);

-- Un regreso solo existe para alguien que ya llegó y ya fue saludado en esa sesión.
CREATE TRIGGER tr_regreso_despues_del_saludo BEFORE INSERT ON regresos
WHEN NOT EXISTS (SELECT 1 FROM llegadas l WHERE l.id = NEW.llegada_id AND l.sesion_id = NEW.sesion_id
                 AND l.persona_id = NEW.persona_id AND l.saludada_en IS NOT NULL)
BEGIN
  SELECT RAISE(ABORT, 'saludos: un regreso solo cuenta para quien ya fue saludado');
END;

CREATE TABLE mensajes_chat (
  id                  INTEGER PRIMARY KEY,
  sesion_id           INTEGER NOT NULL REFERENCES sesiones(id),
  red                 TEXT NOT NULL,
  texto               TEXT NOT NULL CHECK (length(trim(texto)) > 0 AND length(texto) <= 500),
  origen              TEXT NOT NULL CHECK (origen IN ('enlace','receta','manager')),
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
CREATE INDEX ix_chat_pendientes ON mensajes_chat (red, estado, creado_en) WHERE estado = 'pendiente';
-- Uno a la vez por red: el ritmo de envío lo marca el Núcleo, no quien manda.
CREATE UNIQUE INDEX uq_un_envio_por_red ON mensajes_chat (red) WHERE estado = 'enviando';

-- Al chat solo se escribe con el stream al aire (ni antes ni después).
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
                                              'musica','volumen','detener_musica','chat')),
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

UPDATE meta SET valor = '2.0.5' WHERE clave = 'schema_version';
