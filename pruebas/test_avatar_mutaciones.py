"""«Cada regla nueva se rompe a propósito»: se le descompone el código del avatar, una cosa a la vez, y las pruebas
tienen que darse cuenta. Si una mutación sobrevive, esa regla no estaba probada.

Son lentas (cada mutación corre pruebas de verdad): van aparte, `pytest -m mutacion`, en su trabajo de CI.
Dos niveles:
  · el motor (motor.js) con sus pruebas de Node: ~70 mutaciones, cada una en una copia y en segundos;
  · la página (avatar.js) en Chromium: cada mutación corre las pruebas del navegador que la tienen que atrapar.

Cada mutación dice qué se rompe (`antes` → `despues`). `antes` tiene que aparecer exactamente una vez en el
archivo: si alguien reescribe el código y el texto ya no está, la prueba falla y avisa, en vez de pasar en falso."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
WEB = RAIZ / "vtshow" / "avatar" / "web"
PRUEBAS_NODE = sorted((RAIZ / "pruebas" / "avatar").glob("*.test.mjs"))


def _exigir() -> bool:
    return os.environ.get("VTSHOW_EXIGIR_NAVEGADOR") == "1"


def _node() -> str:
    node = shutil.which("node")
    if not node:
        if _exigir():
            pytest.fail("falta node: las pruebas del motor del avatar no pueden correr")
        pytest.skip("falta node")
    return node


def _correr_node(motor: Path) -> subprocess.CompletedProcess:
    return subprocess.run([_node(), "--test", *map(str, PRUEBAS_NODE)], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "VTSHOW_MOTOR": str(motor)}, cwd=RAIZ)


def test_el_motor_sin_tocar_pasa_todas_sus_pruebas():
    r = _correr_node(WEB / "motor.js")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


# (nombre, antes, después). Lo que cada una descompone, en palabras.
MOTOR = [
    # ── el modelo ──
    ("formato del modelo sin revisar", "capas.formato !== 1", "false"),
    ("estados repetidos sin revisar", "if (delModelo.has(e.nombre)) throw", "if (false) throw"),
    ("estados faltantes sin revisar", "if (faltan.length) throw", "if (false) throw"),
    ("base ajena sin revisar", "if (!estados.includes(base)) throw", "if (false) throw"),
    ("estado sin capas aceptado", "|| e.capas.length === 0) throw", "|| false) throw"),
    ("ruta de imagen sin revisar", "!/^capas\\/[A-Za-z0-9._-]+\\.png$/.test(c.imagen)", "false"),
    ("ruta de imagen acepta subcarpetas y ..", "^capas\\/[A-Za-z0-9._-]+\\.png$", "^capas\\/.+\\.png$"),
    ("ruta de imagen acepta cualquier extensión", "\\.png$/.test(c.imagen)", "\\.[a-z]+$/.test(c.imagen)"),
    ("se_ve desconocido aceptado", "if (!SE_VE.has(c.se_ve)) throw", "if (false) throw"),
    ("cuadros inválidos aceptados", "c.cuadros < 1) throw", "c.cuadros < -9) throw"),
    ("fps inválido aceptado", "c.fps <= 0) throw", "c.fps <= -9) throw"),
    ("tamaño no positivo aceptado", "Number.isInteger(n) && n > 0", "Number.isInteger(n)"),
    ("movimiento sin declarar aceptado", "if (!m || typeof m.tipo", "if (false && typeof m.tipo"),
    ("estado mudo (nada con la boca cerrada) aceptado", "if (!e.capas.some((c) => c.se_ve !== \"hablando\")) throw", "if (false) throw"),
    ("medidas distintas de una misma imagen aceptadas", "medidas.get(c.imagen) !== m)", "false)"),
    ("movimiento sin fórmula no avisa", "if (mueve && !SIN_MOVIMIENTO.has(t) && !CON_FORMULA.has(t))", "if (false)"),
    # ── qué se ve ──
    ("boca cerrada/abierta al revés", "bocaAbierta ? c.se_ve === \"hablando\" : c.se_ve === \"callada\"",
     "bocaAbierta ? c.se_ve === \"callada\" : c.se_ve === \"hablando\""),
    ("«siempre» no se ve siempre", "c.se_ve === \"siempre\" || (bocaAbierta", "c.se_ve === \"nunca\" || (bocaAbierta"),
    ("hoja de sprites sin fps", "Math.floor(Math.max(ms, 0) / 1000 * capa.fps)", "Math.floor(Math.max(ms, 0) / 1000)"),
    ("hoja de sprites sin dar la vuelta", "* capa.fps) % capa.cuadros", "* capa.fps) % 999"),
    ("hoja de sprites con cuadro negativo", "Math.max(ms, 0) / 1000 * capa.fps", "ms / 1000 * capa.fps"),
    # ── movimiento del modelo y respiración ──
    ("movimiento callada/hablando al revés", "estado.movimiento[bocaAbierta ? \"hablando\" : \"callada\"]",
     "estado.movimiento[bocaAbierta ? \"callada\" : \"hablando\"]"),
    ("movimiento en radianes por segundo, no Hz", "Math.sin(2 * Math.PI * m.x_frec * s)", "Math.sin(m.x_frec * s)"),
    ("movimiento sin amplitud en Y", "y: m.y_amp * Math.sin", "y: Math.sin"),
    ("Float dibujado como Wobble (tiembla)", 'if (tipo === "float") {', "if (false) {"),
    ("Float sin tope de amplitud", "Math.min(Math.abs(amp), flotar.amplitud_px)", "Math.abs(amp)"),
    ("Float siempre hacia el mismo lado", "Math.sign(amp) * ", ""),
    ("Float mueve un eje sin frecuencia", "(frec ? Math.sign(amp)", "(true ? Math.sign(amp)"),
    ("la pose no pasa el flotar del paquete", "msEnEstado, flotar);", "msEnEstado);"),
    ("«None» se mueve igual", "if (SIN_MOVIMIENTO.has(tipo)) return { x: 0, y: 0 };", ""),
    ("respiración con otro periodo", "(2 * Math.PI * ms) / periodo_ms", "(Math.PI * ms) / periodo_ms"),
    ("respiración sin apagarse con amplitud 0", "if (!amplitud_px) return 0;", ""),
    # ── balanceo ──
    ("balanceo al doble de BPM", "const tiempo = 60000 / bal.bpm", "const tiempo = 30000 / bal.bpm"),
    ("balanceo ignora golpes_por_tiempo", "tiempo / (perfil.golpes_por_tiempo > 0 ? perfil.golpes_por_tiempo : 1)", "tiempo"),
    ("balanceo sin desfase", "(cursorMs - (bal.desfase_ms ?? 0)) / periodo", "cursorMs / periodo"),
    ("balanceo sin rampa", "const rampa = Math.min(1, Math.max(0, Math.min(entra, sale)));", "const rampa = 1;"),
    ("balanceo sin rampa de entrada", "Math.min(entra, sale)", "sale"),
    ("balanceo sin rampa de salida", "Math.min(entra, sale)", "entra"),
    ("rampa de un tiempo en vez de dos", "cursorMs / (2 * tiempo)", "cursorMs / tiempo"),
    ("rampa puede pasar de 1", "Math.min(1, Math.max(0, Math.min(entra, sale)))", "Math.max(0, Math.min(entra, sale))"),
    ("rampa puede ser negativa", "Math.min(1, Math.max(0, Math.min(entra, sale)))", "Math.min(1, Math.min(entra, sale))"),
    ("rebote hacia abajo", "const y = -rampa", "const y = rampa"),
    ("rebote sin valor absoluto (media onda)", "Math.abs(Math.sin(Math.PI * fase))", "Math.sin(Math.PI * fase)"),
    ("rebote al ritmo de medio vaivén erróneo", "Math.sin(Math.PI * fase)", "Math.sin(2 * Math.PI * fase)"),
    ("balanceo sin amplitud", "rampa * (perfil.amplitud_px ?? 0) * Math.sin", "rampa * Math.sin"),
    ("balanceo con seno desfasado", "Math.sin(2 * Math.PI * fase);\n  const y", "Math.cos(2 * Math.PI * fase);\n  const y"),
    ("balanceo sin BPM igual balancea", "|| !(finito(bal.bpm) && bal.bpm > 0)", "|| false"),
    ("balanceo sin perfil igual balancea", "if (!bal || !perfil", "if (!bal"),
    ("balanceo sin la guarda de NaN", "if (!Number.isFinite(x) || !Number.isFinite(y)) return", "if (false) return"),
    ("balanceo sin la guarda de golpes <= 0", "perfil.golpes_por_tiempo > 0 ? perfil.golpes_por_tiempo : 1", "perfil.golpes_por_tiempo"),
    ("balanceo sin duración no se queda en rampa 1", "duracionMs === undefined ? 1 :", "duracionMs === undefined ? 0 :"),
    ("perfil de reserva sin golpes por defecto", "{ golpes_por_tiempo: 1, ...reserva }", "reserva"),
    ("perfil ignora el por_defecto del plan", "?? bal?.perfiles?.por_defecto", ""),
    ("perfil del plan pisado por el de reserva", "bal?.perfiles?.[cara] ??", "undefined ??"),
    # ── caras y letra ──
    ("la cara cambia un instante tarde", "if (e.desde_ms <= ms) cara = e.expresion;", "if (e.desde_ms < ms) cara = e.expresion;"),
    ("la cara cambia antes de tiempo", "if (e.desde_ms <= ms) cara = e.expresion;", "if (e.desde_ms <= ms + 1) cara = e.expresion;"),
    ("la cara nunca pasa de la primera", "if (e.desde_ms <= ms) cara = e.expresion;\n    else break;", "if (e.desde_ms <= ms && !cara) cara = e.expresion;\n    else break;"),
    ("próximo cambio en el pasado", "e.desde_ms > ms) ?? null", "e.desde_ms >= 0) ?? null"),
    ("la letra aguanta una línea de más", "l.inicio_ms <= ms && ms < l.fin_ms", "l.inicio_ms <= ms && ms <= l.fin_ms"),
    ("la letra aparece antes", "l.inicio_ms <= ms && ms < l.fin_ms", "l.inicio_ms - 1 <= ms && ms < l.fin_ms"),
    ("la letra siguiente es la misma", "letra.find((l) => l.n > actual.n) ?? null", "actual"),
    # ── el plan ──
    ("plan acepta rutas con ..", "(?!.*\\.\\.)", ""),
    ("plan acepta rutas absolutas", "(?![/\\\\])", ""),
    ("plan acepta cualquier extensión", "\\.(mp3|wav|ogg|flac|m4a)$/", "\\.[a-z0-9]+$/"),
    ("plan acepta URLs", "[A-Za-z0-9._\\-/]+\\.(mp3", "[A-Za-z0-9._\\-/:]+\\.(mp3"),
    ("plan sin revisar el SHA de la mezcla", "!SHA.test(plan.mezcla_sha256 ?? \"\")", "false"),
    ("plan acepta un SHA corto", "/^[0-9a-f]{64}$/", "/^[0-9a-f]+$/"),
    ("plan sin revisar el SHA de la guía", "!SHA.test(plan.guia_sha256 ?? \"\")", "false"),
    ("plan con duración inválida", "plan.duracion_ms <= 0", "plan.duracion_ms < -9"),
    ("plan con letra fuera de la canción", "l.fin_ms <= plan.duracion_ms", "true"),
    ("plan con letra encimada", "l.inicio_ms < letra[i - 1].fin_ms", "false"),
    ("plan con letra sin texto", "!l.texto.trim()", "false"),
    ("plan con cara que no existe", "!modelo.estados.has(e.expresion)", "false"),
    ("plan con caras desordenadas", "!(e.desde_ms > caras[i - 1].desde_ms)", "false"),
    ("plan que no empieza en 0", "caras[0].desde_ms !== 0", "false"),
    ("plan con expresión final inventada", "!modelo.estados.has(plan.expresion_final ?? modelo.base)", "false"),
    ("plan con BPM inválido", "if (!(finito(bal.bpm) && bal.bpm > 0))", "if (false)"),
    ("plan con cara sin perfil", "if (!perfilDe(bal, c, null))", "if (false)"),
    # ── la boca por la envolvente de la cocina ──
    ("envolvente sin revisar el paso", "paso < BOCA_PASO_MS[0] || paso > BOCA_PASO_MS[1]", "false"),
    ("envolvente con paso menor al mínimo", "paso < BOCA_PASO_MS[0] ||", "paso < 0 ||"),
    ("envolvente con paso mayor al máximo", "|| paso > BOCA_PASO_MS[1]", "|| paso > 9999"),
    ("envolvente sin revisar el base64", "|| !BASE64.test(boca.niveles)", ""),
    ("envolvente sin tope de niveles", "if (crudo.length > BOCA_MAX_NIVELES) throw", "if (false) throw"),
    ("envolvente vacía aceptada", "!BASE64.test(boca.niveles)", "typeof boca.niveles !== \"string\" || !/^[A-Za-z0-9+/=]*$/.test(boca.niveles)"),
    ("envolvente de otro tipo aceptada", "if (!boca || typeof boca !== \"object\") throw new ErrorPlan(\"boca: no es un objeto\");", ""),
    ("nivel de la envolvente fuera de escala", "boca.niveles[i] / 255", "boca.niveles[i] / 100"),
    ("nivel de la envolvente fuera de la señal no es 0", "i < boca.niveles.length ? boca.niveles[i] / 255 : 0", "i < boca.niveles.length ? boca.niveles[i] / 255 : 1"),
    ("nivel de la envolvente antes de empezar no es 0", "return i >= 0 && i < boca.niveles.length", "return i < boca.niveles.length"),
    ("envolvente con el paso ignorado", "Math.floor(ms / boca.paso_ms)", "Math.floor(ms / 20)"),
    ("plan con envolvente sin revisar su duración", "Math.abs(dura - plan.duracion_ms) > BOCA_TOLERANCIA_MS", "false"),
    ("tolerancia de la envolvente de más", "const BOCA_TOLERANCIA_MS = 2000;", "const BOCA_TOLERANCIA_MS = 20000;"),
    ("plan con envolvente sin revisar su ajuste fino", "Math.abs(plan.boca_adelanto_ms ?? 0) <= 500", "true"),
    ("el plan no acepta la envolvente como fuente", "FUENTES_DE_BOCA = [\"envolvente\", \"guia\", \"mezcla\"]", "FUENTES_DE_BOCA = [\"guia\", \"mezcla\"]"),
    ("el plan con envolvente pide la guía igual", "if (plan.boca_por === \"guia\") {", "if (plan.boca_por === \"guia\" || plan.boca_por === \"envolvente\") {"),
    ("el plan con envolvente rota se acepta", "if (plan.boca_por === \"envolvente\") { //", "if (false) { //"),
    ("el plan con otra fuente de boca se acepta", "!FUENTES_DE_BOCA.includes(plan.boca_por)", "false"),
    # ── la boca ──
    ("la boca sin histéresis", "this.umbral - this.histeresis", "this.umbral"),
    ("la boca con histéresis al revés", "this.umbral - this.histeresis", "this.umbral + this.histeresis"),
    ("la boca sin suavizado", "ms - this.ultimoCambio >= this.suavizado_ms", "true"),
    ("la boca abre por encima, no en el umbral", "nivel >= this.umbral;", "nivel > this.umbral + 0.5;"),
    ("la boca no se reinicia al retroceder el tiempo", "if (ms < this.ultimoMs) this.reiniciar();", ""),
    ("la boca nace abierta", "this.abierta = false;\n    this.ultimoCambio", "this.abierta = true;\n    this.ultimoCambio"),
    ("la envolvente sin raíz", "Math.sqrt(suma / (fin - ini))", "suma / (fin - ini)"),
    ("la envolvente sin promediar los canales", "m /= canales.length;", ""),
    ("la envolvente sin elevar al cuadrado", "suma += m * m;", "suma += m;"),
    ("la ventana de la envolvente al doble", "(tasa * ventanaMs) / 1000", "(tasa * ventanaMs * 2) / 1000"),
    ("el nivel fuera de la señal no es 0", "i >= 0 && i < env.length ? env[i] : 0", "i >= 0 && i < env.length ? env[i] : 1"),
    ("el nivel con ventana corrida", "Math.floor(ms / ventanaMs)", "Math.floor(ms / ventanaMs) + 1"),
    # ── encuadre y pose ──
    ("encuadre que se sale del cuadro", "Math.min((ancho * (1 - 2 * margen)) / bw, (alto * (1 - 2 * margen)) / bh)",
     "Math.max((ancho * (1 - 2 * margen)) / bw, (alto * (1 - 2 * margen)) / bh)"),
    ("encuadre sin centrar", "ox: ancho / 2 - ((limites.x0 + limites.x1) / 2) * escala", "ox: ancho / 2"),
    ("encuadre fijo ignora el desplazamiento", "ox: ancho / 2 + (fijo.x ?? 0)", "ox: ancho / 2"),
    ("límites sin la holgura", "x0: x0 - holgura.x", "x0: x0"),
    ("límites que no ven todos los estados", "for (const e of modelo.estados.values()) {\n    for (const c of e.capas) {\n      x0",
     "for (const e of [...modelo.estados.values()].slice(0, 1)) {\n    for (const c of e.capas) {\n      x0"),
    ("holgura sin el balanceo", "Math.max(0, ...b.map((p) => p.amplitud_px ?? 0))", "0"),
    ("holgura sin la respiración", "y + (config.respiracion?.amplitud_px ?? 0)", "y"),
    ("la pose no suma el balanceo", "const dx = m.x + b.x;", "const dx = m.x;"),
    ("la pose no suma la respiración", "const dy = m.y + r + b.y;", "const dy = m.y + b.y;"),
    ("la pose dibuja en otro sitio", "cx: c.centro[0] + dx", "cx: c.centro[0]"),
    ("la pose sin balanceo cuando no hay canto", "canto ? balanceo(", "true ? balanceo("),
    # ── memoria de imágenes ──
    ("la caché libera lo fijado", "!this.fijadas.has(k) && (!viejo", "(!viejo"),
    ("la caché libera lo más nuevo", "it.uso < viejo[1].uso", "it.uso > viejo[1].uso"),
    ("la caché no cuenta el uso al obtener", "it.uso = ++this.n;\n    return it.imagen;", "return it.imagen;"),
    ("la caché no recorta", "while (this.usado > this.presupuesto)", "while (false)"),
    ("la caché no avisa que se pasó", "this.excedido = true;", ""),
    ("la caché no suelta al liberar", "this.liberar(viejo[1].imagen);", ""),
    ("la caché no descuenta lo liberado", "this.usado -= viejo[1].costo;", ""),
    ("la caché carga dos veces lo mismo", "if (!this.pendientes.has(clave)) {", "if (true) {"),
    ("la caché no vacía", "this.items.clear();\n    this.usado = 0;", "this.usado = 0;"),
]


def _una_vez(texto: str, antes: str, nombre: str) -> None:
    veces = texto.count(antes)
    assert veces == 1, f"«{nombre}»: el texto a romper aparece {veces} veces (tiene que ser 1): actualiza la mutación\n  {antes!r}"


@pytest.mark.mutacion
@pytest.mark.parametrize("nombre, antes, despues", MOTOR, ids=[m[0] for m in MOTOR])
def test_el_motor_roto_a_proposito_lo_atrapan_las_pruebas_de_node(tmp_path, nombre, antes, despues):
    original = (WEB / "motor.js").read_text(encoding="utf-8")
    _una_vez(original, antes, nombre)
    roto = tmp_path / "motor.js"
    roto.write_text(original.replace(antes, despues, 1), encoding="utf-8")
    r = _correr_node(roto)
    assert r.returncode != 0, f"SOBREVIVIÓ: «{nombre}». Las pruebas del motor no notan esta regla rota."


# ── la página, en Chromium ────────────────────────────────────────────────────────────
# (nombre, archivo, antes, después, prueba del navegador que lo tiene que atrapar)
NAVEGADOR = "pruebas/test_avatar_navegador.py"
CANTA = "test_canta_con_letra_caras_boca_y_balanceo_y_cierra_con_la_cara_feliz"
ENVOLVENTE = "test_la_boca_sigue_la_envolvente_de_la_cocina_con_el_reloj_de_la_mezcla_sin_tocar_la_guia"
PAGINA = [
    ("la guía queda conectada a la salida", "avatar.js",
     "this.audioRoles.add(rol);", "this.audioRoles.add(rol); if (rol === 'mezcla') this.audioRoles.add('guia');", CANTA),
    ("el SHA-256 de la mezcla no se verifica", "avatar.js",
     "if (real !== sha256) throw", "if (false) throw", "test_una_cancion_que_no_es_la_entregada_no_suena"),
    ("el SHA-256 de la voz no se verifica", "avatar.js",
     "if (real !== sha256) throw", "if (false) throw", "test_una_voz_con_otro_sha_no_suena"),
    ("el plan inválido se canta igual", "avatar.js",
     "if (problemas.length) throw", "if (false) throw", "test_una_cancion_que_no_es_la_entregada_no_suena"),
    ("una canción vuelve a empezar", "avatar.js",
     "if (this.cantadas.has(clave) || this.canto?.clave === clave) return;", "if (this.canto?.clave === clave) return;",
     "test_una_cancion_nunca_vuelve_a_empezar"),
    ("el audio bloqueado se finge como sonando", "avatar.js",
     "if (!(await this.audioListo())) throw", "if (false) throw", "test_si_chromium_no_deja_sonar_no_se_finge_que_canta"),
    ("la boca ignora el adelanto de la guía", "avatar.js",
     "const adelanto = c.plan.boca_por === \"guia\" ? (c.plan.guia_adelanto_ms ?? 0) : (c.plan.boca_adelanto_ms ?? 0);", "const adelanto = 0;", CANTA),
    ("la boca adelanta la guía hacia el lado contrario", "avatar.js",
     "const adelanto = c.plan.boca_por === \"guia\" ? (c.plan.guia_adelanto_ms ?? 0) :", "const adelanto = c.plan.boca_por === \"guia\" ? -(c.plan.guia_adelanto_ms ?? 0) :", CANTA),
    ("la boca sin envolvente usa el adelanto de la guía aunque no haya guía", "avatar.js",
     "const adelanto = c.plan.boca_por === \"guia\" ?", "const adelanto = true ?", "test_sin_envolvente_ni_guia_la_boca_sigue_la_mezcla_sin_adelanto"),
    ("la boca de la guía nunca se mueve con la canción", "avatar.js",
     "} else if (cantando) {", "} else if (false) {", CANTA),
    ("la envolvente se lee con el adelanto de la guía", "avatar.js",
     "cursor + (c.plan.boca_adelanto_ms ?? 0));\n      c.nivelBoca", "cursor + (c.plan.guia_adelanto_ms ?? 0));\n      c.nivelBoca", ENVOLVENTE),
    ("la envolvente ignora el ajuste fino", "avatar.js",
     "cursor + (c.plan.boca_adelanto_ms ?? 0));\n      c.nivelBoca", "cursor);\n      c.nivelBoca", ENVOLVENTE),
    ("la boca de la envolvente no reporta su nivel", "avatar.js",
     "c.boca !== null && c.fase === \"reproduciendo\" ? c.nivelBoca : null", "null", ENVOLVENTE),
    ("la boca de la canción usa el umbral de la voz", "avatar.js",
     "const boca = envolvente ? this.bocaEnvolvente : this.bocaVoz;", "const boca = this.bocaVoz;", "test_una_voz_debil_no_abre_la_boca_y_una_normal_si"),
    ("la boca no vuelve a la de la voz al terminar", "avatar.js",
     "const boca = envolvente ? this.bocaEnvolvente : this.bocaVoz;", "const boca = this.bocaEnvolvente;", "test_la_boca_por_envolvente_vuelve_a_la_boca_de_la_voz_al_terminar"),
    ("la envolvente se baja la guía igual", "avatar.js",
     "plan.boca_por === \"guia\" ? this.bajarAudio(plan.guia, plan.guia_sha256) : null", "this.bajarAudio(plan.guia ?? plan.mezcla, plan.guia_sha256 ?? plan.mezcla_sha256)", ENVOLVENTE),
    ("la envolvente no se decodifica y se sigue la mezcla", "avatar.js",
     "if (plan.boca_por === \"envolvente\") return", "if (false) return", ENVOLVENTE),
    ("un estado se muestra sin esperar sus imágenes", "avatar.js",
     "await this.cache.asegurar(M.rutasDe(e));", "this.cache.asegurar(M.rutasDe(e)).catch(() => {});",
     "test_una_capa_danada_se_reporta_y_el_avatar_se_queda_como_estaba"),
    ("cortar la canción no la corta", "avatar.js",
     "if (c?.fuente) { try { c.fuente.stop(); }", "if (false) { try { c.fuente.stop(); }", "test_cortar_la_cancion_deja_todo_limpio_y_no_se_retoma"),
    ("cerrar la escena no corta la mezcla", "avatar.js",
     "if (c?.fuente && c.fase === \"reproduciendo\") { try { c.fuente.stop(); }", "if (false) { try { c.fuente.stop(); }",
     "test_cerrar_el_canto_a_media_cancion_corta_el_audio"),
    ("las mezclas cantadas se quedan en memoria", "avatar.js",
     "this.soltarCargas();\n", "\n", "test_solo_se_guardan_en_memoria_la_que_suena_y_la_que_sigue"),
    ("se suelta también la mezcla que está sonando", "avatar.js",
     "if (clave !== this.canto?.clave) this.cargas.delete(clave);", "this.cargas.delete(clave);",
     "test_solo_se_guardan_en_memoria_la_que_suena_y_la_que_sigue"),
    ("al recargar se repiten las órdenes viejas", "avatar.js",
     "seq = (await json(\"/v1/ordenes\")).seq;", "seq = 0;", "test_una_pagina_recargada_no_repite_las_ordenes_viejas"),
    ("una canción terminada reporta el cursor donde iba", "avatar.js",
     "c.fase === \"terminado\" ? tope : dibujando", "dibujando", "test_una_cancion_terminada_reporta_su_cursor_en_el_final"),
    ("la cara cambia con un segundo y medio de retraso", "motor.js",
     "if (e.desde_ms <= ms) cara = e.expresion;", "if (e.desde_ms <= ms - 1500) cara = e.expresion;", CANTA),
    ("el balanceo va al doble de BPM", "motor.js",
     "const tiempo = 60000 / bal.bpm", "const tiempo = 30000 / bal.bpm", CANTA),
    ("la letra no se muestra", "motor.js",
     "if (l.inicio_ms <= ms && ms < l.fin_ms) actual = l;", "if (false) actual = l;", CANTA),
]


def _navegador_disponible() -> None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        if _exigir():
            pytest.fail("falta playwright")
        pytest.skip("falta playwright")


@pytest.mark.mutacion
@pytest.mark.parametrize("nombre, archivo, antes, despues, prueba", PAGINA, ids=[m[0] for m in PAGINA])
def test_la_pagina_rota_a_proposito_la_atrapan_las_pruebas_de_chromium(tmp_path, nombre, archivo, antes, despues, prueba):
    _navegador_disponible()
    web = tmp_path / "web"
    shutil.copytree(WEB, web)
    original = (WEB / archivo).read_text(encoding="utf-8")
    veces = original.count(antes)
    assert veces >= 1, f"«{nombre}»: el texto a romper ya no está en {archivo}: actualiza la mutación\n  {antes!r}"
    (web / archivo).write_text(original.replace(antes, despues), encoding="utf-8")   # todas las apariciones
    r = subprocess.run([sys.executable, "-m", "pytest", NAVEGADOR, "-k", prueba, "-x", "-q", "-rf", "--no-header", "-p", "no:cacheprovider"],
                       capture_output=True, text=True, timeout=300, cwd=RAIZ, env={**os.environ, "VTSHOW_WEB": str(web)})
    assert "skipped" not in r.stdout, f"«{nombre}»: la prueba del navegador se saltó (no hay Chromium): no probó nada\n{r.stdout[-800:]}"
    assert r.returncode == 1, f"SOBREVIVIÓ: «{nombre}» (se esperaba que fallara {prueba}):\n{r.stdout[-2500:]}"
    nombres = [n.strip() for n in prueba.split(" or ")]
    assert any(f"::{n}" in r.stdout for n in nombres), f"«{nombre}»: no falló la prueba esperada ({prueba}), falló otra cosa:\n{r.stdout[-2500:]}"
