"""Las reglas del #98 se rompen a propósito: sin conversión de dinero o sin
deduplicación, su verificación tiene que fallar (mismo patrón que
`test_ingesta_youtube_mutaciones.py`).
"""
import pytest

from vtshow.ingesta import youtube
from vtshow.ingesta.base import RegistroVistos

import test_ingesta_youtube_eventos as te

pytestmark = pytest.mark.mutacion


def detecta(parche, verificacion, *args):
    verificacion(*args)
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((Exception, pytest.fail.Exception)):
            verificacion(*args)


def test_si_el_super_chat_volviera_a_ser_chat_la_donacion_se_pierde(p, reloj, tmp_path):
    """Mutación: `superChatEvent` se convierte en `chat` → no hay alerta de dinero."""
    original = youtube.evento_desde_mensaje

    def roto(item):
        ev = original(item)
        if ev is not None and (item.get("snippet") or {}).get("type") == "superChatEvent":
            ev = {**ev, "tipo": "chat"}
        return ev

    detecta(lambda mp: mp.setattr(youtube, "evento_desde_mensaje", roto),
            te.verificar_super_chat_levanta_alerta, p, reloj, tmp_path)


def test_sin_registro_de_vistos_los_eventos_se_duplican(p, tmp_path):
    """Mutación: `registrar` dice siempre «nuevo» → la página repetida duplica eventos y conteos."""
    detecta(lambda mp: mp.setattr(RegistroVistos, "registrar", lambda self, mid: True),
            te.verificar_eventos_sin_duplicados, p, tmp_path)


def test_si_el_regalo_no_marcara_es_regalo_seria_una_sub_suelta(p, tmp_path):
    """Mutación: el regalo pierde `es_regalo`/`cantidad` → ya no es la alerta de regalo."""
    original = te.evento_desde_mensaje

    def roto(item):
        ev = original(item)
        if ev is not None and (item.get("snippet") or {}).get("type") == "membershipGiftingEvent":
            ev = {**ev, "datos": {k: v for k, v in ev["datos"].items()
                                  if k not in ("es_regalo", "cantidad")}}
        return ev

    detecta(lambda mp: mp.setattr(te, "evento_desde_mensaje", roto),
            te.verificar_regalo_una_sola_alerta, p, tmp_path)
