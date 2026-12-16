-- vtshow · personaje · 0009
-- 1. La boca ya no sigue una segunda reproducción de la voz guía (dos relojes → un desfase que se arreglaba
--    con un número fijo): la cocina entrega la ENVOLVENTE de la voz, medida una vez, sobre el reloj de la
--    mezcla (vtshow/nucleo/boca.py). La voz guía se queda como respaldo de las canciones que no la traen.
-- 2. De dónde salió el género: el que pone el manager (`genero_cancion`) siempre gana al que se averigua
--    por internet; una entrega de la cocina nunca lo pisa.

ALTER TABLE canciones ADD COLUMN boca TEXT
  CONSTRAINT cancion_boca_json CHECK (boca IS NULL OR (json_valid(boca) AND json_type(boca) = 'object'));
ALTER TABLE canciones ADD COLUMN genero_fuente TEXT
  CONSTRAINT cancion_genero_fuente CHECK (genero_fuente IS NULL OR genero_fuente IN ('manager', 'internet', 'cocina'));

-- Lo que ya tiene género lo puso el manager (era la única forma hasta hoy).
UPDATE canciones SET genero_fuente = 'manager' WHERE genero IS NOT NULL;

UPDATE meta SET valor = '2.0.7' WHERE clave = 'schema_version';
