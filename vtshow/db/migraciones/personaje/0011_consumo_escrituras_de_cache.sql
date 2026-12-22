-- vtshow · personaje · 0011
-- El libro del gasto anota también cuántos tokens de entrada se ESCRIBIERON en la caché del prompt (#36).
-- OpenAI (gpt-6-luna) cobra esas escrituras a 1.25× la entrada normal con la vida de 30 min por defecto, y la API real
-- las trae aparte en `usage.input_tokens_details.cache_write_tokens`: sin esta columna no se vería por qué una llamada
-- cuesta más que «entrada × precio». Las filas anteriores no las anotaron: valen 0 (se contaron como entrada normal).
-- Los cacheados y los escritos son partes distintas de la entrada: juntos no pasan de ella.

ALTER TABLE consumo_llm ADD COLUMN escritos_tokens INTEGER NOT NULL DEFAULT 0
  CONSTRAINT consumo_escritos_no_negativos CHECK (escritos_tokens >= 0);
