# Saludo sonidero

Mezcla en vivo. Pixela avisa con su voz normal para quién es el saludo, cambia a
la escena SONIDERA y entra la pista de siempre: sube a todo volumen en 3 s y
suena sola unos 20 s (regla de 7r5, 2026-12-16). En cada tramo del saludo la
música baja al 70 %, Pixela habla con su voz de sonidera (la grave con eco, nunca
degradada) y, en cuanto termina, la música vuelve a subir y se queda 3 s. Al
final la música se apaga y se regresa a EN VIVO.

Cada cambio de volumen se verifica leyendo el volumen real; si no se logra, la
música se apaga, se regresa a EN VIVO y queda una alarma.

1. decir: @anuncio_sonidero
2. escena: SONIDERA
3. musica: sonidero-fondo.mp3
4. volumen: 100% en 3s
5. pausa: 20s
6. repetir: tramo en tramos
    - volumen: 70% en 1s
    - decir: {tramo} [voz: sonidera]
    - volumen: 100% en 1s
    - pausa: 3s
7. volumen: 0% en 3s
8. detener_musica
9. escena: EN_VIVO
