-- vtshow · personaje · 0003
-- Emotes y stickers no son texto (regla de la Biblia, 2026-12-08): la ingesta
-- los marca y el Cerebro los recibe como reacción, nunca como mensaje a leer.
-- La emoción, el filtro de voz y la tarjeta de cada línea viajan en tareas.payload.

ALTER TABLE interacciones ADD COLUMN es_emote INTEGER NOT NULL DEFAULT 0 CHECK (es_emote IN (0,1));

UPDATE meta SET valor = '2.0.2' WHERE clave = 'schema_version';
