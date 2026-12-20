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
  hasta           INTEGER NOT NULL,        -- fin del turno cortado
  creada_en       INTEGER NOT NULL,        -- cuándo se pidió el corte
  motivo          TEXT,
  CHECK (hasta > desde)
) STRICT;
