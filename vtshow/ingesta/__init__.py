"""Ingesta: los adaptadores que conectan las redes (Twitch, YouTube) con el Núcleo.

Cada adaptador es un cliente más de la API (cliente «ingesta», alcances
`eventos` y `chat`): no abre la base, no decide nada. Lee lo que pasa en la
red y lo manda a `POST /eventos`; toma los mensajes que el personaje quiere
escribir con `POST /chat/tomar` (long-poll), los publica y avisa `enviado`
o `fallido`. El Núcleo valida, deduplica por (`red`, `mensaje_id`) y decide
qué se contesta.
"""
