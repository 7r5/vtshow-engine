"""Avatar web: la página que dibuja al personaje, toca la canción y muestra la letra.

    web/            la página (HTML, motor.js puro y avatar.js con el navegador)
    config.py       lo que la página necesita saber y la revisión de que el arte esté completo
    servidor.py     sirve la página, el arte, el audio y el canal de órdenes y estado
    cliente.py      el adaptador real del puerto Avatar (y del canto de la Escena) sobre ese servidor

Genérico, como todo el motor: no conoce a ningún personaje. Lo que dibuja sale del
`avatar_capas.json` que extrae `vtshow arte extraer` y del `avatar.yaml` del personaje.
"""
