"""pod.yml corre en cada PR: ningún archivo que el pod lee puede quedarse sin dispararlo.

pod.yml ya no trae filtro de rutas (decisión del manager, #132: la protección de main exige sus checks en todo PR
y un check que nunca reporta bloquea el merge). Sin filtro, todo cambio dispara el workflow y la exigencia se
cumple sola; esta prueba lo verifica igual que antes — calcula lo que el pod y sus pruebas leen de verdad
(imports, también los de dentro de funciones) y exige que un cambio en cada archivo dispare pod.yml — y vigila
que el filtro no vuelva a aparecer.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
POD_YML = RAIZ / ".github" / "workflows" / "pod.yml"


def _regex(glob: str) -> str:
    """Glob de los filtros de GitHub: `**` cualquier cosa (con `/`), `*` y `?` sin cruzar un `/`."""
    salida, i = "", 0
    while i < len(glob):
        if glob.startswith("**", i):
            salida, i = salida + ".*", i + 2
        elif glob[i] == "*":
            salida, i = salida + "[^/]*", i + 1
        elif glob[i] == "?":
            salida, i = salida + "[^/]", i + 1
        else:
            salida, i = salida + re.escape(glob[i]), i + 1
    return salida


def corre(paths: list[str], archivo: str) -> bool:
    """¿Un PR que solo cambia `archivo` dispara el workflow? Lo último que coincide manda; `!` quita."""
    corre_ya = False
    for patron in paths:
        if re.fullmatch(_regex(patron.removeprefix("!")), archivo):
            corre_ya = not patron.startswith("!")
    return corre_ya


def _paths_de_pod_yml() -> list[str]:
    flujo = yaml.safe_load(POD_YML.read_text("utf-8"))
    # Sin «paths» el workflow corre con cualquier archivo: equivale a ["**"]. Sin filtro, «pull_request:» queda vacío
    # y YAML lo lee como None, no como un diccionario.
    pull_request = flujo.get("on", flujo.get(True))["pull_request"] or {}
    return pull_request.get("paths", ["**"])


def _modulo_a_archivo(modulo: str, carpetas: tuple[Path, ...]) -> Path | None:
    for base in carpetas:
        for candidato in (base / (modulo.replace(".", "/") + ".py"), base / modulo.replace(".", "/") / "__init__.py"):
            if candidato.is_file():
                return candidato
    return None


def _imports(archivo: Path, solo_nivel_modulo: bool = False) -> set[str]:
    arbol = ast.parse(archivo.read_text("utf-8"))
    nodos = arbol.body if solo_nivel_modulo else list(ast.walk(arbol))
    paquete = archivo.relative_to(RAIZ).with_suffix("").parts[:-1]      # el paquete que contiene al archivo (también en __init__)
    nombres: set[str] = set()
    for n in nodos:
        if isinstance(n, ast.Import):
            nombres.update(a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                partes = list(paquete[: len(paquete) - (n.level - 1)])
                base = ".".join(partes + ([n.module] if n.module else []))
            nombres.add(base)
            nombres.update(f"{base}.{a.name}" for a in n.names)
    return nombres


def _lo_que_lee(iniciales: list[Path]) -> set[str]:
    """Rutas (relativas a la raíz) de los .py del repo que `iniciales` importan, directa o indirectamente."""
    carpetas = (RAIZ, RAIZ / "pruebas")
    vistos: set[Path] = set()
    pendientes = list(iniciales)
    while pendientes:
        archivo = pendientes.pop()
        if archivo in vistos:
            continue
        vistos.add(archivo)
        # El CLI importa cada subcomando al usarlo: de vtshow.cli solo cuenta lo que importa al cargarse.
        for nombre in _imports(archivo, solo_nivel_modulo=archivo == RAIZ / "vtshow" / "cli.py"):
            partes = nombre.split(".")
            for i in range(1, len(partes) + 1):
                destino = _modulo_a_archivo(".".join(partes[:i]), carpetas)
                if destino is not None and (partes[0] == "vtshow" or destino.parent == RAIZ / "pruebas"):
                    pendientes.append(destino)
    return {a.relative_to(RAIZ).as_posix() for a in vistos}


def test_el_glob_de_github_se_lee_como_github():
    paths = ["**", "!docs/**", "!*.md", "pruebas/test_pod_*.py"]
    assert corre(paths, "vtshow/pod/config.py")
    assert not corre(paths, "docs/pod-pc.md")
    assert not corre(paths, "README.md")
    assert corre(paths, "personajes/pixela/LEEME.md"), "`*.md` no cruza carpetas: un .md de personajes/ sí dispara"
    assert corre(["**", "!pruebas/**", "pruebas/test_pod_*.py"], "pruebas/test_pod_e2e.py"), "lo último que coincide manda"
    assert not corre(["**", "!pruebas/**", "pruebas/test_pod_*.py"], "pruebas/test_otra.py")


def test_el_filtro_de_pod_yml_dispara_con_todo_lo_que_el_pod_lee():
    paths = _paths_de_pod_yml()
    iniciales = [*(RAIZ / "vtshow" / "pod").rglob("*.py"), *(RAIZ / "vtshow" / "escenas").rglob("*.py"),
                 *RAIZ.joinpath("pruebas").glob("test_pod_*.py"), RAIZ / "pruebas" / "pod_comun.py",
                 RAIZ / "pruebas" / "conftest.py", RAIZ / "despliegue" / "pod" / "ci_escenas.py",
                 RAIZ / "despliegue" / "pod" / "ci_verificar.py"]
    # escenas_mundo.mundo_del_pod copia personajes/ entero: lo que ahí cambie lo ve el CI del pod.
    leidos = _lo_que_lee([a for a in iniciales if a.is_file()]) | {
        p.relative_to(RAIZ).as_posix() for p in (RAIZ / "personajes").rglob("*") if p.is_file()}
    assert "vtshow/pod/config.py" in leidos and "pruebas/escenas_mundo.py" in leidos, "la prueba no está viendo lo que debe"
    sin_disparar = sorted(a for a in leidos if not corre(paths, a))
    assert not sin_disparar, (f"pod.yml no correría para un PR que solo cambie esto ({len(sin_disparar)} archivos) y el pod lo "
                              f"lee; quítalo de la lista de excluidos o agrégalo al final: {sin_disparar[:12]}")


def test_el_pod_corre_con_lo_que_lo_construye_o_lo_configura():
    paths = _paths_de_pod_yml()
    for archivo in ("pyproject.toml", "despliegue/pod/Dockerfile", "despliegue/pod/compose.yaml", ".github/workflows/pod.yml",
                    "vtshow/pod/arranque.py", "vtshow/avatar/__init__.py"):
        assert corre(paths, archivo), archivo
    # Y también con lo que antes el filtro excluía: sin filtro no hay ahorro, pero todo PR reporta los checks
    # que la protección de main exige (#132).
    for archivo in ("docs/decisiones.md", "README.md", "vtshow/cerebro/__init__.py", "vtshow/cocina/__init__.py"):
        assert corre(paths, archivo), f"{archivo}: pod.yml ya no trae filtro de rutas (#132)"
