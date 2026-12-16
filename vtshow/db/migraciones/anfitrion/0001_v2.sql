-- ════════════════════════════════════════════════════════════════════
-- vtshow · Núcleo v2 · esquema del ANFITRIÓN
-- Archivo: datos/anfitrion.db   (uno solo por instalación)
--
-- Guarda lo que es de la máquina, no de un personaje: qué personajes
-- existen, los turnos (uno a la vez), las autorizaciones de autonomía y
-- la cocina de canciones compartida (una a la vez).
--
-- Requiere SQLite >= 3.38. Los PRAGMA los pone vtshow.db.conexion.
-- Tiempos en ms desde epoch UTC, inyectados por el código.
-- ════════════════════════════════════════════════════════════════════

CREATE TABLE meta (
  clave TEXT PRIMARY KEY,
  valor TEXT NOT NULL
) STRICT;

CREATE TABLE personajes (
  slug          TEXT PRIMARY KEY
                  CHECK (length(slug) BETWEEN 2 AND 32
                         AND slug GLOB '[a-z]*' AND slug NOT GLOB '*[^a-z0-9-]*'),
  ruta_datos    TEXT NOT NULL UNIQUE,      -- datos/personajes/<slug>/
  zona_horaria  TEXT NOT NULL,             -- p. ej. America/Mexico_City
  activo        INTEGER NOT NULL DEFAULT 1 CHECK (activo IN (0,1)),
  creado_en     INTEGER NOT NULL
) STRICT;


-- ────────────────────────────────────────────────────────────────────
-- TURNOS: un solo stream a la vez en la máquina
-- ────────────────────────────────────────────────────────────────────

CREATE TABLE turnos (
  id              INTEGER PRIMARY KEY,
  personaje_slug  TEXT NOT NULL REFERENCES personajes(slug),
  inicio          INTEGER NOT NULL,
  fin             INTEGER NOT NULL,
  margen_ms       INTEGER NOT NULL DEFAULT 900000 CHECK (margen_ms >= 0),  -- 15 min entre turnos
  estado          TEXT NOT NULL DEFAULT 'programado'
                    CHECK (estado IN ('programado','preflight','en_curso','cerrando',
                                      'terminado','cancelado','fallido')),
  motivo          TEXT,
  creado_en       INTEGER NOT NULL,
  CHECK (fin > inicio),
  CHECK (estado NOT IN ('cancelado','fallido') OR motivo IS NOT NULL)
) STRICT;

-- Invariante: un solo turno activo en la máquina.
CREATE UNIQUE INDEX uq_un_turno_activo
  ON turnos ((estado IN ('preflight','en_curso','cerrando')))
  WHERE estado IN ('preflight','en_curso','cerrando');

CREATE INDEX ix_turnos_inicio ON turnos (inicio) WHERE estado = 'programado';

-- Invariante: ningún turno vigente se traslapa con otro, margen incluido.
CREATE TRIGGER tr_turnos_sin_traslape_ins
BEFORE INSERT ON turnos
WHEN NEW.estado IN ('programado','preflight','en_curso','cerrando') AND EXISTS (
  SELECT 1 FROM turnos t
  WHERE t.estado IN ('programado','preflight','en_curso','cerrando')
    AND NEW.inicio < t.fin + max(t.margen_ms, NEW.margen_ms)
    AND t.inicio < NEW.fin + max(t.margen_ms, NEW.margen_ms))
BEGIN
  SELECT RAISE(ABORT, 'turnos: se traslapa con otro turno (margen incluido)');
END;

-- Lo mismo al reprogramar (p. ej. «retrasa el stream hasta las 7:25»).
CREATE TRIGGER tr_turnos_sin_traslape_upd
BEFORE UPDATE OF inicio, fin, margen_ms, estado ON turnos
WHEN NEW.estado IN ('programado','preflight','en_curso','cerrando') AND EXISTS (
  SELECT 1 FROM turnos t
  WHERE t.id <> NEW.id
    AND t.estado IN ('programado','preflight','en_curso','cerrando')
    AND NEW.inicio < t.fin + max(t.margen_ms, NEW.margen_ms)
    AND t.inicio < NEW.fin + max(t.margen_ms, NEW.margen_ms))
BEGIN
  SELECT RAISE(ABORT, 'turnos: se traslapa con otro turno (margen incluido)');
END;


-- ────────────────────────────────────────────────────────────────────
-- AUTORIZACIONES: la confirmación del manager, registrada y con caducidad
-- ────────────────────────────────────────────────────────────────────

-- Un turno solo arranca si una autorización vigente cubre todo el turno.
-- Puede ser por sesión (ventana corta) o por adelantado (máx. 30 días).
CREATE TABLE autorizaciones (
  id              INTEGER PRIMARY KEY,
  personaje_slug  TEXT NOT NULL REFERENCES personajes(slug),
  tipo            TEXT NOT NULL CHECK (tipo IN ('autonomia')),
  desde           INTEGER NOT NULL,
  hasta           INTEGER NOT NULL,
  otorgada_por    TEXT NOT NULL CHECK (otorgada_por = 'manager'),
  via             TEXT NOT NULL CHECK (via IN ('muse','panel')),
  comando_ref     TEXT,                    -- clave del comando que la otorgó
  otorgada_en     INTEGER NOT NULL,
  revocada_en     INTEGER,
  CHECK (hasta > desde),
  CONSTRAINT autorizacion_max_30_dias CHECK (hasta - desde <= 2592000000)  -- renovar es explícito
) STRICT;

CREATE TRIGGER tr_turno_requiere_autorizacion
BEFORE UPDATE OF estado ON turnos
WHEN NEW.estado = 'preflight' AND NOT EXISTS (
  SELECT 1 FROM autorizaciones a
  WHERE a.personaje_slug = NEW.personaje_slug
    AND a.tipo = 'autonomia'
    AND a.revocada_en IS NULL
    AND a.desde <= NEW.inicio
    AND a.hasta >= NEW.fin)
BEGIN
  SELECT RAISE(ABORT, 'turnos: no hay autorizacion vigente del manager que cubra este turno');
END;


-- ────────────────────────────────────────────────────────────────────
-- COCINA DE CANCIONES (recurso de la máquina, compartido por personajes)
-- ────────────────────────────────────────────────────────────────────

CREATE TABLE trabajos_cocina (
  id              INTEGER PRIMARY KEY,
  personaje_slug  TEXT NOT NULL REFERENCES personajes(slug),
  cancion_ref     INTEGER NOT NULL,        -- canciones.id en la base del personaje
  prioridad       INTEGER NOT NULL DEFAULT 5 CHECK (prioridad BETWEEN 0 AND 9),  -- manager antes que chat
  estado          TEXT NOT NULL DEFAULT 'pendiente'
                    CHECK (estado IN ('pendiente','cocinando','verificando','lista',
                                      'fallida','cancelada')),
  lease_dueno     TEXT,
  lease_hasta     INTEGER,
  intentos        INTEGER NOT NULL DEFAULT 0,
  max_intentos    INTEGER NOT NULL DEFAULT 2 CHECK (max_intentos >= 1),
  resultado       TEXT CHECK (resultado IS NULL OR json_valid(resultado)),
  archivo_ref     TEXT,
  sha256          TEXT,
  error           TEXT,
  creado_en       INTEGER NOT NULL,
  empezado_en     INTEGER,
  terminado_en    INTEGER,
  CONSTRAINT cocina_en_curso_requiere_lease
    CHECK (estado NOT IN ('cocinando','verificando') OR (lease_dueno IS NOT NULL AND lease_hasta IS NOT NULL)),
  CONSTRAINT cocina_lista_requiere_archivo CHECK (estado <> 'lista' OR (archivo_ref IS NOT NULL AND sha256 IS NOT NULL)),
  CONSTRAINT cocina_fallida_requiere_error CHECK (estado <> 'fallida' OR error IS NOT NULL)
) STRICT;

-- Invariante: UNA sola cocina viva en la máquina (cocinando o verificando).
-- Aunque haya dos trabajadores por error, el segundo no puede arrancar.
CREATE UNIQUE INDEX uq_una_cocina_viva
  ON trabajos_cocina ((estado IN ('cocinando','verificando')))
  WHERE estado IN ('cocinando','verificando');

-- Invariante: una canción no se cocina dos veces a la vez.
CREATE UNIQUE INDEX uq_un_trabajo_por_cancion
  ON trabajos_cocina (personaje_slug, cancion_ref)
  WHERE estado IN ('pendiente','cocinando','verificando','lista');

CREATE INDEX ix_cocina_pendiente
  ON trabajos_cocina (prioridad, creado_en) WHERE estado = 'pendiente';


-- ────────────────────────────────────────────────────────────────────
-- SALUD DE LA MÁQUINA
-- ────────────────────────────────────────────────────────────────────

CREATE TABLE latidos (
  componente         TEXT PRIMARY KEY,     -- programador, cocina, nucleo, ...
  ultimo_trabajo_en  INTEGER NOT NULL,
  detalle            TEXT
) STRICT;

CREATE TABLE alarmas (
  id             INTEGER PRIMARY KEY,
  fuente         TEXT NOT NULL,
  severidad      TEXT NOT NULL CHECK (severidad IN ('info','aviso','critica')),
  mensaje        TEXT NOT NULL,
  creada_en      INTEGER NOT NULL,
  reconocida_en  INTEGER
) STRICT;

INSERT INTO meta (clave, valor) VALUES ('schema_version', '2.0.0');
