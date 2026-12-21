# Crear un personaje nuevo

Un personaje es una carpeta (`personajes/<slug>/`) con su Biblia, recetas, escenas, arte, voz y
límites. El motor no sabe de ningún personaje: todo lo de uno vive en su paquete y en su propia
base (`datos/personajes/<slug>/nucleo.db`). Los personajes reales viven en su repo privado y se
cargan con `VTSHOW_PERSONAJES` (o `--personajes`); este repo solo trae el de ejemplo y la
plantilla. Recorrido completo, de cero a un show simulado:

## 1. Crear el paquete desde la plantilla

```bash
vtshow personaje nuevo <slug> --nombre "<Nombre>"
vtshow validar personajes/<slug>
```

`nuevo` copia `personajes/_plantilla/`, sustituye el slug y el nombre, y valida el resultado.
El slug va en minúsculas, sin espacios (`a-z`, `0-9` y guion). `validar` dice cada problema si
los hay; un paquete con problemas no se da de alta.

Qué hay que rellenar en el paquete (todo con el personaje de ejemplo como guía):

- `personaje.yaml`: nombre público, zona horaria, horarios, canales y la voz (proveedor y
  modelo; el id de la voz NO va aquí: va en `datos/secretos/<slug>.yaml`).
- `biblia/`: la personalidad por capas (canon, personalidad pública, emociones, tarjetas).
- `recetas/`: qué decir en cada situación (apertura, canción, sub, cierre…), en Markdown.
- `escenas.yaml`, `avatar.yaml`, `arte/`: las escenas del show y el arte del avatar
  (los binarios no van en el repo: ver `docs/escenas.md` y el manifiesto de arte).
  **Ojo con la escena inicial:** el preflight del pod (#28) revisa que el audio del stream
  suene antes de abrir, y eso supone que la escena inicial tiene música (`musica:` en su
  entrada del escenario). Si tu escena inicial es silenciosa a propósito, el chequeo de
  audio no aplica y se salta — pero entonces un stream mudo de verdad tampoco se detecta
  antes de abrir.
- `limites.yaml`, `chat.yaml`, `cerebro.yaml`, `canto.yaml`, `frases.yaml`, `manager.yaml`:
  límites del show, redes y enlaces permitidos, presupuesto del Cerebro, canto y frases
  de respaldo.

## 2. Darlo de alta

```bash
vtshow personaje alta <slug>
```

Crea su base en `datos/personajes/<slug>/nucleo.db` y lo registra en el anfitrión. Cada
personaje tiene su base: fila, comunidad, memoria y gasto no se comparten con ningún otro.
Dar de alta dos veces el mismo slug es seguro (no duplica nada), y abrir la base de un
personaje con el paquete de otro es un error (`base_de_otro_personaje`).

## 3. Tokens

```bash
vtshow token nuevo --cliente muse --personaje <slug>                       # solo ese personaje
vtshow token nuevo --cliente muse --personaje <slug-a> --personaje <slug-b>  # varios
```

Un token de un solo personaje solo ve ese personaje (la API responde 403 para los demás) y
las herramientas del MCP lo usan por defecto. Un token de varios personajes no tiene
personaje por defecto: cada llamada del MCP debe decir `personaje`, o el puente MCP
responde `falta_personaje` (ese error lo da el puente, no la API). El token se muestra una
sola vez; guárdalo en el gestor de secretos, nunca en el repo.

**Ojo:** `token nuevo` sin `--personaje` crea un token `*`, válido para **todos** los
personajes. Es el error más fácil de cometer cuando hay varios: di siempre el `--personaje`
explícito, un slug por flag.

## 4. Probarlo sin salir al aire

```bash
vtshow simular --slug <slug> --horas 2                       # su show, solo
vtshow simular --slug pixela --slug <slug> --horas 2         # dos personajes, mismo Núcleo
```

Con dos `--slug`, los dos personajes conviven en el mismo Núcleo (mismo anfitrión, misma
cocina) y el reporte sale por personaje: bases, tokens, memoria y gasto separados, y nada de
uno aparece en el otro. Los shows van uno tras otro, no a la vez: el anfitrión admite un solo
turno activo en la máquina (los turnos traslapados son un error, `turno_traslapado`), porque
hay una sola PC de stream. La prueba `el_motor_no_menciona_a_ningun_personaje` sigue
exigiendo que el código del motor no nombre a ningún personaje concreto.

## 5. Antes de producción

- Los secretos del personaje van en `datos/secretos/<slug>.yaml` (permisos 0600), fuera del repo.
- En el NAS, los paquetes viven fuera del repo del motor: ver `docs/despliegue-nas.md`
  («Los personajes viven aparte», `VTSHOW_PERSONAJES_HOST`).
- Transmitir de verdad lo autoriza el manager, siempre; crear el personaje no autoriza nada.
