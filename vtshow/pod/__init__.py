"""El pod de stream: lo que necesita pantalla y CPU, en un contenedor en la PC.

Hito 2 («hola mundo»): decide si el video puede vivir en Docker. Xvfb + PulseAudio + Chromium en modo
kiosco + FFmpeg, transmitiendo a un servidor RTMP local (nunca a Twitch), y un medidor que dice si pasa.

    config      lo que se puede ajustar (VTSHOW_POD_*) y la regla de que el destino sea local
    comandos    la línea exacta de cada programa (Xvfb, PulseAudio, Chromium, FFmpeg)
    arranque    el supervisor: arranca en orden, comprueba cada pieza y, si una cae, cae todo
    twitch      la salida a Twitch (hito 7): clave desde los secretos, autorización del manager y el relevo local
    medir       el medidor de las 2 h: CPU, memoria, fotogramas, sondas, capturas, desfase
    desfase     cuánto se adelanta o atrasa el audio respecto al video, medido en el stream
    criterio    los umbrales y el veredicto (aprobado / no aprobado / no concluyente)
    informe     junta lo medido, lo evalúa y escribe el informe
    anfitrion   registro de la PC (Windows) para probar que la cocina corría durante la medición

Nada de esto menciona a ningún personaje. La página de escena (`escena/`) es la mínima de la prueba; el
avatar web la reemplaza sin cambiar el pod (ver docs/pod-pc.md, «Contrato con la página de escena»).
"""
