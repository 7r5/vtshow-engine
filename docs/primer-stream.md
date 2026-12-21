# El primer stream: checklist

La lista que se sigue en orden el día del primer stream real (#52). Es corta a propósito: cada punto se comprueba con el comando o la herramienta exacta que se cita, y ninguno se da por bueno «de memoria». El sistema actual no se modificó y sigue funcionando: es el camino de vuelta si algo sale mal.

## Antes de abrir (preflight)

- [ ] Pod sano y página viva: el reporte del pod dice página viva con `edad_ms` < 3000, escena inicial del personaje y audio del stream sobre el silencio (≤ −60 dB cuenta como silencio). Es el preflight de #28, resumido en [decisiones](decisiones.md).
- [ ] MediaMTX y FFmpeg listos en el pod; sin procesos de medición ni de pruebas corriendo.
- [ ] Fila en cero y verificada: herramienta `ver_fila` — la sesión abre sin heredar pedidos de otra sesión.
- [ ] Sin alarmas abiertas: herramienta `ver_alarmas`. Cualquier alarma crítica abierta detiene la apertura hasta resolverla.
- [ ] Gasto bajo control: herramienta `ver_gasto_llm` — saldo y consumo del Cerebro dentro del tope vigente antes de abrir.
- [ ] Modo stream aplicado en la PC y ruteo de audio comprobado (la salida del show por su canal definido).

## La autorización

- [ ] La autonomía se autoriza con la herramienta `autorizar_autonomia` por el plazo **más corto posible**: el comando acepta `dias` (por defecto 7, máximo 30) o una hora exacta en `hasta`; para el primer stream se usa `hasta` al cierre previsto de la sesión, no días de más.
- [ ] La autorización es de riesgo alto a propósito: la da el manager, en el momento, no queda pre-aprobada de días anteriores.
- [ ] Queda anotado el `autorizacion_id` que devuelve el comando.

## Quién mira qué

- **El manager:** está presente todo el stream (es corto), oye la salida y es el único que autoriza, corta o decide seguir ante una alarma.
- **Muse:** vigila `ver_alarmas`, `ver_gasto_llm` y `ver_fila`, y avisa en voz alta cualquier criterio de aborto en cuanto aparece. No corrige nada a mano en vivo: si algo falla, se corta y se reporta.

## Criterios de aborto (cualquiera basta)

- Alarma crítica abierta en `ver_alarmas`.
- El pod deja de reportar página viva (`edad_ms` ≥ 3000 de forma sostenida) o FFmpeg/MediaMTX caen.
- Fotogramas perdidos o CPU fuera de lo medido en el ensayo general (#50): la salida se degrada de forma visible u audible.
- El gasto del Cerebro (`ver_gasto_llm`) alcanza el tope vigente.
- Cualquier línea que suene que no debió sonar (JSON inválido, tema inventado, nombre real del manager al aire).

## Cómo se corta y se vuelve

1. Despedida corta en voz, antes del corte — la despedida va primero, el corte después.
2. Herramienta `cortar_stream` (riesgo alto): detiene la salida. Se verifica que la salida quedó detenida, no solo que el comando respondió.
3. La autorización se revoca con `revocar_autonomia` si aún quedaba vigencia.
4. El sistema actual sigue intacto y es donde se opera mientras tanto: no hay que «restaurar» nada, porque el primer stream no lo modificó.
5. Al cierre: resumen del stream (qué gustó, qué se quejó el chat, qué se pidió y qué no se cantó y por qué) y línea en la bitácora con cualquier fallo, para corregirlo en el sistema y no a mano en el siguiente stream.
