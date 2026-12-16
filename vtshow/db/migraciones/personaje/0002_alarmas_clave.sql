-- vtshow · personaje · 0002
-- Alarmas con clave de deduplicación: una misma falla abierta no se repite
-- cada vez que el Programador revisa. Al resolverse, la clave se libera.

ALTER TABLE alarmas ADD COLUMN clave TEXT;
ALTER TABLE alarmas ADD COLUMN resuelta_en INTEGER;
CREATE UNIQUE INDEX uq_alarmas_clave ON alarmas (clave) WHERE clave IS NOT NULL;

UPDATE meta SET valor = '2.0.1' WHERE clave = 'schema_version';
