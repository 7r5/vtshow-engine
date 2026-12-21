"""La octava del BPM: el medido se confirma contra la envolvente de la voz, o se entrega dudoso.

Los datos de #56 (8 canciones con BPM publicado): el estimador de la cocina NO sale siempre al
doble — 4 correctos, 1 cercano, 1 error confirmado a la mitad (midió 63, lo publicado es 127) y
2 con la octava dudosa hasta en las fuentes. Pliegue automático siempre, entonces, rompería las
canciones buenas; no hacer nada deja el error de octava en el balanceo del avatar (que va al BPM).

La regla (#57), en orden:
1. Se reestima el tempo desde la envolvente que la cocina ya mide (los intervalos entre inicios
   de voz de la guía, plegados al rango de periodos de 40–250 BPM) y se mira a qué octava apoya.
2. Si apoya la octava medida, el BPM queda como está: seguro.
3. Si apoya la otra octava (la mitad o el doble del medido) con claridad, se corrige a esa SOLO
   si el medido está fuera del rango conservador [70, 140] y la corrección cae dentro de él.
   La envolvente tiene la misma ambigüedad de octava que el estimador: sus inicios siguen el
   canto, no el pulso (una voz en blancas «apoya» la mitad y una en corcheas, el doble), así que
   corregir un medido que ya está en [70, 140] rompía BPM buenos (86→43, 100→200). Si el medido
   ya cae en ese rango, se queda aunque la envolvente apunte a otra octava, y va dudoso.
4. Si no hay confirmación (sin envolvente, señal débil, o la reestimación no apoya ninguna
   octava): «BPM dudoso» — la canción se entrega igual, con aviso SIEMPRE que no sea seguro,
   y el balanceo usa el valor conservador: el medido plegado al rango típico [70, 140]. Si el
   medido ya cae en ese rango, el valor conservador ES el medido, pero el aviso va igual.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..nucleo import boca as _boca

BPM_MIN, BPM_MAX = 40.0, 250.0        # el rango que acepta la base (adaptador.BPM_MIN/MAX)
CONSERVADOR_MIN, CONSERVADOR_MAX = 70.0, 140.0
TOLERANCIA_REL = 0.06                 # dos tempos «iguales» si difieren menos de esto
CLARIDAD_MIN = 0.5                    # fracción mínima de intervalos que apoyan el periodo estimado
SUBIDA_MIN = 16                       # subida de nivel (de 255) que cuenta como un inicio de voz
REFRACTARIO_MS = 100                  # dos inicios a menos de esto son el mismo ataque (la subida
                                      # de un pulso tarda varios pasos); el tiempo más rápido son 240 ms
INTERVALOS_MIN = 4                    # menos intervalos apoyando que esto no son una señal de tempo


@dataclass
class Evaluacion:
    bpm: float                        # el que se entrega (el del balanceo)
    dudoso: bool = False              # nadie confirmó la octava
    corregido: bool = False           # la envolvente apoyó la otra octava y se aplicó
    aviso: str | None = None          # lo que el manager tiene que saber, si algo


def plegar(bpm: float) -> float:
    """El valor conservador: el mismo tempo en la octava que cae en [70, 140]."""
    while bpm > CONSERVADOR_MAX:
        bpm /= 2
    while bpm < CONSERVADOR_MIN:
        bpm *= 2
    return bpm


def _plegar_periodo(periodo_ms: float) -> float:
    """El mismo periodo en la octava que cae en el rango de 40–250 BPM."""
    while periodo_ms > 60_000 / BPM_MIN:
        periodo_ms /= 2
    while periodo_ms < 60_000 / BPM_MAX:
        periodo_ms *= 2
    return periodo_ms


def estimar(niveles: bytes, paso_ms: int) -> tuple[float, float] | None:
    """(bpm, claridad 0–1) desde los intervalos entre inicios de la envolvente, o None.

    Cada intervalo entre dos inicios de voz se pliega solo al rango amplio de periodos
    de 40–250 BPM (240–1500 ms, más de dos octavas): NO se pliega a una sola octava. Un
    intervalo de dos tiempos que cae dentro de ese rango NO se pliega al tiempo: a 86 BPM,
    1395 ms se quedan en 1395 ms y apoyan el tempo a la mitad (43), no el del tiempo. Una
    voz que mezcla negras y blancas, por tanto, baja la claridad (o no da señal) en vez de
    apoyar un solo tempo. Es la limitación conocida del estimador, y por ella `evaluar`
    solo acepta la otra octava bajo la guarda de la regla 3.
    El tempo es la mediana de los intervalos plegados y la claridad, la fracción de
    intervalos que caen cerca de esa mediana: un tren de pulsos perfecto da 1.
    """
    if paso_ms <= 0 or len(niveles) < 8:
        return None
    inicios: list[int] = []
    for i in range(len(niveles)):
        if niveles[i] - (niveles[i - 1] if i else 0) >= SUBIDA_MIN and \
                (not inicios or (i - inicios[-1]) * paso_ms >= REFRACTARIO_MS):
            inicios.append(i)
    if len(inicios) < INTERVALOS_MIN + 1:
        return None
    periodos = sorted(_plegar_periodo((b - a) * paso_ms) for a, b in zip(inicios, inicios[1:]))
    mediana = periodos[len(periodos) // 2] if len(periodos) % 2 else \
        (periodos[len(periodos) // 2 - 1] + periodos[len(periodos) // 2]) / 2
    apoyan = sum(1 for p in periodos if _cerca(p, mediana))
    if apoyan < INTERVALOS_MIN:
        return None
    return 60_000 / mediana, apoyan / len(periodos)


def _cerca(a: float, b: float) -> bool:
    return abs(a - b) <= TOLERANCIA_REL * max(a, b)


def _en_rango_conservador(bpm: float) -> bool:
    return CONSERVADOR_MIN <= bpm <= CONSERVADOR_MAX


def _correccion_permitida(bpm_medido: float, candidato: float) -> bool:
    """La otra octava solo se acepta si el medido está fuera de [70, 140] y ella cae dentro.

    La envolvente de la voz se equivoca de octava igual que el estimador (blancas a la
    mitad, corcheas al doble), así que «corregir» un medido que ya está en el rango
    conservador rompía BPM buenos: 86→43, 120→60, 100→200, 110→220.
    """
    return not _en_rango_conservador(bpm_medido) and _en_rango_conservador(candidato)


def evaluar(bpm_medido: float, envolvente: dict | None) -> Evaluacion:
    """El BPM que se entrega para una canción cuyo estimador dijo `bpm_medido`."""
    candidatos = [bpm_medido]
    if bpm_medido / 2 >= BPM_MIN:
        candidatos.append(bpm_medido / 2)
    if bpm_medido * 2 <= BPM_MAX:
        candidatos.append(bpm_medido * 2)
    est = None
    if envolvente is not None:
        try:
            est = estimar(_boca.decodificar(envolvente), envolvente["paso_ms"])
        except Exception:
            est = None
    if est is not None and est[1] >= CLARIDAD_MIN:
        reestimado = est[0]
        apoyado = next((c for c in candidatos if _cerca(c, reestimado)), None)
        if apoyado is not None and _cerca(apoyado, bpm_medido):
            return Evaluacion(bpm_medido)
        if apoyado is not None and _correccion_permitida(bpm_medido, apoyado):
            return Evaluacion(apoyado, corregido=True,
                              aviso=f"BPM corregido de {bpm_medido:g} a {apoyado:g}: la envolvente de la voz "
                                    f"apoya esa octava (reestimada en {reestimado:.0f})")
        if apoyado is not None:
            return Evaluacion(bpm_medido, dudoso=True,
                              aviso=f"BPM dudoso: la cocina midió {bpm_medido:g} y la envolvente apunta a "
                                    f"{reestimado:.0f} (su octava {apoyado:g}), pero la otra octava solo se "
                                    f"acepta con el medido fuera de {CONSERVADOR_MIN:g}–{CONSERVADOR_MAX:g} y la "
                                    f"corrección dentro; el balanceo usa el medido {bpm_medido:g}")
        conservador = plegar(bpm_medido)
        return Evaluacion(conservador, dudoso=True,
                          aviso=f"BPM dudoso: la cocina midió {bpm_medido:g} y la envolvente apunta a "
                                f"{reestimado:.0f}, que no es su octava; el balanceo usa {conservador:g}")
    conservador = plegar(bpm_medido)
    if conservador != bpm_medido:
        return Evaluacion(conservador, dudoso=True,
                          aviso=f"BPM dudoso: la cocina midió {bpm_medido:g} y la envolvente no confirma su "
                                f"octava; el balanceo usa el valor conservador {conservador:g}")
    return Evaluacion(bpm_medido, dudoso=True,
                      aviso=f"BPM dudoso: la cocina midió {bpm_medido:g} y la envolvente no confirma su "
                            f"octava; el balanceo usa el medido, que ya cae en el rango conservador "
                            f"{CONSERVADOR_MIN:g}–{CONSERVADOR_MAX:g}")
