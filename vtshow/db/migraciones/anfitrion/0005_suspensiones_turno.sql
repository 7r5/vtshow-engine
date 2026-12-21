-- vtshow · anfitrión · 0005 (era la 0004 de la rama del PR #112: al mezclar con main
-- el número ya lo ocupaba `0004_reprogramar_modo` de #27, así que se renumeró).
-- Suspensiones de turno: el registro explícito de que UN turno se cortó (issue #47,
-- re-review del PR #112). Suspender un turno NO revoca la autorización de la semana:
-- las autorizaciones se parten alrededor del turno y el resto sigue vigente. Esta
-- tabla es la señal que distingue «este turno se cortó a propósito» de «no hay
-- autorización» o de un fallo de red: quien vigile la autorización (el relé de
-- Twitch del PR #103) puede cortarla de inmediato ante una suspensión vigente
-- en vez de contar negativas como si fueran tropiezos.
CREATE TABLE suspensiones_turno (
  id              INTEGER PRIMARY KEY,
  personaje_slug  TEXT NOT NULL REFERENCES personajes(slug),
  desde           INTEGER NOT NULL,        -- inicio del turno cortado
  hasta           INTEGER NOT NULL,        -- hasta cuándo dura la suspensión: el fin del turno o el tope del cierre tras el corte, lo que sea mayor
  creada_en       INTEGER NOT NULL,        -- cuándo se pidió el corte
  motivo          TEXT,
  CHECK (hasta > desde)
) STRICT;

UPDATE meta SET valor = '2.0.4' WHERE clave = 'schema_version';
