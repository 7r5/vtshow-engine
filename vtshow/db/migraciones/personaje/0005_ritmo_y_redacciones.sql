-- vtshow · personaje · 0005
-- 1. Espectadores reportados por la ingesta: con el ritmo del chat deciden si el
--    show está tranquilo (responder todo, desarrollar cada cosa) o concurrido
--    (elegir a quién responder y dejar ir lo que esperó demasiado).
-- 2. Redacciones: líneas que el Cerebro escribe en el momento a partir de una
--    descripción («comenta en corto la canción que acabas de cantar»), en vez
--    de frases fijas. Se piden en cuanto la tarea entra a la fila; la tarea ya
--    trae su frase de respaldo, así que si el Cerebro no llega a tiempo suena
--    el respaldo: nunca hay silencio ni espera larga por el LLM.

CREATE TABLE audiencia (
  id            INTEGER PRIMARY KEY,
  sesion_id     INTEGER REFERENCES sesiones(id),
  red           TEXT NOT NULL,
  espectadores  INTEGER NOT NULL CHECK (espectadores >= 0),
  medido_en     INTEGER NOT NULL
) STRICT;
CREATE INDEX ix_audiencia ON audiencia (red, medido_en);

CREATE TABLE redacciones (
  id            INTEGER PRIMARY KEY,
  clave         TEXT NOT NULL UNIQUE,              -- la lleva el paso (o la tarea) que la dirá
  tarea_id      INTEGER NOT NULL REFERENCES tareas(id),
                                                   -- quien la dirá; al ceder la voz pasa a la tarea que sigue
  tipo          TEXT NOT NULL,                     -- cancion, sub, saludo, bits, acuse_cancion...
  descripcion   TEXT NOT NULL CHECK (length(trim(descripcion)) > 0),
  debe_incluir  TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(debe_incluir)),   -- nombres que no pueden faltar
  emocion       TEXT,
  largo_maximo  INTEGER CHECK (largo_maximo IS NULL OR largo_maximo >= 20),   -- «más corto» que lo normal
  respaldo      TEXT NOT NULL CHECK (length(trim(respaldo)) > 0),
  estado        TEXT NOT NULL DEFAULT 'pendiente'
                  CHECK (estado IN ('pendiente','lista','usada','tarde','obsoleta')),
  texto         TEXT,
  intentos      INTEGER NOT NULL DEFAULT 0,
  motivo        TEXT,                              -- por qué se rechazó el último intento
  creada_en     INTEGER NOT NULL,
  espera_hasta  INTEGER NOT NULL,                  -- la voz la espera hasta aquí; después suena el respaldo
  resuelta_en   INTEGER,
  CONSTRAINT redaccion_con_texto CHECK (estado NOT IN ('lista','usada') OR texto IS NOT NULL),
  CONSTRAINT redaccion_espera_valida CHECK (espera_hasta >= creada_en)
) STRICT;
CREATE INDEX ix_redacciones_pendientes ON redacciones (estado, espera_hasta) WHERE estado = 'pendiente';
CREATE INDEX ix_redacciones_tarea ON redacciones (tarea_id);

-- Una redacción que ya se usó, llegó tarde o quedó obsoleta no revive ni cambia
-- de texto: lo que se dijo al aire es lo que quedó registrado.
CREATE TRIGGER tr_redaccion_cerrada BEFORE UPDATE OF estado, texto ON redacciones
WHEN OLD.estado IN ('usada','tarde','obsoleta') AND (NEW.estado <> OLD.estado OR NEW.texto IS NOT OLD.texto)
BEGIN
  SELECT RAISE(ABORT, 'redaccion cerrada: ya se uso, llego tarde o quedo obsoleta');
END;

UPDATE meta SET valor = '2.0.4' WHERE clave = 'schema_version';
