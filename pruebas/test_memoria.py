"""Memoria de streams y de fans (el importador de MEMORIA-STREAMS.md y la búsqueda), con datos FALSOS.

El archivo real vive fuera del repo y trae gente y cosas del creador: aquí solo hay un archivo inventado con
la misma forma (encabezados por stream, viñetas partidas al ancho de pantalla, bitácora técnica, notas de canon).
Lo que se prueba es lo que importa: que lo narrado de cada stream se encuentre, y que lo protegido, lo privado y lo
técnico nunca lleguen a la base ni al Cerebro.
"""
import json

import pytest

from vtshow.cli import main as cli
from vtshow.nucleo import cerebro, memoria
from vtshow.nucleo.eventos import Evento, procesar
from vtshow.reloj import MINUTO, SEGUNDO

from conftest import chat, en_vivo, nuevo_nucleo, poner_secretos

NOMBRE_REAL = "Anastasio Quirarte"          # el «nombre real del creador» de mentiras: va como término protegido


def memoria_falsa(extra: str = "") -> str:
    return f"""# Memoria de streams — Personaje y Amiga

Registro vivo (inventado para las pruebas).

---

## Canon vigente — notas

- **2026-11-26 · APRENDEN EN VIVO (orden de {NOMBRE_REAL}):** esto ya vive en la Biblia y no se importa.

## Personaje — canal_falso

### 2026-01-15 · Stream de ejemplo A (uno inventado para la prueba)
- **Formato:** prueba técnica en vivo. {NOMBRE_REAL} escribió desde su cuenta personal y desde la del canal.
- **Lo que se intentó y salió bien:**
  - Rosalba preguntó por el pastel de elote y Personaje contestó que el pastel de
    elote era su postre favorito de la infancia; todos se rieron mucho en el chat.
  - Toño77 pidió una canción de Los Ángeles Azules y Personaje la cantó completa,
    con la letra en pantalla, y el chat aplaudió.
- **Qué FALLÓ:**
  - La cámara se congeló a los diez minutos y hubo que reiniciar el programa.

### 2026-11-27 · Stream #2: la noche de las adivinanzas
- Mari_Chan ganó el concurso de adivinanzas con la respuesta «el eco» y Personaje le prometió
  un saludo especial en el siguiente stream.
- Un fan escribió por DM que su abuela estaba enferma; eso es privado y no se comenta.
- Revisen https://ejemplo.com/privado/ruta y escriban a alguien@correo.com para más.
- Personaje contó su teoría de que los robots sueñan con ovejas eléctricas y el chat se dividió.

### 2026-12-03 · Stream #3
- Rosalba regresó y trajo una receta de tamales de rajas; Personaje dijo que quería probarlos algún día.

## Amiga — canal_amiga

### (Aún no hay streams aquí)

## 2026-01-15 (tarde) — Ducking sonidero y rampas de volumen
- Bitácora técnica: el script de volumen usa un WebSocket y reinicia el reproductor.

```
# esto no es un encabezado
## ni esto
```
{extra}"""


@pytest.fixture
def con_protegido(datos, personajes_dir, reloj):
    poner_secretos(datos, "pixela", {"terminos_protegidos": [NOMBRE_REAL, "Anastasio"]})
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    return n.personaje("pixela")


def textos(p) -> list[str]:
    return [f["texto"] for f in p.db.todos("SELECT texto FROM memoria_fragmentos ORDER BY id")]


# ── leer el archivo ───────────────────────────────────────────────

def test_cada_encabezado_se_clasifica_como_stream_bitacora_o_canon():
    por_tipo = {}
    for s in memoria.secciones(memoria_falsa()):
        por_tipo.setdefault(s.tipo, []).append(s)
    assert [s.fecha for s in por_tipo["stream"]] == ["2026-01-15", "2026-11-27", "2026-12-03"]
    assert por_tipo["stream"][0].titulo.startswith("Stream de ejemplo A")
    assert [s.fecha for s in por_tipo["bitacora"]] == ["2026-01-15"]
    assert {s.titulo for s in por_tipo["canon"]} == {"Canon vigente — notas"}, "los índices vacíos no son secciones"


def test_un_encabezado_dentro_de_un_bloque_de_codigo_no_corta_nada():
    assert all("esto no es un encabezado" not in s.titulo for s in memoria.secciones(memoria_falsa()))
    bitacora = next(s for s in memoria.secciones(memoria_falsa()) if s.tipo == "bitacora")
    assert "esto no es un encabezado" in bitacora.texto


def test_los_fragmentos_respetan_el_largo_y_no_pierden_palabras():
    sec = next(s for s in memoria.secciones(memoria_falsa()) if s.fecha == "2026-01-15" and s.tipo == "stream")
    trozos = memoria.fragmentos_de(sec, 220)
    assert len(trozos) > 2 and all(len(t) <= 220 for t in trozos)
    palabras = lambda t: set(t.replace("*", "").split())     # noqa: E731
    assert palabras(sec.texto) <= set().union(*(palabras(t) for t in trozos))


def test_un_parrafo_sin_puntos_se_corta_en_una_palabra_nunca_a_la_mitad():
    sec = memoria.Seccion("stream", "2026-01-01", "x", "palabra " * 400)
    trozos = memoria.fragmentos_de(sec, 300)
    assert all(len(t) <= 300 and not t.startswith("alabra") and t.endswith("palabra") for t in trozos)


# ── importar ──────────────────────────────────────────────────────

def test_solo_se_importa_lo_narrado_de_cada_stream(p):
    r = memoria.importar(p, memoria_falsa(), fuente="MEMORIA-FALSA.md")
    assert r["secciones"]["stream"] == 3 and r["secciones"]["bitacora"] == 1 and r["secciones"]["canon"] == 1
    tipos = {f["tipo"] for f in p.db.todos("SELECT tipo FROM memoria_fragmentos")}
    assert tipos == {"stream"}
    todo = " ".join(textos(p))
    assert "ovejas eléctricas" in todo and "tamales" in todo
    assert "WebSocket" not in todo, "la bitácora técnica es cómo funciona por dentro: no se importa"
    assert "no se importa" not in todo, "el canon ya vive en la Biblia"


def test_revisar_cuenta_pero_no_guarda_nada(p):
    r = memoria.importar(p, memoria_falsa(), fuente="MEMORIA-FALSA.md", guardar=False)
    assert r["guardados"] > 0
    assert memoria.total(p) == 0
    assert p.db.valor("SELECT COUNT(*) FROM memoria_importaciones") == 0


def test_importar_dos_veces_el_mismo_archivo_no_cambia_nada(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    antes = textos(p)
    r = memoria.importar(p, memoria_falsa(), fuente="M.md")
    assert r["guardados"] == 0 and r["ya_estaban"] == len(antes) and r["borrados"] == 0
    assert textos(p) == antes


def test_al_reimportar_lo_que_cambio_reemplaza_a_lo_viejo_tambien_en_la_busqueda(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    assert memoria._buscar(p, '"tamales"', 5)
    r = memoria.importar(p, memoria_falsa().replace("tamales de rajas", "pozole rojo"), fuente="M.md")
    assert r["borrados"] >= 1 and r["guardados"] >= 1
    assert not memoria._buscar(p, '"tamales"', 5), "el fragmento viejo no debe seguir saliendo"
    assert memoria._buscar(p, '"pozole"', 5)


def test_el_resumen_de_la_importacion_nunca_trae_texto_de_la_memoria(p):
    r = memoria.importar(p, memoria_falsa(), fuente="M.md")
    volcado = json.dumps(r, ensure_ascii=False) + p.db.valor("SELECT resumen FROM memoria_importaciones")
    assert "Rosalba" not in volcado and "pastel" not in volcado


# ── privacidad ────────────────────────────────────────────────────

def test_el_nombre_real_nunca_llega_a_la_base_con_ninguna_variante(con_protegido):
    p = con_protegido
    sucio = memoria_falsa().replace("Toño77 pidió", "anastasio quirarte y ANASTASIO pidieron, también ÁNASTASIO,")
    r = memoria.importar(p, sucio, fuente="M.md")
    volcado = json.dumps([dict(f) for f in p.db.todos("SELECT * FROM memoria_fragmentos")], ensure_ascii=False)
    volcado += json.dumps([dict(f) for f in p.db.todos("SELECT * FROM memoria_fts_data")], default=str)
    assert "quirarte" not in volcado.lower() and "anastasio" not in volcado.lower()
    assert "el manager" in volcado and r["con_termino_protegido_cambiado"] >= 1


def test_un_fragmento_con_dm_o_claves_se_descarta_entero(p):
    r = memoria.importar(p, memoria_falsa(extra=""), fuente="M.md")
    assert r["descartados"]["excluido"] >= 1
    assert "abuela" not in " ".join(textos(p)), "lo que llegó por DM es privado y no se recuerda"
    sucio = memoria_falsa().replace("Rosalba regresó", "la contraseña de Rosalba es azul; regresó")
    memoria.importar(p, sucio, fuente="M2.md")
    assert "contraseña" not in " ".join(textos(p))


def test_links_y_correos_se_quitan_y_un_telefono_descarta_el_fragmento(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    todo = " ".join(textos(p))
    assert "ejemplo.com" not in todo and "correo.com" not in todo
    con_tel = memoria_falsa().replace("tamales de rajas", "tamales; su teléfono es 55 1234 5678")
    r = memoria.importar(p, con_tel, fuente="M3.md")
    assert r["descartados"].get("filtro:dato_personal", 0) >= 1
    assert "1234" not in " ".join(textos(p))


def test_un_termino_interno_que_el_filtro_bloquearia_descarta_el_fragmento(p):
    r = memoria.importar(p, memoria_falsa().replace("tamales de rajas", "Meta Muse manda todo"), fuente="M.md")
    assert r["descartados"].get("filtro:termino_interno", 0) >= 1 or r["descartados"].get("filtro:restriccion", 0) >= 1 \
        or "Meta Muse" not in " ".join(textos(p))
    assert "Meta Muse" not in " ".join(textos(p))


def test_el_archivo_original_no_se_guarda_ni_se_copia_a_ningun_lado(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    guardado = p.db.valor("SELECT resumen FROM memoria_importaciones")
    assert "Rosalba" not in guardado
    columnas = [r["name"] for r in p.db.todos("PRAGMA table_info(memoria_importaciones)")]
    assert columnas == ["id", "fuente", "sha256", "importado_en", "resumen"]


def test_un_fragmento_guardado_no_se_edita(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    with pytest.raises(Exception, match="no se edita"):
        p.db.ejecutar("UPDATE memoria_fragmentos SET texto = 'otra cosa' WHERE id = 1")


# ── consultar ─────────────────────────────────────────────────────

def hola(p, usuario, texto):
    return chat(p, usuario, texto)["interaccion_id"]


def msg(id_, nombre, texto, **kw):
    return {"id": id_, "nombre": nombre, "texto": texto, **kw}


def test_una_pregunta_que_huele_a_recuerdo_trae_el_fragmento_que_coincide(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    r = memoria.recuerdos_para(p, [msg(1, "Visitante", "¿te acuerdas del pastel de elote del primer stream?")])
    assert r and r[0]["motivo"] == "recuerdo" and "elote" in r[0]["texto"] and r[0]["fecha"] == "2026-01-15"
    assert r[0]["para"] == [1]


def test_sin_pregunta_de_recuerdo_ni_nombre_conocido_no_trae_nada(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    assert memoria.recuerdos_para(p, [msg(1, "Visitante", "el pastel de elote está rico")]) == []
    assert memoria.recuerdos_para(p, [msg(1, "Visitante", "¿te acuerdas de algo?")]) == [], \
        "un recuerdo sin palabras que coincidan no inventa nada"


def test_si_el_nombre_de_quien_escribe_esta_en_la_memoria_llega_lo_que_paso_con_esa_persona(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    r = memoria.recuerdos_para(p, [msg(7, "Mari_Chan", "hola a todos")])
    assert r and r[0]["motivo"] == "persona" and "adivinanzas" in r[0]["texto"] and r[0]["para"] == [7]
    assert memoria.recuerdos_para(p, [msg(8, "Fulano99", "hola a todos")]) == []


def test_las_busquedas_ignoran_acentos_y_mayusculas(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    r = memoria.recuerdos_para(p, [msg(1, "X", "TE ACUERDAS de los TAMALES de rajas?")])
    assert r and "tamales" in r[0]["texto"]
    r = memoria.recuerdos_para(p, [msg(2, "ROSALBA", "hola")])
    assert r and r[0]["motivo"] == "persona"


@pytest.mark.parametrize("nombre", ['"', "NEAR(", "a*", "x OR y", "'; DROP TABLE memoria_fragmentos;--", "😀😀😀😀",
                                    "AND", "()()", "\\", "ñññññ"])
def test_nombres_raros_no_rompen_la_busqueda_ni_se_cuelan_como_consulta(p, nombre):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    memoria.recuerdos_para(p, [msg(1, nombre, f"te acuerdas de {nombre} del stream?")])
    assert memoria.total(p) > 0


def test_un_mensaje_serio_o_un_emote_no_disparan_recuerdos(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    assert memoria.recuerdos_para(p, [msg(1, "Rosalba", "te acuerdas de los tamales", ambiente="serio")]) == []
    assert memoria.recuerdos_para(p, [msg(1, "Rosalba", "te acuerdas de los tamales", es_emote=True)]) == []


def test_el_tope_de_recuerdos_y_de_caracteres_se_cumple(p):
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    cfg = p.paquete.cerebro.memoria
    r = memoria.recuerdos_para(p, [msg(i, n, "te acuerdas de Personaje, el chat, la canción, adivinanzas y Rosalba?")
                                   for i, n in enumerate(["Rosalba", "Mari_Chan", "Toño77"], start=1)])
    assert 1 <= len(r) <= cfg.k and sum(len(x["texto"]) for x in r) <= cfg.largo_total
    assert all(len(x["texto"]) <= cfg.largo_fragmento for x in r)


def test_con_la_memoria_apagada_o_vacia_no_llega_nada(p):
    assert memoria.recuerdos_para(p, [msg(1, "Rosalba", "te acuerdas de los tamales")]) == []
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    p.paquete.cerebro.memoria.activa = False
    assert memoria.recuerdos_para(p, [msg(1, "Rosalba", "te acuerdas de los tamales")]) == []


def test_el_contexto_del_cerebro_trae_los_recuerdos_de_los_mensajes_que_ve(p, reloj):
    en_vivo(p, reloj)
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    mid = hola(p, "Visitante", "¿te acuerdas de los tamales de rajas de Rosalba?")
    ctx = cerebro.contexto(p)
    assert [r["motivo"] for r in ctx["recuerdos"]] == ["recuerdo"] and ctx["recuerdos"][0]["para"] == [mid]
    assert "recuerdos" in ctx["reglas"] and "nunca digas que existe" in ctx["reglas"]


def test_un_dm_nunca_llega_a_la_memoria_ni_al_contexto(p, reloj):
    en_vivo(p, reloj)
    memoria.importar(p, memoria_falsa(), fuente="M.md")
    ident, _ = p.comunidad.identidad("instagram", "ig-1", "Visitante")
    p.comunidad.registrar_interaccion(identidad_id=ident, red="instagram", mensaje_id="dm-1", tipo="dm",
                                      texto="te acuerdas del secreto CANARIO-777 de los tamales?", registrada_por="muse")
    ctx = cerebro.contexto(p)
    assert "CANARIO-777" not in json.dumps(ctx, ensure_ascii=False) and ctx["recuerdos"] == []


# ── la línea de comandos ──────────────────────────────────────────

def test_el_comando_importa_desde_un_archivo_de_fuera_del_repo(datos, personajes_dir, tmp_path, capsys):
    archivo = tmp_path / "fuera-del-repo" / "MEMORIA-STREAMS.md"
    archivo.parent.mkdir()
    archivo.write_text(memoria_falsa(), encoding="utf-8")
    base = ["--datos", str(datos), "--personajes", str(personajes_dir)]
    assert cli([*base, "personaje", "alta", "pixela"]) == 0
    assert cli([*base, "memoria", "importar", str(archivo), "--personaje", "pixela", "--revisar"]) == 0
    salida = capsys.readouterr().out
    assert "no se guardó nada" in salida and "Rosalba" not in salida
    assert cli([*base, "memoria", "importar", str(archivo), "--personaje", "pixela"]) == 0
    salida = capsys.readouterr().out
    assert "Importado" in salida and "fuera del repo" in salida and "Rosalba" not in salida and "tamales" not in salida
    assert cli([*base, "memoria", "importar", str(tmp_path / "no-existe.md"), "--personaje", "pixela"]) == 2


def test_un_archivo_grande_como_el_real_se_importa_rapido_y_en_trozos_chicos(p):
    lineas = ["## Personaje — canal", ""]
    for d in range(1, 40):
        lineas += [f"### 2026-11-{d % 28 + 1:02d} · Stream número {d}", "- **Qué pasó:**"]
        for k in range(30):
            lineas += [f"  - Rosalba{k % 5} comentó sobre el tema número {d}-{k} y Personaje respondió con mucha",
                       "    calma mientras el chat se reía de la anécdota de las gallinas voladoras y los tamales."]
    r = memoria.importar(p, "\n".join(lineas), fuente="GRANDE.md")
    assert r["guardados"] > 100
    assert max(len(t) for t in textos(p)) <= p.paquete.cerebro.memoria.largo_fragmento
