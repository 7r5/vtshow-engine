-- vtshow · personaje · 0010
-- La sesión hereda el modo de `reprogramar_inicio` de su turno (#27):
--   modo_inicio / aire_desde: la copia del turno al abrir la sesión (o lo que
--                             `reprogramar` actualice si la sesión ya estaba abierta)
--   espera_al_aire_en:        cuándo salió al aire en la escena de espera;
--                             NULL mientras la sesión no esté en esa fase.
--   abierta_en:               cuándo abrió de verdad (receta de apertura y
--                             canciones listas). Es el dato explícito de «ya
--                             se abrió»: detectarlo por la tarea
--                             `apertura-{id}` fallaba con un paquete sin
--                             receta de apertura, válido en main. Una sesión
--                             «en_vivo» con espera y sin `abierta_en` se
--                             puede volver a reprogramar; una abierta, no.

ALTER TABLE sesiones ADD COLUMN modo_inicio TEXT
  CONSTRAINT sesion_modo_inicio_valido CHECK (modo_inicio IS NULL OR modo_inicio IN ('al_aire_en_espera', 'abrir_tarde'));
ALTER TABLE sesiones ADD COLUMN aire_desde INTEGER;
ALTER TABLE sesiones ADD COLUMN espera_al_aire_en INTEGER;
ALTER TABLE sesiones ADD COLUMN abierta_en INTEGER;

UPDATE meta SET valor = '2.0.8' WHERE clave = 'schema_version';
