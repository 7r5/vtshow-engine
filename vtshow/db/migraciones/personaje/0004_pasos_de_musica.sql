-- vtshow · personaje · 0004
-- Pasos de música y volumen para recetas que mezclan en vivo (saludo sonidero):
--   musica          arranca una pista de fondo (en volumen 0 si la receta no dice otro)
--   volumen         lleva la música a un nivel en una duración, y se verifica leyendo el volumen real
--   detener_musica  la apaga
-- SQLite no cambia un CHECK con ALTER: se reconstruye la tabla con los mismos datos,
-- índices y triggers (procedimiento de 12 pasos de la documentación de SQLite).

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
                                              'musica','volumen','detener_musica')),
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

UPDATE meta SET valor = '2.0.3' WHERE clave = 'schema_version';
