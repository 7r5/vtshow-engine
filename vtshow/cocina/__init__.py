"""Adaptador de la cocina de canciones: el lado de la PC.

La cocina (descarga, separación, conversión de voz y mezcla) corre en la PC y
sigue siendo un programa aparte: este paquete la envuelve, no la importa. Toma
trabajos de la API, la corre una a la vez, la vigila, verifica lo que entrega
(dos copias con el mismo SHA-256) y reporta mezcla, voz guía, BPM, género y letra.

    cliente.py     cómo habla con la API (HTTP; en proceso para las pruebas)
    fuente.py      de dónde se baja: un link verificado, nunca «uno cualquiera»
    letra.py       la letra de la cocina (segundos) como la pide el Núcleo (milisegundos)
    entrega.py     copias con nombre, SHA-256 y verificación
    pc.py          la configuración de la PC, el proceso de la cocina y su candado
    adaptador.py   el ciclo: tomar → latir → cocinar → verificar → reportar
"""
