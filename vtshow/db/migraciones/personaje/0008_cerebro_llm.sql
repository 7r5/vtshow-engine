-- vtshow · personaje · 0008
-- El Cerebro con un LLM de verdad (OpenAI):
-- 1. El libro del gasto: cada llamada HTTP al LLM deja una fila, con o sin éxito
--    (2026-12-14: el Cerebro llamó a OpenAI en vacío 8,515 veces y nadie lo vio).
--    Los topes diario y mensual se calculan de aquí, así que reiniciar no los borra.
--    El libro solo se agrega: lo gastado no se corrige ni se borra.
-- 2. La memoria de streams: fragmentos de MEMORIA-STREAMS.md (que vive fuera del
--    repo), importados ya sin datos protegidos, con búsqueda de texto completo.

CREATE TABLE consumo_llm (
  id                INTEGER PRIMARY KEY,
  creado_en         INTEGER NOT NULL,
  proposito         TEXT NOT NULL CHECK (proposito IN ('turno','redaccion','prueba')),
  modelo            TEXT NOT NULL CHECK (length(trim(modelo)) > 0),
  resultado         TEXT NOT NULL CHECK (resultado IN
                      ('ok','incompleto','rechazo_del_modelo','json_invalido','error_http','error_red')),
  http_estado       INTEGER,
  entrada_tokens    INTEGER NOT NULL DEFAULT 0 CHECK (entrada_tokens >= 0),
  cacheados_tokens  INTEGER NOT NULL DEFAULT 0 CHECK (cacheados_tokens >= 0),
  salida_tokens     INTEGER NOT NULL DEFAULT 0 CHECK (salida_tokens >= 0),
  costo_microusd    INTEGER NOT NULL DEFAULT 0 CHECK (costo_microusd >= 0),   -- 1 000 000 = 1 USD
  detalle           TEXT CHECK (detalle IS NULL OR length(detalle) <= 300),
  CONSTRAINT consumo_cacheados_dentro_de_la_entrada CHECK (cacheados_tokens <= entrada_tokens)
) STRICT;
CREATE INDEX ix_consumo_creado ON consumo_llm (creado_en);

CREATE TRIGGER tr_consumo_no_se_corrige BEFORE UPDATE ON consumo_llm
BEGIN SELECT RAISE(ABORT, 'consumo: el libro del gasto solo se agrega'); END;
CREATE TRIGGER tr_consumo_no_se_borra BEFORE DELETE ON consumo_llm
BEGIN SELECT RAISE(ABORT, 'consumo: el libro del gasto solo se agrega'); END;

CREATE TABLE memoria_fragmentos (
  id             INTEGER PRIMARY KEY,
  fuente         TEXT NOT NULL CHECK (length(trim(fuente)) > 0),     -- nombre del archivo, sin ruta
  tipo           TEXT NOT NULL CHECK (tipo IN ('stream','bitacora')),
  fecha          TEXT CHECK (fecha IS NULL OR fecha GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  titulo         TEXT NOT NULL CHECK (length(trim(titulo)) > 0),
  parte          INTEGER NOT NULL CHECK (parte >= 1),
  texto          TEXT NOT NULL CHECK (length(trim(texto)) > 0),
  huella         TEXT NOT NULL UNIQUE,                               -- SHA-256 del texto ya limpio
  importado_en   INTEGER NOT NULL
) STRICT;

-- Un fragmento no se edita: se vuelve a importar.
CREATE TRIGGER tr_memoria_no_se_edita BEFORE UPDATE ON memoria_fragmentos
BEGIN SELECT RAISE(ABORT, 'memoria: un fragmento no se edita, se vuelve a importar'); END;

CREATE VIRTUAL TABLE memoria_fts USING fts5(
  titulo, texto, content='memoria_fragmentos', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2');

CREATE TRIGGER tr_memoria_fts_alta AFTER INSERT ON memoria_fragmentos BEGIN
  INSERT INTO memoria_fts (rowid, titulo, texto) VALUES (new.id, new.titulo, new.texto);
END;
CREATE TRIGGER tr_memoria_fts_baja AFTER DELETE ON memoria_fragmentos BEGIN
  INSERT INTO memoria_fts (memoria_fts, rowid, titulo, texto) VALUES ('delete', old.id, old.titulo, old.texto);
END;

CREATE TABLE memoria_importaciones (
  id             INTEGER PRIMARY KEY,
  fuente         TEXT NOT NULL,
  sha256         TEXT NOT NULL,          -- del archivo completo (para saber si cambió)
  importado_en   INTEGER NOT NULL,
  resumen        TEXT NOT NULL CHECK (json_valid(resumen))
) STRICT;
