# Canción

La canción ocupa un solo lugar en la fila y retiene la voz hasta cerrar.
Cada paso se verifica contra el estado real antes de pasar al siguiente;
si el regreso a EN VIVO no se logra, la tarea falla con alarma.

Nada corta el canto. Al terminar de cantar, lo primero que dice es lo urgente
que llegó mientras cantaba (una sub, bits, una donación); por eso la receta
cede la voz antes del comentario (regla del manager, 2026-12-16).

1. decir: @presentacion_cancion
2. escena: CANTO
3. reproducir_medio: {archivo}
4. expresion: feliz
5. celebracion (opcional)
6. escena: EN_VIVO
7. ceder
8. decir: @comentario_cancion (opcional)
