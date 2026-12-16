-- ════════════════════════════════════════════════════════════════════
-- vtshow · Núcleo v2 · esquema POR PERSONAJE
-- Archivo: datos/personajes/<slug>/nucleo.db   (un archivo por personaje)
--
-- Requiere SQLite >= 3.38 (STRICT, RETURNING, columnas generadas, JSON).
-- Los PRAGMA (foreign_keys, WAL, busy_timeout) los pone vtshow.db.conexion.
--
-- Convenciones
--   · Tiempos: INTEGER, milisegundos desde epoch UTC. El reloj lo inyecta
--     el código (nunca 'now' en SQL), para que las pruebas sean deterministas.
--   · JSON: TEXT validado con json_valid().
--   · Solo el Núcleo abre este archivo. Todo lo demás pasa por su API.
--   · Las invariantes viven aquí: si el código se equivoca, la base se niega.
-- ════════════════════════════════════════════════════════════════════

CREATE TABLE meta (
  clave TEXT PRIMARY KEY,
  valor TEXT NOT NULL
) STRICT;
-- Claves esperadas: schema_version, personaje_slug, zona_horaria.


-- ────────────────────────────────────────────────────────────────────
-- SESIONES
-- ────────────────────────────────────────────────────────────────────

CREATE TABLE sesiones (
  id                 INTEGER PRIMARY KEY,
  turno_ref          INTEGER,            -- id del turno en anfitrion.db (sin FK entre archivos)
  estado             TEXT NOT NULL DEFAULT 'programada'
                       CHECK (estado IN ('programada','preflight','espera','en_vivo',
                                         'cierre','terminada','abortada')),
  inicio_programado  INTEGER NOT NULL,
  fin_programado     INTEGER NOT NULL,
  inicio_real        INTEGER,
  fin_real           INTEGER,
  motivo_fin         TEXT,
  creada_en          INTEGER NOT NULL,
  CHECK (fin_programado > inicio_programado)
) STRICT;

-- Invariante: una sola sesión activa por personaje.
CREATE UNIQUE INDEX uq_sesion_activa
  ON sesiones ((estado IN ('preflight','espera','en_vivo','cierre')))
  WHERE estado IN ('preflight','espera','en_vivo','cierre');


-- ────────────────────────────────────────────────────────────────────
-- COMUNIDAD (módulo compartido con Muse)
-- ────────────────────────────────────────────────────────────────────

-- Persona canónica. A propósito NO existe columna de nombre real:
-- lo que no se guarda no se puede filtrar.
CREATE TABLE personas (
  id              INTEGER PRIMARY KEY,
  nombre_publico  TEXT NOT NULL CHECK (length(trim(nombre_publico)) > 0),
  rol             TEXT NOT NULL DEFAULT 'fan'
                    CHECK (rol IN ('fan','manager','equipo','propia','otra_vtuber')),
  rankea          INTEGER GENERATED ALWAYS AS (rol = 'fan') VIRTUAL,
  notas_internas  TEXT,                  -- nunca se expone al Cerebro ni al aire
  fusionada_en    INTEGER REFERENCES personas(id),  -- si se fusionó, apunta a la canónica
  desde           INTEGER NOT NULL,
  creada_en       INTEGER NOT NULL,
  CHECK (fusionada_en IS NULL OR fusionada_en <> id)
) STRICT;

-- Una cuenta en una red. Siempre pertenece a una persona canónica.
CREATE TABLE identidades (
  id             INTEGER PRIMARY KEY,
  persona_id     INTEGER NOT NULL REFERENCES personas(id),
  red            TEXT NOT NULL CHECK (red IN ('twitch','youtube','instagram','threads',
                                              'facebook','tiktok','kofi','discord','otra')),
  id_plataforma  TEXT NOT NULL,          -- id estable de la plataforma, no el username
  usuario        TEXT,                   -- username visible (puede cambiar)
  creada_en      INTEGER NOT NULL,
  UNIQUE (red, id_plataforma)
) STRICT;
CREATE INDEX ix_identidades_persona ON identidades (persona_id);

-- Vínculos entre cuentas. Nunca se fusiona sin evidencia, y el sistema
-- solo puede PROPONER (probable); confirmar o negar lo decide Muse o el manager.
CREATE TABLE vinculos_identidad (
  identidad_a   INTEGER NOT NULL REFERENCES identidades(id),
  identidad_b   INTEGER NOT NULL REFERENCES identidades(id),
  estado        TEXT NOT NULL CHECK (estado IN ('probable','confirmado','no_confundir')),
  evidencia     TEXT NOT NULL CHECK (length(trim(evidencia)) > 0),
  decidido_por  TEXT NOT NULL CHECK (decidido_por IN ('manager','muse','sistema')),
  creado_en     INTEGER NOT NULL,
  PRIMARY KEY (identidad_a, identidad_b),
  CHECK (identidad_a < identidad_b),
  CONSTRAINT sistema_solo_propone_vinculos CHECK (decidido_por <> 'sistema' OR estado = 'probable')
) STRICT;

-- Toda interacción, venga del chat en vivo o de las redes (registrada por Muse).
-- La VISIBILIDAD la decide el esquema a partir del tipo, no quien escribe:
-- un DM o un whisper es privado aunque el cliente mande otra cosa.
CREATE TABLE interacciones (
  id                  INTEGER PRIMARY KEY,
  identidad_id        INTEGER NOT NULL REFERENCES identidades(id),
  red                 TEXT NOT NULL,
  mensaje_id          TEXT NOT NULL,
  tipo                TEXT NOT NULL CHECK (tipo IN ('chat','comentario','respuesta_hilo','post',
                                                    'dm','whisper','donacion','sub','bits',
                                                    'canje','reaccion')),
  visibilidad         TEXT GENERATED ALWAYS AS
                        (CASE WHEN tipo IN ('dm','whisper') THEN 'privada' ELSE 'publica' END) STORED,
  restringida         INTEGER NOT NULL DEFAULT 0 CHECK (restringida IN (0,1)),  -- 1 = nunca al aire
  texto               TEXT,
  url                 TEXT,
  hilo_ref            TEXT,
  sesion_id           INTEGER REFERENCES sesiones(id),   -- si ocurrió durante un stream
  estado_atencion     TEXT NOT NULL DEFAULT 'nuevo'
                        CHECK (estado_atencion IN ('nuevo','leido','atendido','respondido','ignorado')),
  atendida_por_tarea  INTEGER REFERENCES tareas(id),
  clasificacion       TEXT CHECK (clasificacion IN ('positivo','neutral','negativo','vulgar')),
  registrada_por      TEXT NOT NULL CHECK (registrada_por IN ('muse','ingesta','sistema','manager')),
  ocurrio_en          INTEGER NOT NULL,
  registrada_en       INTEGER NOT NULL,
  borrar_texto_en     INTEGER,           -- retención: un trabajo pone texto = NULL al vencer
  UNIQUE (red, mensaje_id),              -- idempotencia: el duplicado es un no-op (INSERT OR IGNORE)
  -- Un mensaje privado con texto debe traer fecha de borrado del texto.
  CONSTRAINT dm_requiere_retencion
    CHECK (visibilidad = 'publica' OR texto IS NULL OR borrar_texto_en IS NOT NULL)
) STRICT;
CREATE INDEX ix_interacciones_identidad ON interacciones (identidad_id, ocurrio_en);
CREATE INDEX ix_interacciones_sin_atender
  ON interacciones (sesion_id, ocurrio_en) WHERE estado_atencion = 'nuevo';

-- Temas y gustos que la persona declaró. Solo pueden salir de una
-- interacción pública y no restringida (lo garantiza el trigger).
CREATE TABLE temas_fan (
  id                     INTEGER PRIMARY KEY,
  persona_id             INTEGER NOT NULL REFERENCES personas(id),
  tema                   TEXT NOT NULL CHECK (length(trim(tema)) > 0),
  fuente_interaccion_id  INTEGER NOT NULL REFERENCES interacciones(id),
  creado_en              INTEGER NOT NULL,
  UNIQUE (persona_id, tema)
) STRICT;

CREATE TRIGGER tr_temas_fan_fuente_publica_ins
BEFORE INSERT ON temas_fan
WHEN NOT EXISTS (SELECT 1 FROM interacciones i
                 WHERE i.id = NEW.fuente_interaccion_id
                   AND i.visibilidad = 'publica' AND i.restringida = 0)
BEGIN
  SELECT RAISE(ABORT, 'privacidad: un tema de fan solo puede salir de una interaccion publica');
END;

CREATE TRIGGER tr_temas_fan_fuente_publica_upd
BEFORE UPDATE OF fuente_interaccion_id ON temas_fan
WHEN NOT EXISTS (SELECT 1 FROM interacciones i
                 WHERE i.id = NEW.fuente_interaccion_id
                   AND i.visibilidad = 'publica' AND i.restringida = 0)
BEGIN
  SELECT RAISE(ABORT, 'privacidad: un tema de fan solo puede salir de una interaccion publica');
END;

-- Cumpleaños: día y mes, SIN año (no se guarda ni se infiere la edad).
-- La primera fecha es definitiva: no se edita; solo se borra por olvido.
CREATE TABLE cumpleanos (
  persona_id             INTEGER PRIMARY KEY REFERENCES personas(id),
  dia                    INTEGER NOT NULL CHECK (dia BETWEEN 1 AND 31),
  mes                    INTEGER NOT NULL CHECK (mes BETWEEN 1 AND 12),
  fuente_interaccion_id  INTEGER REFERENCES interacciones(id),
  registrado_en          INTEGER NOT NULL,
  CHECK (NOT (mes = 2 AND dia > 29)),
  CHECK (NOT (mes IN (4,6,9,11) AND dia > 30))
) STRICT;

CREATE TRIGGER tr_cumpleanos_inmutable
BEFORE UPDATE ON cumpleanos
BEGIN
  SELECT RAISE(ABORT, 'el cumpleanos es inmutable: solo se borra por olvido');
END;

-- Reglas por fan, TIPADAS (no notas libres). El motor las aplica antes
-- del LLM. Los parámetros llevan la regla, nunca los detalles de un caso.
CREATE TABLE reglas_fan (
  id             INTEGER PRIMARY KEY,
  persona_id     INTEGER NOT NULL REFERENCES personas(id),
  tipo           TEXT NOT NULL CHECK (tipo IN (
                   'no_recordar',           -- no mencionar algo salvo que la persona lo traiga
                   'ignorar_tema',          -- ignorar en silencio un tipo de mensaje; queda 'ignorado'
                   'tono_serio_y_escalar',  -- tono serio, sin bromas; cada mensaje nuevo se escala
                   'permiso_contenido',     -- permiso de usar su material, con condiciones
                   'no_es_fan'              -- fuera del ranking y de respuestas de fan
                 )),
  parametros     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(parametros)),
  secreta        INTEGER NOT NULL DEFAULT 1 CHECK (secreta IN (0,1)),  -- 1 = jamás se menciona al aire
  vigente_desde  INTEGER NOT NULL,
  vigente_hasta  INTEGER,
  creada_por     TEXT NOT NULL CHECK (creada_por IN ('manager','muse')),
  creada_en      INTEGER NOT NULL,
  CHECK (vigente_hasta IS NULL OR vigente_hasta > vigente_desde)
) STRICT;
CREATE INDEX ix_reglas_persona ON reglas_fan (persona_id);

-- Lo que el stream le debe a una persona: reconocimientos para el
-- siguiente stream, premios, agradecimientos.
CREATE TABLE pendientes_fan (
  id                  INTEGER PRIMARY KEY,
  persona_id          INTEGER NOT NULL REFERENCES personas(id),
  tipo                TEXT NOT NULL CHECK (tipo IN ('reconocimiento_siguiente_stream',
                                                    'premio','agradecimiento')),
  descripcion         TEXT NOT NULL,
  recordar_al_aire    INTEGER NOT NULL DEFAULT 1 CHECK (recordar_al_aire IN (0,1)),
  estado              TEXT NOT NULL DEFAULT 'pendiente'
                        CHECK (estado IN ('pendiente','esperando_a_la_persona','cumplido','cancelado')),
  cumplido_en_sesion  INTEGER REFERENCES sesiones(id),
  creado_en           INTEGER NOT NULL,
  cumplido_en         INTEGER,
  CHECK (estado <> 'cumplido' OR cumplido_en IS NOT NULL)
) STRICT;

-- Resultado del ranking. La fórmula vive en personajes/<slug>/comunidad.yaml.
CREATE TABLE ranking (
  persona_id    INTEGER PRIMARY KEY REFERENCES personas(id),
  puntos        INTEGER NOT NULL,
  nivel         TEXT NOT NULL CHECK (nivel IN ('S','A','B','C','D')),
  calculado_en  INTEGER NOT NULL
) STRICT;


-- ────────────────────────────────────────────────────────────────────
-- COMANDOS (auditoría de todo lo que pide el manager vía Muse o el panel)
-- ────────────────────────────────────────────────────────────────────

CREATE TABLE comandos (
  id                  INTEGER PRIMARY KEY,
  clave_idempotencia  TEXT NOT NULL UNIQUE,      -- un reintento de Muse no duplica nada
  autor               TEXT NOT NULL CHECK (autor IN ('manager_via_muse','panel','sistema')),
  texto_original      TEXT,                      -- lo que dijo el manager, tal cual
  comando             TEXT NOT NULL,
  args                TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(args)),
  riesgo              TEXT NOT NULL CHECK (riesgo IN ('bajo','medio','alto')),
  estado              TEXT NOT NULL DEFAULT 'recibido'
                        CHECK (estado IN ('recibido','esperando_confirmacion','ejecutando',
                                          'hecho','rechazado','fallido')),
  resultado           TEXT CHECK (resultado IS NULL OR json_valid(resultado)),
  recibido_en         INTEGER NOT NULL,
  confirmado_en       INTEGER,
  terminado_en        INTEGER,
  -- Un comando de riesgo alto no corre sin confirmación explícita.
  CONSTRAINT comando_alto_requiere_confirmacion
    CHECK (riesgo <> 'alto' OR estado NOT IN ('ejecutando','hecho') OR confirmado_en IS NOT NULL)
) STRICT;


-- ────────────────────────────────────────────────────────────────────
-- CANCIONES Y PEDIDOS
-- ────────────────────────────────────────────────────────────────────

CREATE TABLE canciones (
  id                  INTEGER PRIMARY KEY,
  titulo              TEXT NOT NULL,
  artista             TEXT,
  fuente_url          TEXT,
  estado              TEXT NOT NULL DEFAULT 'pedida'
                        CHECK (estado IN ('pedida','espera_link','en_cocina','lista',
                                          'fallida','descartada')),
  archivo_ref         TEXT,
  sha256              TEXT,
  duracion_ms         INTEGER,
  bpm                 REAL CHECK (bpm IS NULL OR bpm BETWEEN 40 AND 250),
  desfase_ms          INTEGER,               -- primer tiempo fuerte, para el balanceo del avatar
  es_nueva            INTEGER NOT NULL DEFAULT 1 CHECK (es_nueva IN (0,1)),
  trabajo_cocina_ref  INTEGER,               -- id en anfitrion.db
  creada_en           INTEGER NOT NULL,
  lista_en            INTEGER,
  -- Una canción no puede decir 'lista' si no hay archivo verificado.
  CONSTRAINT cancion_lista_requiere_archivo
    CHECK (estado <> 'lista' OR (archivo_ref IS NOT NULL AND sha256 IS NOT NULL
                                 AND duracion_ms > 0 AND lista_en IS NOT NULL))
) STRICT;

CREATE TABLE pedidos_cancion (
  id               INTEGER PRIMARY KEY,
  persona_id       INTEGER REFERENCES personas(id),     -- NULL si lo pidió el manager
  origen           TEXT NOT NULL CHECK (origen IN ('chat','manager')),
  texto_original   TEXT NOT NULL,
  interaccion_id   INTEGER REFERENCES interacciones(id),
  comando_id       INTEGER REFERENCES comandos(id),
  cancion_id       INTEGER REFERENCES canciones(id),
  estado           TEXT NOT NULL DEFAULT 'recibido'
                     CHECK (estado IN ('recibido','espera_link','en_produccion','lista',
                                       'cantada','descartada')),
  cuando           TEXT NOT NULL DEFAULT 'entre_bloques'
                     CHECK (cuando IN ('ya','entre_bloques','al_cierre')),
  creado_en        INTEGER NOT NULL,
  actualizado_en   INTEGER NOT NULL,
  CONSTRAINT pedido_chat_requiere_persona CHECK (origen = 'manager' OR persona_id IS NOT NULL),
  CHECK (estado NOT IN ('en_produccion','lista','cantada') OR cancion_id IS NOT NULL)
) STRICT;

-- Invariante: cada persona espera a lo más un link a la vez.
CREATE UNIQUE INDEX uq_un_link_pendiente_por_persona
  ON pedidos_cancion (persona_id) WHERE estado = 'espera_link';


-- ────────────────────────────────────────────────────────────────────
-- LA FILA: tareas y pasos
-- ────────────────────────────────────────────────────────────────────

CREATE TABLE tareas (
  id                  INTEGER PRIMARY KEY,
  sesion_id           INTEGER NOT NULL REFERENCES sesiones(id),
  tipo                TEXT NOT NULL CHECK (tipo IN ('linea','saludo','cancion','alerta','seccion')),
  prioridad           INTEGER NOT NULL CHECK (prioridad BETWEEN 0 AND 5),
                      -- 0 subs · 1 saludos · 2 órdenes del manager y canciones · 3 alertas · 5 chat
  origen              TEXT NOT NULL CHECK (origen IN ('chat','cerebro','manager','sistema',
                                                      'alerta','receta')),
  estado              TEXT NOT NULL DEFAULT 'pendiente'
                        CHECK (estado IN ('pendiente','tomada','sonando','hecha','fallida',
                                          'caducada','cancelada','interrumpida')),
  clave_idempotencia  TEXT NOT NULL UNIQUE,
  texto               TEXT,              -- líneas y saludos llegan con TEXTO, nunca con una instrucción
  receta              TEXT,              -- receta de las tareas compuestas (canción, sección)
  cancion_id          INTEGER REFERENCES canciones(id),
  comando_id          INTEGER REFERENCES comandos(id),
  payload             TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
  caduca_en           INTEGER,           -- lo que se enfría se descarta, no se dice tarde
  lease_dueno         TEXT,
  lease_hasta         INTEGER,
  intentos            INTEGER NOT NULL DEFAULT 0,
  max_intentos        INTEGER NOT NULL DEFAULT 3 CHECK (max_intentos >= 1),
  error               TEXT,
  encolada_en         INTEGER NOT NULL,
  tomada_en           INTEGER,
  sonando_en          INTEGER,
  terminada_en        INTEGER,
  CONSTRAINT linea_requiere_texto CHECK (tipo NOT IN ('linea','saludo') OR texto IS NOT NULL),
  CONSTRAINT cancion_requiere_cancion CHECK (tipo <> 'cancion' OR cancion_id IS NOT NULL),
  CONSTRAINT compuesta_requiere_receta CHECK (tipo NOT IN ('cancion','seccion') OR receta IS NOT NULL),
  CONSTRAINT tarea_en_curso_requiere_lease
    CHECK (estado NOT IN ('tomada','sonando') OR (lease_dueno IS NOT NULL AND lease_hasta IS NOT NULL)),
  CONSTRAINT fallida_requiere_error CHECK (estado <> 'fallida' OR error IS NOT NULL),
  CHECK (caduca_en IS NULL OR caduca_en > encolada_en)
) STRICT;

-- Invariante: una sola tarea en curso por sesión (una voz).
CREATE UNIQUE INDEX uq_una_tarea_en_curso
  ON tareas (sesion_id) WHERE estado IN ('tomada','sonando');

-- La fila: siguiente = menor prioridad, luego la más antigua.
CREATE INDEX ix_fila_pendiente
  ON tareas (sesion_id, prioridad, encolada_en) WHERE estado = 'pendiente';

-- Pasos de una tarea compuesta, materializados desde la receta al encolar.
CREATE TABLE pasos (
  id            INTEGER PRIMARY KEY,
  tarea_id      INTEGER NOT NULL REFERENCES tareas(id),
  n             INTEGER NOT NULL CHECK (n >= 1),
  tipo          TEXT NOT NULL CHECK (tipo IN ('decir','esperar_fin_audio','escena',
                                              'reproducir_medio','expresion','celebracion',
                                              'saludar_llegados','pausa')),
  texto         TEXT,                    -- 'decir' trae el texto YA escrito, nunca una instrucción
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
  -- Un paso obligatorio no se salta («espera con timeout y sigue» deja de existir).
  CONSTRAINT paso_obligatorio_no_se_salta CHECK (estado <> 'saltado' OR obligatorio = 0),
  -- Un paso no queda 'hecho' sin evidencia contra el estado real.
  CONSTRAINT paso_hecho_requiere_evidencia
    CHECK (estado <> 'hecho' OR tipo = 'pausa' OR verificacion IS NOT NULL)
) STRICT;

-- Invariante: un solo paso en curso por tarea.
CREATE UNIQUE INDEX uq_un_paso_en_curso
  ON pasos (tarea_id) WHERE estado IN ('en_curso','verificando');

-- Invariante: los pasos se ejecutan en orden.
CREATE TRIGGER tr_pasos_en_orden
BEFORE UPDATE OF estado ON pasos
WHEN NEW.estado = 'en_curso' AND EXISTS (
  SELECT 1 FROM pasos p
  WHERE p.tarea_id = NEW.tarea_id AND p.n < NEW.n AND p.estado NOT IN ('hecho','saltado'))
BEGIN
  SELECT RAISE(ABORT, 'receta: los pasos se ejecutan en orden');
END;

-- Invariante: una tarea compuesta no se cierra con pasos sin terminar
-- (p. ej. la canción no termina sin el regreso verificado a EN VIVO).
CREATE TRIGGER tr_tarea_compuesta_completa
BEFORE UPDATE OF estado ON tareas
WHEN NEW.estado = 'hecha' AND EXISTS (
  SELECT 1 FROM pasos WHERE tarea_id = NEW.id AND estado NOT IN ('hecho','saltado'))
BEGIN
  SELECT RAISE(ABORT, 'receta: no se puede cerrar una tarea con pasos sin terminar');
END;


-- ────────────────────────────────────────────────────────────────────
-- LLEGADAS Y SALUDOS
-- ────────────────────────────────────────────────────────────────────

-- Una persona canónica se saluda una vez por sesión, aunque llegue por
-- Twitch y por YouTube. Reiniciar el sistema no repite ni pierde saludos.
CREATE TABLE llegadas (
  id               INTEGER PRIMARY KEY,
  sesion_id        INTEGER NOT NULL REFERENCES sesiones(id),
  persona_id       INTEGER NOT NULL REFERENCES personas(id),
  identidad_id     INTEGER NOT NULL REFERENCES identidades(id),
  llego_en         INTEGER NOT NULL,
  saludo_tarea_id  INTEGER REFERENCES tareas(id),
  saludada_en      INTEGER,
  UNIQUE (sesion_id, persona_id),
  CONSTRAINT saludada_requiere_tarea CHECK (saludada_en IS NULL OR saludo_tarea_id IS NOT NULL)
) STRICT;
CREATE INDEX ix_llegadas_sin_saludo
  ON llegadas (sesion_id, llego_en) WHERE saludada_en IS NULL;


-- ────────────────────────────────────────────────────────────────────
-- MEMORIA DEL SHOW
-- ────────────────────────────────────────────────────────────────────

-- Anti-repetición: se escribe en la MISMA transacción que cierra la tarea.
CREATE TABLE lineas_dichas (
  id         INTEGER PRIMARY KEY,
  sesion_id  INTEGER NOT NULL REFERENCES sesiones(id),
  tarea_id   INTEGER REFERENCES tareas(id),
  texto      TEXT NOT NULL,
  huella     TEXT NOT NULL,              -- hash del texto normalizado
  dicha_en   INTEGER NOT NULL
) STRICT;
CREATE INDEX ix_lineas_huella ON lineas_dichas (huella, dicha_en);

-- Temas en dos niveles. No existen temas inventados: uno de chat exige
-- su interacción de origen (pública); uno de manager lo pone el manager.
CREATE TABLE temas (
  id                     INTEGER PRIMARY KEY,
  sesion_id              INTEGER REFERENCES sesiones(id),  -- NULL = para la siguiente sesión
  nivel                  TEXT NOT NULL CHECK (nivel IN ('manager','chat')),
  tema                   TEXT NOT NULL CHECK (length(trim(tema)) > 0),
  fuente_interaccion_id  INTEGER REFERENCES interacciones(id),
  puesto_por             TEXT NOT NULL CHECK (puesto_por IN ('manager','sistema')),
  activo_desde           INTEGER NOT NULL,
  activo_hasta           INTEGER,
  CONSTRAINT tema_chat_requiere_fuente CHECK (nivel <> 'chat' OR fuente_interaccion_id IS NOT NULL),
  CONSTRAINT tema_manager_lo_pone_el_manager CHECK (nivel <> 'manager' OR puesto_por = 'manager')
) STRICT;

CREATE TRIGGER tr_temas_chat_fuente_publica
BEFORE INSERT ON temas
WHEN NEW.nivel = 'chat' AND NOT EXISTS (
  SELECT 1 FROM interacciones i
  WHERE i.id = NEW.fuente_interaccion_id AND i.visibilidad = 'publica' AND i.restringida = 0)
BEGIN
  SELECT RAISE(ABORT, 'privacidad: un tema de chat solo puede salir de una interaccion publica');
END;

-- Lo que no se debe decir: frases a evitar, temas vetados y afirmaciones
-- falsas («ya acabaron las pruebas»). Lo aplica el filtro de salida.
-- Los términos protegidos (nombres reales, internos) NO van aquí: viven en
-- el archivo de secretos del personaje y solo los lee el filtro.
CREATE TABLE restricciones_salida (
  id             INTEGER PRIMARY KEY,
  tipo           TEXT NOT NULL CHECK (tipo IN ('frase','tema','afirmacion')),
  valor          TEXT NOT NULL CHECK (length(trim(valor)) > 0),
  patron         TEXT,                   -- expresión para el filtro de salida
  motivo         TEXT,
  creada_por     TEXT NOT NULL CHECK (creada_por IN ('manager','sistema')),
  vigente_desde  INTEGER NOT NULL,
  vigente_hasta  INTEGER,
  CHECK (vigente_hasta IS NULL OR vigente_hasta > vigente_desde)
) STRICT;

-- Encargos para la despedida de una sesión («al despedirte felicita a…»).
CREATE TABLE pendientes_cierre (
  id          INTEGER PRIMARY KEY,
  sesion_id   INTEGER NOT NULL REFERENCES sesiones(id),
  tipo        TEXT NOT NULL CHECK (tipo IN ('felicitar','agradecer','anunciar','decir')),
  texto       TEXT NOT NULL CHECK (length(trim(texto)) > 0),
  comando_id  INTEGER REFERENCES comandos(id),
  estado      TEXT NOT NULL DEFAULT 'pendiente'
                CHECK (estado IN ('pendiente','incluido','dicho','no_dicho')),
  creado_en   INTEGER NOT NULL
) STRICT;

-- Resumen post-stream: materia prima de la apertura siguiente.
CREATE TABLE resumenes_sesion (
  sesion_id    INTEGER PRIMARY KEY REFERENCES sesiones(id),
  contenido    TEXT NOT NULL CHECK (json_valid(contenido)),
               -- {gusto, quejas, pedidos, canciones_no_cantadas:[{id, motivo}], ...}
  generado_en  INTEGER NOT NULL
) STRICT;


-- ────────────────────────────────────────────────────────────────────
-- CONTROL Y SALUD
-- ────────────────────────────────────────────────────────────────────

-- Frenos con autor, motivo y caducidad obligatoria (máx. 24 h).
-- Reemplazan a stop.txt y PARADA_MANUAL.txt: no existen frenos eternos.
CREATE TABLE interruptores (
  id            INTEGER PRIMARY KEY,
  nombre        TEXT NOT NULL CHECK (nombre IN ('silencio','pausa_cerebro','pausa_fila','solo_ordenes')),
  autor         TEXT NOT NULL,
  motivo        TEXT NOT NULL CHECK (length(trim(motivo)) > 0),
  desde         INTEGER NOT NULL,
  caduca_en     INTEGER NOT NULL,
  revocado_en   INTEGER,
  revocado_por  TEXT,
  CONSTRAINT interruptor_requiere_caducidad CHECK (caduca_en > desde),
  CONSTRAINT interruptor_max_24h CHECK (caduca_en - desde <= 86400000),
  CHECK (revocado_en IS NULL OR revocado_por IS NOT NULL)
) STRICT;

-- Latido por ACTIVIDAD: la última vez que cada componente terminó trabajo real.
CREATE TABLE latidos (
  componente         TEXT PRIMARY KEY,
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


-- ────────────────────────────────────────────────────────────────────
-- VISTAS (lo único que puede leer el Cerebro sale de aquí)
-- ────────────────────────────────────────────────────────────────────

CREATE VIEW v_interacciones_publicas AS
SELECT i.id, i.identidad_id, idn.persona_id, i.red, i.tipo, i.texto, i.url,
       i.sesion_id, i.ocurrio_en
FROM interacciones i
JOIN identidades idn ON idn.id = i.identidad_id
WHERE i.visibilidad = 'publica' AND i.restringida = 0;

-- Tarjeta pública por fan: nombre público, nivel, temas públicos y las
-- dos interacciones públicas más recientes. Nunca contiene texto de DMs.
-- (Las reglas secretas, como 'no_recordar', las aplica el motor al armar
-- el contexto; no viajan en la tarjeta.)
CREATE VIEW v_tarjeta_publica AS
SELECT p.id AS persona_id,
       p.nombre_publico,
       r.nivel,
       p.desde,
       (SELECT group_concat(t.tema, ' · ') FROM temas_fan t WHERE t.persona_id = p.id) AS temas,
       (SELECT json_group_array(json_object('red', x.red, 'texto', x.texto, 'cuando', x.ocurrio_en))
          FROM (SELECT vi.red, vi.texto, vi.ocurrio_en
                FROM v_interacciones_publicas vi
                WHERE vi.persona_id = p.id AND vi.texto IS NOT NULL
                ORDER BY vi.ocurrio_en DESC LIMIT 2) x) AS recientes
FROM personas p
LEFT JOIN ranking r ON r.persona_id = p.id
WHERE p.fusionada_en IS NULL AND p.rol = 'fan';

INSERT INTO meta (clave, valor) VALUES ('schema_version', '2.0.0');
