# Canción

La canción ocupa un solo lugar en la fila y retiene la voz hasta cerrar.
Cada paso se verifica contra el estado real antes de pasar al siguiente;
si el regreso a EN VIVO no se logra, la tarea falla con alarma.

1. decir: @presentacion_cancion
2. escena: CANTO
3. reproducir_medio: {archivo}
4. expresion: feliz
5. celebracion (opcional)
6. escena: EN_VIVO
7. decir: @comentario_cancion (opcional)
