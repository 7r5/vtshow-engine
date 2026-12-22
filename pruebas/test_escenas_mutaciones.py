"""Cada regla de las escenas se rompe a propósito y alguna prueba tiene que darse cuenta (`pytest -m mutacion`).

Tres niveles, como en el avatar: las cuentas (motor.js) con sus pruebas de Node; las páginas (escenario.js, las
de Pixela y el modo incrustado del avatar) con las pruebas de Chromium; y el servidor, el adaptador y la
configuración (Python) sobre una copia del repo.

Cada mutación dice qué se rompe (`antes` → `despues`); `antes` tiene que aparecer exactamente una vez: si alguien
reescribe el código y el texto ya no está, la prueba falla y avisa, en vez de pasar en falso."""
from __future__ import annotations

import os
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_mutaciones_cerebro import _cola, _copiar, _pytest

pytestmark = pytest.mark.mutacion

RAIZ = Path(__file__).resolve().parents[1]
MOTOR_JS = RAIZ / "vtshow" / "escenas" / "web" / "motor.js"
PRUEBAS_NODE = sorted((RAIZ / "pruebas" / "escenas").glob("*.test.mjs"))


def _una_vez(texto: str, antes: str, nombre: str) -> None:
    veces = texto.count(antes)
    assert veces == 1, f"«{nombre}»: el texto a romper aparece {veces} veces (tiene que ser 1): actualiza la mutación\n  {antes!r}"


def _exigir() -> bool:
    return os.environ.get("VTSHOW_EXIGIR_NAVEGADOR") == "1"


# ── las cuentas (Node) ────────────────────────────────────────────

MOTOR = [
    ("el lienzo se recorta en vez de caber", "const k = Math.min(ancho / lienzo.ancho, alto / lienzo.alto);",
     "const k = Math.max(ancho / lienzo.ancho, alto / lienzo.alto);"),
    ("el lienzo no se centra a lo ancho", "ox: (ancho - lienzo.ancho * k) / 2", "ox: 0"),
    ("el lienzo no se centra a lo alto", "oy: (alto - lienzo.alto * k) / 2", "oy: 0"),
    ("la caja recorta en vez de caber", "const s = Math.min(w / nw, h / nh);", "const s = Math.max(w / nw, h / nh);"),
    ("la caja no centra", "x: x + (w - nw * s) / 2", "x: x"),
    ("la escala de la capa se ignora", "const [sx, sy] = capa.escala ?? [1, 1];", "const [sx, sy] = [1, 1];"),
    ("el giro se ignora", "rot: capa.rot ?? 0", "rot: 0"),
    ("la posición no se escala (x)", "left: `${s.ox + g.x * s.k}px`", "left: `${g.x}px`"),
    ("la posición no se escala (y)", "top: `${s.oy + g.y * s.k}px`", "top: `${g.y * s.k}px`"),
    ("el tamaño no se escala a la pantalla", "scale(${g.sx * s.k}, ${g.sy * s.k})", "scale(${g.sx}, ${g.sy})"),
    ("el giro va al revés", "px * Math.cos(a) - py * Math.sin(a)", "px * Math.cos(a) + py * Math.sin(a)"),
    ("la escala negativa no lleva a la izquierda", "const px = u * g.sx, py = v * g.sy;", "const px = u * Math.abs(g.sx), py = v * g.sy;"),
    ("el avatar no se escala con la pantalla", "escala: capa.escala * s.k", "escala: capa.escala"),
    ("el avatar no se mide desde el centro (x)", "x: s.ox + capa.x * s.k - s.ancho / 2", "x: s.ox + capa.x * s.k"),
    ("el avatar no se mide desde el centro (y)", "y: s.oy + capa.y * s.k - s.alto / 2", "y: capa.y * s.k - s.alto / 2"),
    ("la similitud del color se ignora", "const base = Math.hypot(u - ku, v - kv) - croma.similitud;",
     "const base = Math.hypot(u - ku, v - kv);"),
    ("el borde del color sin suavizar como OBS", "const mascara = tope(base / croma.suavidad) ** 1.5;",
     "const mascara = tope(base / croma.suavidad);"),
    ("sin quitar el reflejo", "const reflejo = tope(base / croma.derrame) ** 1.5;", "const reflejo = 1;"),
    ("la transparencia se reemplaza", "pixeles[i + 3] = pixeles[i + 3] * mascara;", "pixeles[i + 3] = 255 * mascara;"),
    ("la lista no avanza", "return (actual + 1) % total;", "return 0;"),
    ("al azar repite la misma", "return i >= actual ? i + 1 : i;", "return i;"),
    ("al azar siempre empieza por la primera", "if (actual < 0) return Math.min(total - 1, Math.floor(rnd() * total));",
     "if (actual < 0) return 0;"),
    ("una lista de una pista se sale", "if (total <= 1) return 0;", ""),
    ("la rampa se pasa hacia atrás", "Math.min(1, Math.max(0, (ahora - inicio) / ms))", "Math.min(1, (ahora - inicio) / ms)"),
    ("la rampa salta al final", "return p >= 1 ? hacia : desde + (hacia - desde) * p;", "return hacia;"),
    ("cualquier archivo que contenga .webm es video", r"(\?|$)", ""),
]


def _node() -> str:
    node = shutil.which("node")
    if not node:
        if _exigir():
            pytest.fail("falta node: las cuentas de las escenas no se pueden probar")
        pytest.skip("falta node")
    return node


def _correr_node(motor: Path) -> subprocess.CompletedProcess:
    return subprocess.run([_node(), "--test", *map(str, PRUEBAS_NODE)], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "VTSHOW_MOTOR_ESCENAS": str(motor)}, cwd=RAIZ)


def test_el_motor_sin_tocar_pasa_sus_pruebas():
    r = _correr_node(MOTOR_JS)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


@pytest.mark.parametrize("nombre, antes, despues", MOTOR, ids=[m[0] for m in MOTOR])
def test_el_motor_roto_a_proposito_lo_atrapan_las_pruebas_de_node(tmp_path, nombre, antes, despues):
    original = MOTOR_JS.read_text(encoding="utf-8")
    _una_vez(original, antes, nombre)
    roto = tmp_path / "motor.js"
    roto.write_text(original.replace(antes, despues), encoding="utf-8")
    r = _correr_node(roto)
    assert r.returncode != 0, f"SOBREVIVIÓ: «{nombre}». Las pruebas del motor no notan esta regla rota."


# ── las páginas, en Chromium ──────────────────────────────────────

NAVEGADOR = "pruebas/test_escenas_navegador.py"
# de dónde se copia cada página y con qué variable la usa la prueba
COPIAS = {"escenas": ("vtshow/escenas/web", "VTSHOW_WEB_ESCENAS", ""),
          "avatar": ("vtshow/avatar/web", "VTSHOW_WEB", ""),
          "pixela": ("personajes/pixela/escenas", "VTSHOW_PAGINAS_ESCENAS", "paginas")}
INICIAL = "test_la_escena_inicial_pone_cada_capa_en_su_sitio_y_no_pide_nada_fuera"
TRANSICION = "test_cambiar_de_escena_espera_el_punto_de_la_transicion"
EN_VIVO = "test_en_vivo_capas_en_espejo_giro_video_y_avatar_encuadrado"
MUSICA = "test_la_musica_sigue_entre_escenas_con_la_misma_lista_y_cambia_o_se_corta_en_las_demas"
RECETA = "test_la_musica_de_una_receta_sube_baja_y_se_apaga_y_los_efectos_no_se_repiten"
MEDIO = "test_un_medio_se_reporta_de_principio_a_fin_y_se_puede_cortar"
PERSISTEN = "test_el_chat_y_las_paginas_persistentes_viven_entre_escenas"
LETRA = "test_fondo_de_color_fuera_y_la_letra_del_canto_la_pinta_la_escena"
LARGA = "test_una_linea_larga_se_encoge_hasta_caber_y_la_que_sigue_no_pasa_de_un_renglon"
FIJA = "test_una_escena_fija_se_ve_sola_sin_sonar_ni_reportar"
RECARGA = "test_recargar_la_pagina_vuelve_a_la_ultima_escena_pedida_sin_transicion"
DE_PIXELA = "test_las_paginas_de_pixela_muestran_el_chat_y_los_eventos"
CUENTA = "test_la_cuenta_regresiva_usa_la_hora_del_personaje_no_la_de_la_maquina"

PAGINA = [
    ("la escena cambia sin esperar el punto de la transición", "escenas", "escenario.js",
     "turno.temporizador = setTimeout(cortarYa, cfg.transicion.corte_ms);", "cortarYa();", TRANSICION),
    ("lo de la escena anterior se queda encima", "escenas", "escenario.js", "  quitar(capas);\n", "", TRANSICION),
    ("el chat se recarga cada vez que se ve", "escenas", "escenario.js",
     "dato.el.classList.remove(\"oculta\");", "dato.el.src = dato.el.src; dato.el.classList.remove(\"oculta\");", PERSISTEN),
    ("las páginas de la escena no reciben los eventos", "escenas", "escenario.js",
     "[...paginas, ...capas.filter((p) => p.dato).map((p) => p.dato)]", "[...paginas]", PERSISTEN),
    ("la ventana de chat también recibe los eventos", "escenas", "escenario.js",
     ".filter(([k]) => k !== \"chat\")", ".filter(() => true)", PERSISTEN),
    ("el avatar se ve en una escena que no lo lleva", "escenas", "escenario.js",
     "avatar.el.classList.toggle(\"oculta\", !hayAvatar);", "avatar.el.classList.remove(\"oculta\");", INICIAL),
    ("al avatar no se le dice dónde ponerse", "escenas", "escenario.js",
     "avatar.encuadre = M.encuadreAvatar(capa, s);", "", EN_VIVO),
    ("la misma lista vuelve a empezar al cambiar de escena", "escenas", "escenario.js",
     "if (FIJA || (fondo?.lista ?? null) === (nombre ?? null)) return;", "if (FIJA) return;", MUSICA),
    ("la música sigue en una escena sin música", "escenas", "escenario.js",
     "if (fondo) { fondo.audio.pause(); fondo = null; }", "if (fondo && nombre) { fondo.audio.pause(); fondo = null; }", MUSICA),
    ("la lista se queda en la primera pista", "escenas", "escenario.js", "audio.addEventListener(\"ended\", sigue);", "", MUSICA),
    ("la música de la receta no se repite", "escenas", "escenario.js", "audio.loop = true;", "audio.loop = false;", RECETA),
    ("el volumen salta en vez de bajar", "escenas", "escenario.js",
     "const v = M.rampa(desde, nivel, inicio, ms, performance.now());", "const v = nivel;", RECETA),
    ("el volumen del medio se ignora", "escenas", "escenario.js",
     "audio.volume = nivel * medio.volumen;", "audio.volume = nivel;", RECETA),
    ("la música apagada no se anota como terminada", "escenas", "escenario.js", "terminadas.push(musica.clave);", "", RECETA),
    ("el mismo efecto suena dos veces", "escenas", "escenario.js", "if (efectos.includes(clave)) return;", "", RECETA),
    ("un video terminado se queda en pantalla", "escenas", "escenario.js",
     "m.estado = \"terminado\"; el.remove(); reportar(true);", "m.estado = \"terminado\"; reportar(true);", MEDIO),
    ("cortar el medio no lo quita", "escenas", "escenario.js", "    m.el.remove();\n    medios.delete(clave);\n", "", MEDIO),
    ("recargar vuelve a la escena inicial", "escenas", "escenario.js",
     "cambiar(cfg.escena_pedida);", "cambiar(cfg.inicial);", RECARGA),
    ("una escena fija reporta como si fuera el show", "escenas", "escenario.js",
     "if (FIJA || !listo) return;", "if (!listo) return;", FIJA),
    ("el fondo de color no se quita", "escenas", "escenario.js", "M.quitarColor(datos.data, capa.croma);", "", LETRA),
    ("la letra que manda el avatar no se pinta", "escenas", "escenario.js",
     "} else if (m.tipo === \"letra\")", "} else if (false)", LETRA),
    ("la línea larga no se encoge", "escenas", "escenario.js",
     "alto() > caja.clientHeight", "false", LARGA),
    ("la que sigue se parte en varios renglones", "escenas", "estilo.css",
     "white-space: nowrap; text-overflow", "text-overflow", LARGA),
    ("una palabra sin espacios se sale de la caja", "escenas", "estilo.css",
     "overflow-wrap: anywhere; ", "", LARGA),
    ("el avatar incrustado no manda la letra", "avatar", "avatar.js", "if (INCRUSTADO) this.enviarLetra(", "if (false) this.enviarLetra(", LETRA),
    ("la letra sale dos veces (avatar y escena)", "avatar", "avatar.js",
     "document.querySelector(\"#letra\").style.visibility = \"hidden\";", "", EN_VIVO),
    ("la cuenta regresiva usa la hora de la máquina", "pixela", "comun.js",
     "if (q.get(\"tz\")) op.timeZone = q.get(\"tz\");", "", CUENTA),
    ("las ventanas de eventos no escuchan", "pixela", "comun.js", "if (m.evento) fn(m.evento);", "", DE_PIXELA),
    ("el chat pide emotes a internet", "pixela", "chat.html",
     "if (sg.type === \"emote\" && /^[\\w-]+(\\/[\\w.-]+)*$/.test(sg.url || \"\"))", "if (sg.type === \"emote\")", DE_PIXELA),
]


@pytest.mark.parametrize("nombre, donde, archivo, antes, despues, prueba", PAGINA, ids=[m[0] for m in PAGINA])
def test_la_pagina_rota_a_proposito_la_atrapan_las_pruebas_de_chromium(tmp_path, nombre, donde, archivo, antes, despues, prueba):
    try:
        import playwright  # noqa: F401
    except ImportError:
        if _exigir():
            pytest.fail("falta playwright")
        pytest.skip("falta playwright")
    origen, variable, dentro = COPIAS[donde]
    copia = tmp_path / "copia"
    shutil.copytree(RAIZ / origen, copia)
    ruta = copia / dentro / archivo
    original = ruta.read_text(encoding="utf-8")
    _una_vez(original, antes, nombre)
    ruta.write_text(original.replace(antes, despues), encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "pytest", NAVEGADOR, "-k", prueba, "-x", "-q", "-rf", "--no-header", "-p", "no:cacheprovider"],
                       capture_output=True, text=True, timeout=300, cwd=RAIZ, env={**os.environ, variable: str(copia)})
    assert "skipped" not in r.stdout, f"«{nombre}»: la prueba se saltó (no hay Chromium): no probó nada\n{r.stdout[-800:]}"
    assert r.returncode == 1, f"SOBREVIVIÓ: «{nombre}» (se esperaba que fallara {prueba}):\n{r.stdout[-2500:]}"
    assert f"::{prueba}" in r.stdout, f"«{nombre}»: falló otra cosa, no la prueba esperada:\n{r.stdout[-2500:]}"


# ── el servidor, el adaptador y la configuración (Python) ─────────

SERVIDOR = "pruebas/test_escenas_servidor.py"
CONFIG = "pruebas/test_escenas.py"
PYTHON = [
    ("se sirve cualquier archivo de datos/", "vtshow/escenas/servidor.py",
     "ruta = _dentro(arte, nombre) if nombre in en_manifiesto else None", "ruta = _dentro(arte, nombre)",
     f"{SERVIDOR}::test_solo_se_sirve_lo_del_manifiesto_y_las_paginas"),
    ("se acepta una escena que no existe", "vtshow/escenas/servidor.py", "if orden.nombre not in nombres:", "if False:",
     f"{SERVIDOR}::test_una_orden_que_no_se_puede_cumplir_se_rechaza"),
    ("se acepta un medio que no existe", "vtshow/escenas/servidor.py",
     'if orden.tipo in ("medio", "musica") and orden.archivo not in medios:', "if False:",
     f"{SERVIDOR}::test_una_orden_que_no_se_puede_cumplir_se_rechaza"),
    ("se acepta un efecto que no existe", "vtshow/escenas/servidor.py",
     'if orden.tipo == "efecto" and orden.nombre not in medios:', "if False:",
     f"{SERVIDOR}::test_una_orden_que_no_se_puede_cumplir_se_rechaza"),
    ("al recargar se olvida la escena pedida", "vtshow/escenas/servidor.py", 'pedida["escena"] = orden.nombre', "pass",
     f"{SERVIDOR}::test_la_pagina_que_se_recarga_vuelve_a_la_ultima_escena_pedida"),
    ("un reporte viejo se toma por actual", "vtshow/escenas/cliente.py", ' or d["edad_ms"] > self.vida_ms', "",
     f"{SERVIDOR}::test_el_conductor_solo_sabe_lo_que_la_pagina_reporto"),
    ("sin reporte la música se da por apagada", "vtshow/escenas/cliente.py",
     'return f is None or f.get("musica") is not None', 'return bool(f and f.get("musica"))',
     f"{SERVIDOR}::test_el_conductor_solo_sabe_lo_que_la_pagina_reporto"),
    ("música pedida se da por sonando", "vtshow/escenas/cliente.py",
     'if m.get("clave") == clave and m.get("sonando"):', 'if m.get("clave") == clave:',
     f"{SERVIDOR}::test_el_conductor_solo_sabe_lo_que_la_pagina_reporto"),
    ("cortar el medio deja la canción sonando", "vtshow/escenas/cliente.py", "self.avatar.detener_canto()", "pass",
     f"{SERVIDOR}::test_el_adaptador_manda_cada_cosa_con_su_forma"),
    ("se copia un archivo distinto del registrado", "vtshow/escenas/config.py", "elif sha256(origen) != a.sha256:", "elif False:",
     f"{CONFIG}::test_traer_copia_solo_lo_registrado_y_no_toca_el_origen"),
    ("se verifica solo el tamaño, no el contenido", "vtshow/escenas/config.py",
     "elif ruta.stat().st_size != a.bytes or sha256(ruta) != a.sha256:", "elif ruta.stat().st_size != a.bytes:",
     f"{CONFIG}::test_traer_copia_solo_lo_registrado_y_no_toca_el_origen"),
    ("una ruta puede salirse de su carpeta", "vtshow/escenas/config.py",
     'or any(p in (".", "..") or not _SEGMENTO.fullmatch(p) for p in partes)', "or any(not _SEGMENTO.fullmatch(p) for p in partes)",
     f"{CONFIG}::test_una_ruta_que_no_es_relativa_y_limpia_se_rechaza"),
    ("un nombre de escenas.yaml sin escena pasa", "vtshow/escenas/config.py", "if nombre not in existentes:", "if False:",
     f"{CONFIG}::test_cada_nombre_logico_de_escenas_yaml_tiene_su_escena"),
    ("una imagen sin medidas pasa", "vtshow/escenas/config.py",
     "elif uso in _CON_MEDIDAS and not (entrada.ancho and entrada.alto):", "elif False:",
     f"{CONFIG}::test_una_imagen_sin_medidas_o_un_manifiesto_repetido_se_rechazan"),
    ("dos avatares en una escena pasan", "vtshow/escenas/config.py", 'for tipo in ("avatar", "chat", "letra"):', 'for tipo in ("chat", "letra"):',
     f"{CONFIG}::test_un_escenario_a_medias_se_rechaza"),
    ("el video de la pista de audio da las medidas", "vtshow/escenas/medidas.py", "if ancho and alto:", "if True:",
     f"{CONFIG}::test_las_medidas_se_leen_de_la_cabecera"),
    ("un binario en mayúsculas entra al repo", "vtshow/personajes/paquete.py", "archivo.suffix.lower() in _BINARIOS",
     "archivo.suffix in _BINARIOS", f"{CONFIG}::test_en_el_paquete_no_entran_binarios_ni_secretos"),
    ("una key en una página no se ve", "vtshow/personajes/paquete.py", '".json", ".html", ".js", ".css"}', '".json"}',
     f"{CONFIG}::test_en_el_paquete_no_entran_binarios_ni_secretos"),
]


@pytest.mark.parametrize("nombre, archivo, antes, despues, prueba", PYTHON, ids=[m[0] for m in PYTHON])
def test_la_regla_rota_en_python_hace_fallar_su_prueba(tmp_path, nombre, archivo, antes, despues, prueba):
    copia = _copiar(tmp_path / "copia")
    ruta = copia / archivo
    original = ruta.read_text(encoding="utf-8")
    _una_vez(original, antes, nombre)
    ruta.write_text(original.replace(antes, despues), encoding="utf-8")
    py_compile.compile(str(ruta), doraise=True, cfile=str(tmp_path / "x.pyc"))   # rota la regla, no el archivo
    r = _pytest(copia, (prueba,))
    assert r.returncode == 1, f"«{nombre}» se rompió y ninguna prueba lo notó (pytest salió con {r.returncode}):\n{_cola(r)}"
    assert "failed" in r.stdout, f"debe ser una prueba que falla, no un error de importación:\n{_cola(r)}"
