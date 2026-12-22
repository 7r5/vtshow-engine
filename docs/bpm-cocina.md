# El BPM de la cocina: ¿sale al doble? (datos del issue #56)

Recolección de datos, sin tocar código. Objetivo: saber si el BPM que reporta
la cocina — el que mueve el balanceo del avatar — yerra siempre ×2, a veces,
o según el género, antes de escribir cualquier corrección (la corrección es
el #57).

## Cómo se midió

- **BPM reportado:** el que la cocina guardó al entregar. Son dos fuentes
  distintas, y conviene no mezclarlas: 36 canciones entregadas con BPM en la
  base de entregas del sistema anterior, y aparte la prueba de la cocina
  actual con «Amor eterno» (reportó 172).
- **BPM de referencia:** valores publicados del tema original (bases públicas
  de tempo y partituras), que el criterio del issue acepta como «valor
  conocido». La mezcla cocinada conserva el tempo del original, así que la
  comparación es válida. Sin audio y sin letras.
- **El detector:** esta descripción viene del código de la cocina externa
  (`cocina_completa.py`), que no vive en este repo, así que aquí no se puede
  comprobar. Según ese código, la cocina clásica mide con
  `librosa.beat.beat_track` sobre la mezcla completa (mono, 22050 Hz) y
  normaliza el resultado a la banda 60–180 dividiendo o multiplicando por 2.
  Esa normalización recorta extremos, pero no puede resolver la octava: si
  el estimador crudo cae en 344, entrega 172 aunque el pulso real sea 86; si
  cae en 63, lo deja en 63 aunque el real sea 127. En este repo lo único que
  hay del BPM es la banda que acepta la base, `BPM_MIN/BPM_MAX = 40, 250`
  (`vtshow/cocina/adaptador.py`), que no es la banda 60–180 del detector. Y
  no consta en este repo que el sistema anterior (las 36 entregas) y la
  cocina actual («Amor eterno») usen exactamente el mismo detector con la
  misma configuración: la comparación se lee con esa cautela.

## La tabla (8 canciones)

| Canción | Artista | BPM reportado | BPM publicado | Cociente | Lectura |
|---|---|---:|---:|---:|---|
| Amor eterno | Rocío Dúrcal | 172 | 88 (la misma pista de álbum, 6:49); otras bases dan 172–178 | ×1.95 si el bueno es 88 | Octava dudosa: las fuentes se parten ×2; lo decide el oído del manager (su sospecha: ~86) |
| Waka Waka (Esto es África) | Shakira | 63 | 127 | ×0.50 | **Error ×½ confirmado**: reportó la mitad |
| Corazón partío | Alejandro Sanz | 76 | 80 en la partitura (2/2, blanca = 80); bases de streaming: 160–162 | ×0.95 o ×0.48 | Octava dudosa: depende de si el pulso se cuenta a blancas o a negras; lo decide el oído |
| Eres mía | Romeo Santos | 123 | 123 | ×1.00 | Correcto, exacto |
| Never Gonna Give You Up | Rick Astley | 112 | 113 | ×0.99 | Correcto |
| Numb | Linkin Park | 108 | 110 | ×0.98 | Correcto |
| Rosa pastel | Belanova | 123 | 128 | ×0.96 | Casi: −4 %, sin error de octava |
| Tu falta de querer | Mon Laferte | 86 | 86–87 (es 3/4; algunas bases cuentan 130) | ×0.99 | Correcto |

## El patrón en las 36 entregas

Los 36 BPM guardados usan solo 17 valores distintos, y 11 valores se repiten
concentrando 30 de las 36 canciones: 123 ×4, 89 ×4, 172 ×3, 136 ×3, 112 ×3,
129 ×3, 161 ×2, 117 ×2, 108 ×2, 96 ×2, 86 ×2. El estimador «cae» en
candidatos preferidos. El 172, en particular, aparece en tres canciones muy
distintas entre sí (un corrido, una balada setentera y una canción de broma),
lo que lo hace sospechoso como valor imán, aunque sin referencia publicada
de esas tres no se puede afirmar el error caso por caso.

## Conclusión

**No es siempre ×2.** De las 8 verificables:

- 4 correctos (cociente 0.98–1.00) y 1 cercano sin error de octava (0.96).
- 1 error ×½ confirmado (Waka Waka: reportó la mitad del real).
- 2 con la octava genuinamente dudosa, donde hasta las fuentes publicadas
  se parten ×2: «Amor eterno» (si el bueno es el 88 publicado de la misma
  pista, la cocina cayó en la octava alta con su 172; si el bueno es 172,
  acertó) y «Corazón partío» (cayó en la baja si el pulso se cuenta a
  negras: 76 contra 160).

El único error confirmado va en un solo sentido: **×½** (Waka Waka). El
**×2 es una sospecha sin confirmar**: su único candidato es «Amor eterno»,
que sigue marcado como octava dudosa a la espera del oído del manager. Con
estos datos no se puede afirmar que el error vaya en ambos sentidos.

**Hipótesis, no conclusión (muy pocos casos):** los errores o las dudas de
octava parecen juntarse en canciones de pulso ambiguo — balada con
acompañamiento ternario, tiempo cortado, dance con el acento corrido — y
con pulso claro de 4/4 (pop, rock, bachata) el detector acertó dentro de
±4 % en esta muestra. Pero son solo 8 canciones, hay un solo error
confirmado, y la propia tabla trae un contraejemplo: «Tu falta de querer»,
una balada en 3/4, salió bien (86 contra 86–87).

Para el #57 esto descarta la corrección ciega («si pasa de X, divide entre
2»): rompería los casos correctos, que son la mayoría. La corrección
necesita decidir la octava con más señal que el tempo crudo, o pedir
confirmación en los casos dudosos.

## Lo que falta (oído del manager)

- ~~Tapear el pulso de «Amor eterno»: ¿86–88 o 172?~~ **Decidido (2026-12-21): el lento, ~87–88.** El 172 queda descartado.
- ~~Tapear el pulso de «Corazón partío»: ¿76–80 o 152–160?~~ **Decidido (2026-12-21): el lento, ~76–80.** El doble queda descartado.
- De propina, confirmar «Waka Waka» a oído: lo publicado dice 127 y la
  cocina dijo 63. *(Sin veredicto registrado.)*

Además, con los clips de comparación el manager decidió que el balanceo va
dividido entre 2 (un vaivén completo cada dos golpes, `golpes_por_tiempo`
0.5 de referencia): aplicado en `canto.yaml` (ver el pendiente 8 de
`docs/decisiones.md`).

Con esos dos veredictos, la tabla queda cerrada; recién entonces se cierra
el #56 (por eso este PR va con «Refs #56» y no «Closes #56») y el #57 puede
diseñarse.
