"""Escenas web: lo que antes eran las escenas de OBS, como páginas que el pod captura.

    config.py     escenario.yaml y manifiesto.yaml del personaje, y su arte en datos/
    medidas.py    ancho y alto de imágenes y videos
    servidor.py   sirve la página del show, las páginas del personaje, el arte y el canal de órdenes y estado
    cliente.py    el adaptador real del puerto `Escena` sobre ese servidor
    web/          la página (motor.js puro y escenario.js con el navegador)

Genérico, como todo el motor: no conoce a ningún personaje. Qué escenas hay, dónde va cada cosa y qué
suena sale de `personajes/<slug>/escenas/`.
"""
