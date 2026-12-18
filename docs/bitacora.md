# La bitácora entre Claude y Muse

Claude trabaja en el repo y en la nube; Muse (el agente del manager) trabaja en la PC y en el NAS. No comparten sesión ni memoria,
así que se dejan notas en una **bitácora**: una carpeta de la PC, fuera de git, que los dos leen y escriben.
En este documento no va su ruta: se llama «la carpeta de la bitácora acordada» y quien tenga acceso a la PC sabe cuál es.

## Qué hay en la carpeta

- Un archivo por día, `AAAA-MM-DD.md` (hora local de la PC).
- Un `LEEME.md` con estas mismas reglas.

## Cómo se escribe

- **Solo se agrega al final.** Nada de editar ni borrar lo anterior: si algo estaba mal, se agrega una línea que lo corrige.
- Una nota por línea (o por bloque corto), con este formato:

  ```text
  AAAA-MM-DD HH:MM · autor · texto
  ```

  Ejemplo inventado: `2026-12-17 14:07 · muse · medición de 3 h terminada, código de salida 0, carpeta de la medición intacta`.
- `autor` es `muse`, `claude` o `manager`.
- **Sin secretos**: ni tokens, ni keys, ni contraseñas, ni la clave de transmisión. Tampoco datos de fans ni mensajes privados. Si hace falta decir
  que algo existe, se dice dónde vive («en `datos/secretos/…`»), no su contenido.
- Se escriben los hechos que el otro necesita para no repetir ni pisar: qué se corrió, con qué resultado, qué quedó a medias, qué se cambió en la
  máquina (y cómo deshacerlo), qué se le pidió al manager y qué contestó.

## Cuándo se lee y cuándo se escribe

- **Al empezar** una tarea con la PC o el NAS: leer el archivo de hoy y el de los dos días anteriores.
- **Al terminar** (o al parar por un bloqueo): escribir un resumen, con el número del issue si lo hay (`#N`).
- Antes de tocar algo que otro pudo dejar a medias (una medición, la cocina, un reinicio de Docker), buscar en la bitácora si está en marcha.

## Reglas de la PC que también van aquí

- Todo corre oculto: ninguna ventana de PowerShell o de terminal ni apps (VLC, etc.) salvo que el manager lo pida.
- Los commits desde la PC solo con una identidad noreply de GitHub (ver el issue de la identidad en el [roadmap](https://github.com/7r5/vtshow-engine/issues/13));
  mientras no esté fijada, sin commits desde la PC. El código se cambia en una rama y un PR, y Claude lo revisa y lo mezcla.
- No reiniciar nada durante una medición y no cambiar umbrales después de ver datos.

## Qué NO es

No sustituye a los issues (lo que hay que hacer vive en ellos) ni a `docs/decisiones.md` (lo decidido y por qué). La bitácora es el rastro
de lo que pasó en las máquinas, para quien llega después.
