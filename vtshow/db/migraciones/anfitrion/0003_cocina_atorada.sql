-- vtshow · anfitrión · 0003
-- Una cocina que deja de latir NO se reintenta sola (lección del 2026-12-15: dos
-- puentes vivos lanzaron cocinas en paralelo y marcaron en error una canción
-- cuya cocina seguía viva en la PC). Ahora queda «atorada»: sigue contando como
-- la cocina viva, así que nadie más cocina; si su trabajador vuelve a latir, la
-- retoma; y destrabarla (reintentar o descartar) es decisión del manager, nunca
-- un timeout silencioso.

CREATE TABLE trabajos_cocina_nueva (
  id              INTEGER PRIMARY KEY,
  personaje_slug  TEXT NOT NULL REFERENCES personajes(slug),
  cancion_ref     INTEGER NOT NULL,
  prioridad       INTEGER NOT NULL DEFAULT 5 CHECK (prioridad BETWEEN 0 AND 9),
  estado          TEXT NOT NULL DEFAULT 'pendiente'
                    CHECK (estado IN ('pendiente','cocinando','verificando','atorada','lista',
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
    CHECK (estado NOT IN ('cocinando','verificando','atorada') OR (lease_dueno IS NOT NULL AND lease_hasta IS NOT NULL)),
  CONSTRAINT cocina_lista_requiere_archivo CHECK (estado <> 'lista' OR (archivo_ref IS NOT NULL AND sha256 IS NOT NULL)),
  CONSTRAINT cocina_fallida_requiere_error CHECK (estado NOT IN ('fallida','atorada') OR error IS NOT NULL)
) STRICT;

INSERT INTO trabajos_cocina_nueva SELECT * FROM trabajos_cocina;
DROP TABLE trabajos_cocina;
ALTER TABLE trabajos_cocina_nueva RENAME TO trabajos_cocina;

-- Invariante: UNA sola cocina viva en la máquina; una atorada también cuenta.
CREATE UNIQUE INDEX uq_una_cocina_viva
  ON trabajos_cocina ((estado IN ('cocinando','verificando','atorada')))
  WHERE estado IN ('cocinando','verificando','atorada');

CREATE UNIQUE INDEX uq_un_trabajo_por_cancion
  ON trabajos_cocina (personaje_slug, cancion_ref)
  WHERE estado IN ('pendiente','cocinando','verificando','atorada','lista');

CREATE INDEX ix_cocina_pendiente
  ON trabajos_cocina (prioridad, creado_en) WHERE estado = 'pendiente';

UPDATE meta SET valor = '2.0.2' WHERE clave = 'schema_version';
