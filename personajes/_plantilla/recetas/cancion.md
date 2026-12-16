# Canción

La canción ocupa un solo lugar en la fila y retiene la voz hasta cerrar.
Cada paso se verifica contra el estado real antes de pasar al siguiente;
si el regreso a EN VIVO no se logra, la tarea falla con alarma.

Nada corta el canto (regla del manager, 2026-12-16). Al terminar hace un
comentario corto sobre la canción y en seguida dice lo urgente que llegó
mientras cantaba («¡Gracias por la sub, Pedrito!»): una sub tiene la
prioridad más alta y es lo siguiente que toma la voz.

Nada de frases fijas: cada «improvisar» describe qué decir y el Cerebro lo
escribe en el momento con la personalidad de la Biblia (lo escribe mientras
ella canta). La frase de respaldo solo suena si el Cerebro no llegó a tiempo.

Mientras suena, el chat dice qué canción es y cómo pedir una (paso `chat`;
la voz no espera a que salga).

1. improvisar: presenta la canción «{titulo}» de {artista}, dedicada a {nombre}, con emoción y en una o dos frases [incluir: {nombre}] [respaldo: @presentacion_cancion]
2. chat: @chat_cancion
3. escena: CANTO
4. reproducir_medio: {archivo}
5. expresion: feliz
6. celebracion (opcional)
7. escena: EN_VIVO
8. improvisar: haz un comentario corto sobre la canción «{titulo}» que acabas de cantar, como te salga del corazón [largo: 90] [respaldo: @comentario_cancion] (opcional)
