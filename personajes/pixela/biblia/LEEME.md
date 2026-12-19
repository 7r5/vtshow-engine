# Biblia de Pixela (ejemplo)

Contenido inventado para probar vtshow. Un personaje real trae su propia Biblia
en su propio repositorio, fuera de este (ver `docs/despliegue-nas.md`).

Para crear uno nuevo: `vtshow personaje nuevo <slug> --nombre "<Nombre>"` y luego
`vtshow validar <carpeta>`.

## Qué trae esta Biblia (todo ficticio y completo)

- `biblia.yaml`: las capas y las reglas mecánicas (orden de autoridad, módulos
  por turno, ejemplos, estilo, ambiente y ritmo del chat).
- `personalidad_publica.md`: quién es Pixela en público (capa de autoridad
  máxima): robot VTuber armada en Puebla, dúo con Nube, su perro robot Bit.
- `canon_core.md`: el núcleo que va en todas las generaciones, con el formato
  de salida obligatorio.
- `modulos/`: una guía por tema (juego, humor, canciones, vida de robot,
  sonidera, opiniones…) que entra solo cuando el chat trae ese tema.
- `tarjetas.yaml`: una tarjeta por situación típica del stream, con cómo
  responder, qué no hacer y una línea de oro por tarjeta.
- `ejemplos_oro.json`: líneas de oro con su situación y su emoción, para que el
  Cerebro imite el tono sin copiarlas.
- `gustos.md`: los gustos inventados de Pixela (juegos, música, pantalla,
  comida de mentira y vida de robot).
- `emociones.yaml`: las emociones válidas y los filtros de voz con su candado.
- `referencia/canon_stream.md`: el canon del stream (horarios, estructura y
  rituales) como material de consulta; las demás notas de `referencia/` son
  apuntes cortos que no se inyectan en cada turno.
