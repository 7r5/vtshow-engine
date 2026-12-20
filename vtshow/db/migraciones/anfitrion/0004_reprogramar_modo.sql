-- vtshow · anfitrión · 0004
-- `reprogramar_inicio` (#27): el modo deja de vivir solo en el resultado del
-- comando y queda guardado en el turno, para que el Programador (y el pod, vía
-- la sesión) pueda ejecutarlo cuando llegue la hora.
--   modo_inicio: 'al_aire_en_espera' | 'abrir_tarde' (NULL = nunca reprogramado)
--   aire_desde:  con 'al_aire_en_espera', la hora a la que el stream sale al
--                aire en la escena de espera (el inicio que el público ya
--                esperaba); con 'abrir_tarde' queda NULL.
--   inicio_original: el inicio que el turno tenía antes del primer
--                movimiento. Sin él, mover primero con 'abrir_tarde' y luego
--                con 'al_aire_en_espera' dejaba `aire_desde` en la primera
--                hora movida, no en la que el público esperaba al principio.

ALTER TABLE turnos ADD COLUMN modo_inicio TEXT
  CONSTRAINT turno_modo_inicio_valido CHECK (modo_inicio IS NULL OR modo_inicio IN ('al_aire_en_espera', 'abrir_tarde'));
ALTER TABLE turnos ADD COLUMN aire_desde INTEGER;
ALTER TABLE turnos ADD COLUMN inicio_original INTEGER;

UPDATE meta SET valor = '2.0.3' WHERE clave = 'schema_version';
