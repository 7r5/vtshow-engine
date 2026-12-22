"""Romper cada regla del Cerebro a propósito, para ver que su prueba lo detecta.

Una prueba que nunca ha fallado no demuestra nada. Aquí cada caso copia el repo a una carpeta temporal, cambia UNA
cosa del código (la regla rota), y corre la prueba que debería notarlo: tiene que fallar. Si no falla, esa regla
solo parecía protegida.

Es lento (cada caso arranca su propio pytest), así que no corre con el `pytest` de todos los días:

    pytest -m mutacion            # todas
    pytest -m mutacion -k presupuesto

Y se agrega una regla nueva así: una línea en MUTACIONES con el texto exacto que la cumple (debe aparecer una sola
vez), cómo se rompe, y el nombre de la prueba que debe gritar.
"""
import os
import py_compile
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from conftest import RAIZ

pytestmark = pytest.mark.mutacion

COPIAR = ["vtshow", "pruebas", "personajes", "despliegue", "pyproject.toml"]
OPENAI = "pruebas/test_cerebro_openai.py"
SERVICIOS = "pruebas/test_cerebro_servicios.py"
MEMORIA = "pruebas/test_memoria.py"
META = "pruebas/test_cerebro_meta.py"
VOZ = "pruebas/test_cerebro_voz.py"


@dataclass(frozen=True)
class Mutacion:
    id: str
    regla: str                  # la regla que se rompe, en palabras
    archivo: str
    viejo: str                  # el texto que cumple la regla (aparece una sola vez)
    nuevo: str                  # lo mismo, pero roto
    pruebas: tuple[str, ...]    # las pruebas que deben notarlo


MUTACIONES = [
    # ── presupuesto y corta-circuito: nunca gastar de más ni insistir en una caída ──
    Mutacion("presupuesto_sin_revisar", "se pregunta el presupuesto antes de cada llamada", "vtshow/cerebro/guardia.py",
             'if not estado["permitido"]:', "if False:",
             (f"{OPENAI}::test_con_el_tope_diario_alcanzado_no_se_hace_ninguna_llamada",)),
    Mutacion("tope_diario_en_el_centavo_exacto", "llegar al tope ya es no poder gastar más", "vtshow/nucleo/consumo.py",
             "if dia + estimado_microusd >= tope_dia:", "if dia + estimado_microusd > tope_dia:",
             (f"{OPENAI}::test_otro_dia_vuelve_el_tope_diario_pero_el_mensual_no_se_borra",)),
    Mutacion("sin_tope_mensual", "el tope mensual manda aunque hoy no se haya gastado", "vtshow/nucleo/consumo.py",
             "elif mes + estimado_microusd >= tope_mes:", "elif False:",
             (f"{OPENAI}::test_el_tope_mensual_manda_aunque_hoy_no_se_haya_gastado",)),
    Mutacion("sin_ritmo_por_minuto", "no más de N llamadas por minuto", "vtshow/nucleo/consumo.py",
             "elif len(ultimo_minuto) >= cfg.llamadas_por_minuto:", "elif False:",
             (f"{OPENAI}::test_el_ritmo_por_minuto_y_por_hora_frenan_aunque_sobre_presupuesto",)),
    Mutacion("sin_aviso_del_80", "el manager recibe aviso al 80 % del tope", "vtshow/nucleo/consumo.py",
             "elif gastado >= tope * cfg.alarma_en:", "elif False:",
             (f"{OPENAI}::test_el_manager_recibe_una_alarma_al_80_por_ciento_y_otra_critica_al_tope",)),
    Mutacion("sin_aviso_del_tope", "el manager recibe alarma crítica al llegar al tope", "vtshow/nucleo/consumo.py",
             "        if gastado >= tope:\n", "        if False:\n",
             (f"{OPENAI}::test_el_manager_recibe_una_alarma_al_80_por_ciento_y_otra_critica_al_tope",)),
    Mutacion("circuito_siempre_cerrado", "tras 4 fallas seguidas se deja de insistir", "vtshow/cerebro/guardia.py",
             "if not self.circuito.permite():", "if False:",
             (f"{OPENAI}::test_cuatro_fallas_seguidas_abren_el_circuito_con_alarma_y_se_deja_de_insistir",)),
    Mutacion("prompt_gigante_se_manda", "un prompt que no cabe no se manda", "vtshow/cerebro/guardia.py",
             "if entrada_est > tope:", "if False:",
             (f"{OPENAI}::test_una_redaccion_que_no_cabe_en_el_tope_de_tokens_tampoco_se_manda",)),
    Mutacion("turno_gigante_se_manda", "un turno que no cabe ni recortado no se manda", "vtshow/cerebro/trabajador.py",
             "except prompt.PromptDemasiado:", "except ZeroDivisionError:",
             (f"{OPENAI}::test_un_prompt_que_no_cabe_ni_recortado_no_se_manda_y_avisa_una_sola_vez",)),

    # ── el costo se calcula en el Núcleo y nunca se subestima ──
    Mutacion("costo_sin_redondear_arriba", "una fracción de micro-USD cuenta como entera", "vtshow/nucleo/consumo.py",
             "return math.ceil((entrada - cacheados - escritos) * precio.entrada", "return int((entrada - cacheados - escritos) * precio.entrada",
             (f"{OPENAI}::test_el_costo_nunca_se_subestima",)),
    Mutacion("cache_cobrada_dos_veces", "los tokens cacheados cuestan menos, no más", "vtshow/nucleo/consumo.py",
             "(entrada - cacheados - escritos) * precio.entrada", "entrada * precio.entrada",
             (f"{OPENAI}::test_cada_llamada_deja_su_fila_con_el_costo_que_calcula_el_nucleo",
              f"{OPENAI}::test_el_costo_nunca_se_subestima")),
    Mutacion("escritura_de_cache_como_entrada", "escribir en la caché del prompt se cobra a su precio (1.25× la entrada)",
             "vtshow/nucleo/consumo.py", "+ escritos * precio.escritura +", "+ escritos * precio.entrada +",
             (f"{OPENAI}::test_el_costo_con_escrituras_de_cache_con_los_numeros_de_la_documentacion_de_openai",
              f"{OPENAI}::test_escribir_en_la_cache_cuesta_mas_que_la_entrada_normal_y_la_cuenta_lo_sabe")),
    Mutacion("cota_sin_el_peor_caso_de_escritura", "el tope por llamada cuenta toda la entrada escrita en la caché",
             "vtshow/nucleo/consumo.py", "peor_entrada = max(precio.entrada, precio.escritura)", "peor_entrada = precio.entrada",
             (f"{OPENAI}::test_el_costo_nunca_se_subestima",)),
    Mutacion("cliente_ignora_los_escritos", "los tokens escritos en la caché se leen de cache_write_tokens",
             "vtshow/cerebro/cliente_openai.py", 'escritos=int(detalle.get("cache_write_tokens") or 0),', "escritos=0,",
             (f"{OPENAI}::test_el_cliente_lee_los_escritos_con_la_forma_de_la_api_real",
              f"{OPENAI}::test_escribir_en_la_cache_cuesta_mas_que_la_entrada_normal_y_la_cuenta_lo_sabe")),
    Mutacion("escritos_no_van_al_libro", "el libro del gasto lleva los tokens escritos y su costo",
             "vtshow/cerebro/guardia.py", "cacheados=r.cacheados, escritos=r.escritos, salida=r.salida,",
             "cacheados=r.cacheados, salida=r.salida,",
             (f"{OPENAI}::test_cada_llamada_deja_su_fila_con_el_costo_que_calcula_el_nucleo",)),
    Mutacion("precio_sin_escritura_vale_la_entrada", "un precio sin escritura no subestima: vale 1.25× la entrada",
             "vtshow/personajes/paquete.py", "round(self.entrada * 1.25, 10)", "self.entrada",
             (f"{OPENAI}::test_un_precio_sin_escritura_vale_1_25_veces_la_entrada_para_no_subestimar",)),
    Mutacion("estimar_de_menos", "el estimado de tokens nunca queda corto", "vtshow/cerebro/prompt.py",
             "CHARS_POR_TOKEN = 3 ", "CHARS_POR_TOKEN = 12 ",
             (f"{OPENAI}::test_el_prompt_estima_de_mas_nunca_de_menos",)),

    # ── nunca llamar en vacío (2026-12-14: 8,515 llamadas sin nada que decir) ──
    Mutacion("llamar_sin_trabajo", "sin mensajes, tema ni línea que seguir no se llama", "vtshow/cerebro/prompt.py",
             '        return Trabajo("continuar", continua=seguir["tarea_id"])\n    return None',
             '        return Trabajo("continuar", continua=seguir["tarea_id"])\n    return Trabajo("mensajes", mensaje_ids=())',
             (f"{OPENAI}::test_cien_ciclos_sin_nada_que_decir_no_hacen_ninguna_llamada",)),
    Mutacion("llamar_en_pausa", "con el Cerebro en pausa no se llama", "vtshow/cerebro/prompt.py",
             ' or contexto.get("pausado"):', ":",
             (f"{OPENAI}::test_fuera_del_show_en_pausa_o_con_una_linea_en_camino_no_se_llama",)),
    Mutacion("llamar_con_linea_en_camino", "la voz es una: con una línea suya en camino no se llama", "vtshow/cerebro/prompt.py",
             'if contexto.get("cerebro_ocupado"):', "if False:",
             (f"{OPENAI}::test_fuera_del_show_en_pausa_o_con_una_linea_en_camino_no_se_llama",)),
    Mutacion("repetir_el_mismo_trabajo", "un trabajo ya resuelto no se vuelve a pedir", "vtshow/cerebro/trabajador.py",
             "if self._resuelto(trabajo, firma):", "if False:",
             (f"{OPENAI}::test_el_modelo_que_se_calla_deja_los_mensajes_donde_estan_y_no_vuelve_a_gastar",)),
    Mutacion("tema_en_cada_ciclo", "un tema del manager con el chat callado: una vez cada 10 min", "vtshow/cerebro/trabajador.py",
             'self.config["tema_cada_min"] * MINUTO:', "0:",
             (f"{OPENAI}::test_con_tema_del_manager_y_chat_callado_a_lo_mas_una_llamada_cada_diez_minutos",)),
    Mutacion("mensajes_atorados", "tras agotar los intentos los mensajes se sueltan", "vtshow/cerebro/trabajador.py",
             "self._ignorar(firma, list(trabajo.mensaje_ids))", "pass",
             (f"{OPENAI}::test_una_salida_inservible_se_anota_y_los_mensajes_no_se_quedan_atorados",)),

    # ── la caché de OpenAI: la parte fija va primero y no cambia ──
    Mutacion("reloj_en_la_parte_fija", "la parte fija del prompt no depende del reloj", "vtshow/cerebro/prompt.py",
             'personaje="\\n".join(quien), jerarquia=',
             'personaje="\\n".join(quien) + f" Ya van {contexto[\'sesion\'][\'minutos\']} min.", jerarquia=',
             (f"{OPENAI}::test_la_parte_fija_es_la_misma_en_cada_llamada_sea_turno_o_redaccion",
              f"{OPENAI}::test_la_prueba_de_la_parte_fija_detecta_un_prompt_que_cambia_con_el_reloj")),

    # ── el contrato con la API de OpenAI ──
    Mutacion("guardar_en_openai", "store:false: lo que dice el personaje no se guarda", "vtshow/cerebro/cliente_openai.py",
             '"store": False,', '"store": True,',
             (f"{OPENAI}::test_la_peticion_cumple_el_contrato_de_la_api_de_respuestas",)),
    Mutacion("salida_no_estricta", "la salida es JSON estricto", "vtshow/cerebro/cliente_openai.py",
             '"strict": True, "schema": esquema', '"strict": False, "schema": esquema',
             (f"{OPENAI}::test_la_peticion_cumple_el_contrato_de_la_api_de_respuestas",)),

    # ── lo que el modelo no debe ver ni repetir ──
    Mutacion("devolver_lo_que_el_filtro_bloqueo", "lo bloqueado por el filtro no se le devuelve al modelo", "vtshow/cerebro/trabajador.py",
             'if e.codigo != "filtro_salida":', "if True:",
             (f"{OPENAI}::test_lo_que_el_filtro_bloquea_no_se_le_devuelve_al_modelo",)),
    Mutacion("memoria_sin_terminos_protegidos", "el nombre real del creador no entra a la memoria", "vtshow/nucleo/memoria.py",
             "texto, n = redactar_protegidos(texto, protegidos)", "n = 0",
             (f"{OPENAI}::test_ni_un_dm_ni_un_termino_protegido_viajan_a_openai", f"{MEMORIA}")),
    Mutacion("memoria_sin_excluir_dms", "un DM nunca entra a la memoria", "vtshow/nucleo/memoria.py",
             "if any(rx.search(bloque) for rx in excluir):", "if False:",
             (f"{OPENAI}::test_ni_un_dm_ni_un_termino_protegido_viajan_a_openai", f"{MEMORIA}")),

    # ── la API key ──
    Mutacion("llave_visible_en_repr", "la llave no se deja imprimir", "vtshow/cerebro/secretos.py",
             'return "Llave(<oculta>)"', 'return f"Llave({self._valor})"',
             (f"{OPENAI}::test_la_llave_no_se_deja_imprimir_ni_copiar_ni_serializar",)),
    Mutacion("ocultar_no_tacha_la_forma", "cualquier cosa con forma de key queda tachada", "vtshow/cerebro/secretos.py",
             "return PATRON_DE_LLAVE.sub(MARCA, texto)", "return texto",
             (f"{OPENAI}::test_ocultar_tacha_la_key_conocida_y_cualquier_cosa_con_su_forma",)),
    Mutacion("ocultar_no_tacha_la_conocida", "la key conocida queda tachada tal cual", "vtshow/cerebro/secretos.py",
             "texto = texto.replace(llave.valor(), MARCA)", "texto = texto",
             (f"{OPENAI}::test_ocultar_tacha_la_key_conocida_y_cualquier_cosa_con_su_forma",)),
    Mutacion("archivo_de_llave_legible_por_todos", "el archivo de la key es solo del dueño", "vtshow/cerebro/secretos.py",
             "ruta.chmod(0o600)", "ruta.chmod(0o644)",
             (f"{OPENAI}::test_leer_y_guardar_la_llave",)),
    Mutacion("alarma_con_key", "una key en un mensaje jamás llega a la base", "vtshow/api/app.py",
             'mensaje = consumo.LLAVE.sub("«key»", cuerpo.mensaje)', "mensaje = cuerpo.mensaje",
             (f"{SERVICIOS}::test_las_alarmas_del_cerebro_llevan_su_prefijo_no_se_duplican_y_nunca_traen_una_key",)),

    # ── el libro del gasto y quién ve qué ──
    Mutacion("libro_que_se_puede_corregir", "el libro del gasto solo se agrega", "vtshow/db/migraciones/personaje/0008_cerebro_llm.sql",
             "CREATE TRIGGER tr_consumo_no_se_corrige BEFORE UPDATE ON consumo_llm\n"
             "BEGIN SELECT RAISE(ABORT, 'consumo: el libro del gasto solo se agrega'); END;",
             "CREATE TRIGGER tr_consumo_no_se_corrige BEFORE UPDATE ON consumo_llm\nBEGIN SELECT 1; END;",
             (f"{OPENAI}::test_el_libro_solo_se_agrega",)),
    Mutacion("el_cerebro_ve_el_gasto", "el gasto lo ve el manager, no el Cerebro", "vtshow/api/app.py",
             "def gasto_llm(p: NucleoPersonaje = Depends(observar_)):", "def gasto_llm(p: NucleoPersonaje = Depends(cerebro_)):",
             (f"{SERVICIOS}::test_el_gasto_lo_ve_el_manager_y_no_el_cerebro_ni_la_ingesta",)),

    # ── el segundo proveedor: Meta (Muse Ember) ──
    Mutacion("meta_con_el_tope_de_openai", "Meta pide max_completion_tokens: max_output_tokens da 400", "vtshow/cerebro/cliente_meta.py",
             '"max_completion_tokens": max_salida,', '"max_output_tokens": max_salida,',
             (f"{META}::test_la_peticion_cumple_el_contrato_de_chat_completions_de_meta",)),
    Mutacion("meta_con_store", "Meta no acepta `store` en este endpoint", "vtshow/cerebro/cliente_meta.py",
             '"reasoning_effort": razonamiento,', '"reasoning_effort": razonamiento, "store": False,',
             (f"{META}::test_la_peticion_cumple_el_contrato_de_chat_completions_de_meta",)),
    Mutacion("meta_salida_no_estricta", "la salida de Meta es JSON estricto", "vtshow/cerebro/cliente_meta.py",
             '"name": nombre_esquema, "strict": True,', '"name": nombre_esquema, "strict": False,',
             (f"{META}::test_la_peticion_cumple_el_contrato_de_chat_completions_de_meta",)),
    Mutacion("meta_con_union_de_tipos_para_nulos", "los nulos de la salida de Meta se escriben con anyOf", "vtshow/cerebro/cliente_meta.py",
             '"schema": anulables_con_anyof(esquema)}},', '"schema": esquema}},',
             (f"{META}::test_los_nulos_van_con_anyof_porque_es_lo_que_meta_documenta",)),
    Mutacion("meta_sin_razonamiento_explicito", "con Meta el razonamiento siempre va explícito (por defecto piensa al máximo)",
             "vtshow/cerebro/cliente_meta.py", "if razonamiento not in RAZONAMIENTOS_META:", "if False:",
             (f"{META}::test_el_razonamiento_de_ember_siempre_va_explicito_nunca_none_ni_ausente",)),
    Mutacion("meta_acepta_razonamiento_none_en_el_yaml", "un perfil de Meta con razonamiento none o null no pasa la validación",
             "vtshow/personajes/paquete.py", 'if self.proveedor == "meta" and self.razonamiento not in RAZONAMIENTOS_META:',
             "if False:", (f"{META}::test_el_razonamiento_de_ember_siempre_va_explicito_nunca_none_ni_ausente",)),
    Mutacion("meta_sin_saldo_no_es_fatal", "un 402 de Meta (sin saldo) corta el circuito de inmediato", "vtshow/cerebro/cliente_meta.py",
             "estado in (401, 402, 403, 404)", "estado in (401, 403, 404)",
             (f"{META}::test_una_key_mala_o_sin_saldo_abre_el_circuito_de_inmediato_y_dice_donde_mirar",)),
    Mutacion("meta_ignora_la_cache", "el uso cacheado de Meta se lee de prompt_tokens_details", "vtshow/cerebro/cliente_meta.py",
             'cacheados=int((uso.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),', "cacheados=0,",
             (f"{META}::test_el_uso_se_lee_del_formato_de_meta_y_la_segunda_llamada_aprovecha_la_cache",)),
    Mutacion("meta_razonamiento_aparte_no_se_cobra", "el razonamiento que Meta cuenta aparte se cobra como salida",
             "vtshow/cerebro/cliente_meta.py", 'base["salida"] += razonado', "pass",
             (f"{META}::test_el_razonamiento_se_cobra_como_salida_ni_de_menos_ni_doble",)),
    Mutacion("meta_razonamiento_se_cobra_doble", "el razonamiento que ya viene dentro de la salida no se cuenta dos veces",
             "vtshow/cerebro/cliente_meta.py", 'conteos.get("total_tokens", 0) - base["entrada"] - base["salida"] >= razonado',
             "True", (f"{META}::test_el_razonamiento_se_cobra_como_salida_ni_de_menos_ni_doble",)),
    Mutacion("probar_no_dice_donde_viene_el_razonamiento", "`probar` imprime los conteos para ver el razonamiento",
             "vtshow/cerebro/servicio.py", 'salida("  conteos de la API: "', 'salida("  "',
             (f"{META}::test_probar_imprime_los_conteos_y_dice_donde_viene_el_razonamiento",)),
    Mutacion("meta_corte_por_largo_cuenta_como_exito", "finish_reason length es una salida incompleta, no un éxito",
             "vtshow/cerebro/cliente_meta.py", 'if fin == "length":', "if False:",
             (f"{META}::test_una_salida_inservible_de_meta_se_anota_y_el_cerebro_no_se_atora",)),
    Mutacion("meta_rechazo_por_filtro_pasa", "un content_filter de Meta es un rechazo del modelo", "vtshow/cerebro/cliente_meta.py",
             'if mensaje.get("refusal") or fin == "content_filter":', 'if mensaje.get("refusal"):',
             (f"{META}::test_una_salida_inservible_de_meta_se_anota_y_el_cerebro_no_se_atora",)),
    Mutacion("meta_key_al_host_equivocado", "la key de Meta solo viaja a api.meta.ai", "vtshow/cerebro/cliente_meta.py",
             'BASE = "https://api.meta.ai/v1"', 'BASE = "https://api.openai.com/v1"',
             (f"{META}::test_cada_cliente_manda_su_key_solo_a_su_proveedor",)),
    Mutacion("llave_de_meta_sin_mascara", "una key de Meta (LLM_<n>_...) se tacha igual que una de OpenAI", "vtshow/nucleo/consumo.py",
             'r"(?:sk-|LLM_\\d+_)[A-Za-z0-9_\\-]{8,}"', 'r"sk-[A-Za-z0-9_\\-]{8,}"',
             (f"{META}::test_ocultar_tacha_las_keys_de_meta_y_de_openai", f"{META}::test_la_alarma_de_la_api_tacha_una_key_de_meta")),
    Mutacion("llave_de_meta_en_el_archivo_de_openai", "cada proveedor tiene su propio archivo de key", "vtshow/cerebro/secretos.py",
             '"meta": {"nombre": "Meta", "archivo": "meta.yaml",', '"meta": {"nombre": "Meta", "archivo": "openai.yaml",',
             (f"{META}::test_la_key_de_un_proveedor_nunca_se_usa_con_el_otro",
              f"{META}::test_leer_y_guardar_la_key_de_meta_en_su_propio_archivo")),
    Mutacion("alarma_siempre_dice_openai", "la alarma nombra al proveedor que falló y su archivo de key", "vtshow/cerebro/guardia.py",
             'nombre, archivo = self.cliente.nombre, secretos.PROVEEDORES[self.cliente.proveedor]["archivo"]',
             'nombre, archivo = "OpenAI", "openai.yaml"',
             (f"{META}::test_una_key_mala_o_sin_saldo_abre_el_circuito_de_inmediato_y_dice_donde_mirar",)),
    Mutacion("meta_presupuesto_sin_revisar", "con Meta también se pregunta el presupuesto, y cuenta lo gastado con OpenAI",
             "vtshow/cerebro/guardia.py", 'if not estado["permitido"]:', "if False:",
             (f"{META}::test_el_gasto_cuenta_junto_al_cambiar_de_proveedor_y_el_tope_manda_sobre_los_dos",)),
    Mutacion("perfil_sin_aplicar", "el perfil elegido pasa por encima de los campos de arriba", "vtshow/personajes/paquete.py",
             "efectivo.update(perfil if isinstance(perfil, dict) else {})", "efectivo.update({})",
             (f"{META}::test_el_cerebro_yaml_de_pixela_trae_los_dos_perfiles_y_gpt_sigue_en_uso",
              f"{META}::test_cambiar_el_perfil_en_el_yaml_cambia_a_quien_se_le_llama")),
    Mutacion("perfil_que_arrastra_lo_del_anterior", "cambiar de perfil parte del archivo, no del perfil que estaba en uso",
             "vtshow/personajes/paquete.py", 'crudo = {**copy.deepcopy(self._crudo), "perfil": nombre}',
             'crudo = {**self.model_dump(mode="python", exclude={"perfiles"}), "perfiles": self.perfiles, "perfil": nombre}',
             (f"{META}::test_el_cerebro_yaml_de_pixela_trae_los_dos_perfiles_y_gpt_sigue_en_uso",)),
    Mutacion("perfil_sin_usar_sin_validar", "un perfil que no está en uso también se valida", "vtshow/personajes/paquete.py",
             'if not (info.context or {}).get("sin_perfiles"):', "if False:",
             (f"{META}::test_el_perfil_que_no_esta_en_uso_tambien_se_valida",)),
    Mutacion("pregunta_sin_recuerdos", "con --pregunta el Cerebro recibe los recuerdos que el Núcleo le daría",
             "vtshow/cerebro/servicio.py", 'ctx = {**ctx, "mensajes": mensajes, "recuerdos": recuerdos}',
             'ctx = {**ctx, "mensajes": mensajes, "recuerdos": []}',
             (f"{SERVICIOS}::test_probar_con_preguntas_le_da_a_cada_una_sus_recuerdos_y_no_cuenta_cuales",)),
    Mutacion("pregunta_cuenta_cuales_recuerdos", "con --pregunta solo se dice cuántos recuerdos, nunca su contenido",
             "vtshow/cerebro/servicio.py", "f\"recuerdos que recibe: {len(recuerdos)} de {memoria.total(p)} fragmentos\"",
             "f\"recuerdos que recibe: {recuerdos} de {memoria.total(p)} fragmentos\"",
             (f"{SERVICIOS}::test_probar_con_preguntas_le_da_a_cada_una_sus_recuerdos_y_no_cuenta_cuales",)),
    Mutacion("pregunta_junto_con_completo", "--pregunta no se mezcla con --completo ni --todos",
             "vtshow/cli.py", "if args.sub != \"probar\" or args.todos or args.completo:", "if False:",
             (f"{SERVICIOS}::test_la_cli_de_preguntas_se_niega_si_no_cuadra",)),
    Mutacion("probar_con_el_cliente_equivocado", "`probar` no manda nada si el cliente no es del proveedor del perfil",
             "vtshow/cerebro/servicio.py", "elif cliente.proveedor != proveedor:", "elif False:",
             (f"{META}::test_probar_con_un_cliente_de_otro_proveedor_no_manda_nada",)),
    Mutacion("simulacion_meta_con_gpt", "la simulación «meta-falso» corre con el perfil de Meta", "vtshow/simulacion.py",
             'config = self.p.paquete.cerebro.para("meta" if meta else "openai")', 'config = self.p.paquete.cerebro.para("openai")',
             (f"{META}::test_la_simulacion_openai_usa_gpt_aunque_el_perfil_en_uso_sea_ember",)),
    Mutacion("precio_de_ember_mal", "el precio de Ember es el de la página de Meta", "personajes/pixela/cerebro.yaml",
             "muse-ember-1.1: {entrada: 0.07, cacheada: 0.002, salida: 0.35}",
             "muse-ember-1.1: {entrada: 0.07, cacheada: 0.002, salida: 3.50}",
             (f"{META}::test_el_costo_de_ember_sale_de_la_pagina_de_precios_de_meta",)),
    Mutacion("compose_meta_con_la_key_de_openai", "el servicio de Meta monta solo la key de Meta", "despliegue/compose.yaml",
             "source: ${VTSHOW_DATOS_HOST}/secretos/meta.yaml", "source: ${VTSHOW_DATOS_HOST}/secretos/openai.yaml",
             (f"{META}::test_el_compose_monta_a_cada_servicio_solo_la_key_de_su_proveedor",)),
    Mutacion("compose_meta_crea_carpeta_si_falta_la_key", "sin key el servicio no arranca (y no crea una carpeta en su lugar)",
             "despliegue/compose.yaml",
             "        target: /run/secretos/meta.yaml\n        read_only: true\n        bind:\n          create_host_path: false",
             "        target: /run/secretos/meta.yaml\n        read_only: true\n        bind:\n          create_host_path: true",
             (f"{META}::test_el_compose_monta_a_cada_servicio_solo_la_key_de_su_proveedor",)),

    # ── lo que nunca sale al aire: ni Meta, ni Muse, ni Ember ──
    Mutacion("ember_se_presenta_al_aire", "el nombre del modelo (Ember) nunca sale al aire", "personajes/pixela/limites.yaml",
             "  - Ember\n", "", (f"{META}::test_al_aire_nunca_se_dice_que_la_mueve_muse_o_ember",
                                f"{META}::test_el_limites_yaml_de_pixela_bloquea_los_nombres_de_meta")),
    Mutacion("muse_se_presenta_al_aire", "el nombre del producto (Muse) nunca sale al aire", "personajes/pixela/limites.yaml",
             "  - Muse\n", "", (f"{META}::test_al_aire_nunca_se_dice_que_la_mueve_muse_o_ember",
                               f"{META}::test_el_limites_yaml_de_pixela_bloquea_los_nombres_de_meta")),
    Mutacion("filtro_sin_limite_de_palabra", "el filtro bloquea la palabra, no cualquier texto que la contenga",
             "vtshow/nucleo/filtro.py", 'return re.compile(r"(?<!\\w)" + re.escape(normalizar(termino)) + r"(?!\\w)")',
             "return re.compile(re.escape(normalizar(termino)))",
             (f"{META}::test_el_filtro_no_bloquea_palabras_normales_que_solo_se_le_parecen",)),
    Mutacion("prompt_sin_la_regla_del_modelo", "el prompt le prohíbe al modelo decir cuál es su modelo", "vtshow/cerebro/prompt.py",
             "- Nunca digas qué modelo, empresa, producto o API escribe tus líneas, ni te presentes con su nombre (tampoco el de \\\n"
             "este sistema). Si preguntan, di solo lo que permite la Biblia de abajo.\n", "",
             (f"{META}::test_el_prompt_le_prohibe_al_modelo_decir_cual_es_su_modelo",)),
    Mutacion("esquema_de_meta_deja_pasar_oneof", "el esquema de Meta no puede traer oneOf/allOf", "vtshow/cerebro/esquema.py",
             '_META_NUNCA = ("allOf", "oneOf")', "_META_NUNCA = ()",
             (f"{META}::test_el_modo_estricto_de_meta_acepta_nuestros_esquemas_y_detecta_lo_que_no",)),

    # ── precalentar la voz: ayuda que nunca cuesta una línea y nunca gasta de más ──
    Mutacion("redaccion_aceptada_no_se_precalienta", "una redacción aceptada se le pide a la voz por adelantado",
             "vtshow/cerebro/trabajador.py",
             "self.precalentador.pedir(texto)     # la voz la está esperando: que ya vaya haciendo su audio", "pass",
             (f"{VOZ}::test_una_redaccion_aceptada_se_precalienta_y_el_conductor_la_encuentra_lista",)),
    Mutacion("turno_aceptado_no_se_precalienta", "una línea de turno aceptada se le pide a la voz por adelantado",
             "vtshow/cerebro/trabajador.py",
             "self.precalentador.pedir(texto)     # ya está entregada: precalentar es ayuda, nunca un paso", "pass",
             (f"{VOZ}::test_una_linea_de_turno_aceptada_se_precalienta_con_el_mismo_texto_que_se_dira",)),
    Mutacion("redaccion_rechazada_se_precalienta", "lo que el Núcleo rechaza no se precalienta (no se paga una voz que no suena)",
             "vtshow/cerebro/trabajador.py",
             '                try:\n                    self.backend.redactar(r["id"], texto, min(n, 2))',
             '                try:\n                    self.precalentador.pedir(texto)\n                    self.backend.redactar(r["id"], texto, min(n, 2))',
             (f"{VOZ}::test_lo_que_el_nucleo_rechaza_no_se_precalienta",)),
    Mutacion("precalentar_sin_hilo_en_el_servicio", "en el servicio real precalentar sale por un hilo propio: nadie espera a la voz",
             "vtshow/cerebro/trabajador.py",
             "self.precalentador.iniciar(parar)           # antes que los hilos que le piden: ninguno espera a la voz", "pass",
             (f"{VOZ}::test_el_servicio_real_precalienta_por_un_hilo_y_ninguna_entrega_espera_a_la_voz",)),
    Mutacion("precalentar_sin_tope_de_lineas", "a lo más N líneas por hora al precalentar", "vtshow/cerebro/precalentar.py",
             'return (len(self._enviadas) + 1 <= self.cfg["lineas_por_hora"]\n                and ',
             "return (True\n                and ",
             (f"{VOZ}::test_a_lo_mas_n_lineas_por_hora_y_la_ventana_corre",)),
    Mutacion("precalentar_sin_tope_de_letras", "a lo más N letras por hora al precalentar", "vtshow/cerebro/precalentar.py",
             'sum(n for _, n in self._enviadas) + letras <= self.cfg["caracteres_por_hora"])', "True)",
             (f"{VOZ}::test_a_lo_mas_n_letras_por_hora",)),
    Mutacion("precalentar_ventana_que_no_corre", "el tope por hora es una ventana corrida, no un acumulado", "vtshow/cerebro/precalentar.py",
             "while self._enviadas and ahora - self._enviadas[0][0] >= HORA:", "while False:",
             (f"{VOZ}::test_a_lo_mas_n_lineas_por_hora_y_la_ventana_corre", f"{VOZ}::test_a_lo_mas_n_letras_por_hora")),
    Mutacion("lo_descartado_gasta_tope", "una línea que no se mandó (cola llena) no cuenta contra el tope", "vtshow/cerebro/precalentar.py",
             "            if self._cola is not None and self._cola.full():\n                return \"llena\"                          # no se cuenta: no se mandó nada\n            self._enviadas.append((self.reloj.ahora(), letras))",
             "            self._enviadas.append((self.reloj.ahora(), letras))\n            if self._cola is not None and self._cola.full():\n                return \"llena\"",
             (f"{VOZ}::test_con_hilo_pedir_no_espera_a_la_voz_y_lo_que_sobra_se_descarta",)),
    Mutacion("precalentar_sin_circuito_al_pedir", "con el circuito abierto ni se encola lo nuevo", "vtshow/cerebro/precalentar.py",
             '            if not self.circuito.permite():\n                return "pausa"\n            if not self._cabe(letras):',
             '            if False:\n                return "pausa"\n            if not self._cabe(letras):',
             (f"{VOZ}::test_lo_que_esperaba_en_la_cola_no_se_pide_si_mientras_tanto_se_abrio_el_circuito",)),
    Mutacion("precalentar_sin_circuito_en_la_cola", "lo que esperaba en la cola no se pide si el circuito se abrió", "vtshow/cerebro/precalentar.py",
             '                return "sin_permiso"\n            if not self.circuito.permite():\n                return "pausa"\n        try:',
             '                return "sin_permiso"\n            if False:\n                return "pausa"\n        try:',
             (f"{VOZ}::test_lo_que_esperaba_en_la_cola_no_se_pide_si_mientras_tanto_se_abrio_el_circuito",)),
    Mutacion("precalentar_circuito_que_no_abre", "la voz que falla seguido se deja de insistir con alarma", "vtshow/cerebro/precalentar.py",
             'cambio = self.circuito.anotar(Respuesta("error_red", detalle=codigo))', 'cambio = None',
             (f"{VOZ}::test_si_la_voz_falla_seguido_se_deja_de_insistir_con_alarma_y_se_retoma_al_recuperarse",)),
    Mutacion("precalentar_alarma_no_cierra", "al recuperarse la voz se cierra la alarma", "vtshow/cerebro/precalentar.py",
             'if cambio == "cierra":\n            self._alarma(None, "resolver", CLAVE_ALARMA)', 'if False:\n            pass',
             (f"{VOZ}::test_si_la_voz_falla_seguido_se_deja_de_insistir_con_alarma_y_se_retoma_al_recuperarse",)),
    Mutacion("precalentar_sin_permiso_insiste", "sin el alcance se deja de intentar en vez de golpear la API cada línea",
             "vtshow/cerebro/precalentar.py", "            self._sin_permiso = True\n", "            pass\n",
             (f"{VOZ}::test_sin_el_alcance_se_deja_de_intentar_y_se_avisa_una_sola_vez",)),
    Mutacion("rechazo_de_la_linea_cuenta_como_falla", "una línea que la voz rechaza no es falla del servicio", "vtshow/cerebro/precalentar.py",
             "        except Rechazado as e:", "        except ZeroDivisionError as e:",
             (f"{VOZ}::test_una_linea_que_la_voz_rechaza_no_es_falla_del_servicio",)),
    Mutacion("un_error_mio_sale_de_precalentar", "un error dentro de precalentar nunca llega al Cerebro", "vtshow/cerebro/precalentar.py",
             "        except Exception as e:                          # un error mío no cuesta una línea ni tumba al Cerebro",
             "        except ZeroDivisionError as e:",
             (f"{VOZ}::test_un_error_dentro_del_propio_precalentador_tampoco_sale",)),
    Mutacion("falla_inesperada_de_la_voz_sale", "cualquier falla de la voz se traduce a un resultado", "vtshow/cerebro/precalentar.py",
             "        except Exception as e:\n            log.error(\"voz: error inesperado al precalentar",
             "        except ZeroDivisionError as e:\n            log.error(\"voz: error inesperado al precalentar",
             (f"{VOZ}::test_cualquier_falla_se_traduce_a_un_resultado_y_nunca_sale",)),
    Mutacion("precalentar_se_apaga_sin_interruptor", "`voz.activo: false` apaga el precalentado", "vtshow/cerebro/precalentar.py",
             'if not self.cfg["activo"]:', "if False:",
             (f"{VOZ}::test_apagado_no_se_pide_nada",)),
    Mutacion("el_cerebro_ya_no_lleva_sus_topes_en_el_yaml", "los topes de precalentar vienen de cerebro.yaml", "vtshow/cerebro/trabajador.py",
             'Precalentador(backend, reloj, self.config.get("voz"), self.metricas, llave=llave)',
             'Precalentador(backend, reloj, None, self.metricas, llave=llave)',
             (f"{VOZ}::test_apagado_en_cerebro_yaml_el_cerebro_no_toca_la_voz",)),
    Mutacion("token_del_cerebro_sin_precalentar", "el Cerebro puede precalentar con su token", "vtshow/api/auth.py",
             '"cerebro": {"cerebro", "voz_precalentar"},', '"cerebro": {"cerebro"},',
             (f"{VOZ}::test_el_cerebro_tiene_el_alcance_de_precalentar_y_nada_mas_de_la_voz",
              f"{VOZ}::test_precalentar_lo_pueden_el_conductor_y_el_cerebro_y_nadie_mas")),
    Mutacion("token_del_cerebro_con_toda_la_voz", "el Cerebro solo puede precalentar: no pide audio ni ve el estado", "vtshow/api/auth.py",
             '"cerebro": {"cerebro", "voz_precalentar"},', '"cerebro": {"cerebro", "voz", "voz_precalentar"},',
             (f"{VOZ}::test_el_cerebro_tiene_el_alcance_de_precalentar_y_nada_mas_de_la_voz",
              f"{VOZ}::test_el_token_del_cerebro_no_pide_audio_ni_ve_el_estado_de_la_voz")),
    Mutacion("precalentar_abierto_a_cualquiera", "precalentar solo lo pueden el Conductor y el Cerebro", "vtshow/api/app.py",
             "if not any(cred.puede(a, slug) for a in alcances):", "if False:",
             (f"{VOZ}::test_precalentar_lo_pueden_el_conductor_y_el_cerebro_y_nadie_mas",)),
    Mutacion("tope_duro_sin_tope", "el Núcleo tiene un tope duro de letras por hora para quien solo precalienta", "vtshow/api/voz.py",
             "if gastado + n > self.maximo:", "if False:",
             (f"{VOZ}::test_el_nucleo_tiene_su_propio_tope_duro_para_quien_no_es_el_conductor",)),
    Mutacion("tope_duro_no_corre", "el tope duro es una ventana corrida de una hora", "vtshow/api/voz.py",
             "while self._usadas and ahora - self._usadas[0][0] >= HORA:", "while False:",
             (f"{VOZ}::test_el_nucleo_tiene_su_propio_tope_duro_para_quien_no_es_el_conductor",)),
    Mutacion("tope_duro_tambien_al_conductor", "el Conductor no tiene tope: es la voz que de todos modos va a sonar", "vtshow/api/voz.py",
             'if not cred.puede("voz", p.slug):', "if True:",
             (f"{VOZ}::test_el_nucleo_tiene_su_propio_tope_duro_para_quien_no_es_el_conductor",)),
    Mutacion("tope_duro_nunca_para_el_cerebro", "el Cerebro sí tiene tope duro", "vtshow/api/voz.py",
             'if not cred.puede("voz", p.slug):', "if False:",
             (f"{VOZ}::test_el_nucleo_tiene_su_propio_tope_duro_para_quien_no_es_el_conductor",
              f"{VOZ}::test_las_lineas_omitidas_por_el_tope_duro_se_dicen_igual_sintetizadas_al_decirlas")),
    Mutacion("el_cerebro_pide_a_otra_ruta", "el Cerebro precalienta por voz/precalentar", "vtshow/cerebro/backend.py",
             'self._llamar("POST", "/voz/precalentar", json=', 'self._llamar("POST", "/voz/audio", json=',
             (f"{VOZ}::test_por_la_api_el_cerebro_precalienta_y_el_conductor_recibe_el_audio_de_la_cache",)),
    Mutacion("sim_no_nota_el_doble_pago", "la simulación se da cuenta si una línea precalentada se paga dos veces",
             "vtshow/simulacion.py", "        if otra_vez:\n", "        if False:\n",
             (f"{VOZ}::test_la_simulacion_se_da_cuenta_si_una_linea_precalentada_se_sintetiza_otra_vez",)),
    Mutacion("sim_no_nota_que_no_precalienta", "la simulación se da cuenta si el Cerebro nunca precalienta", "vtshow/simulacion.py",
             'if m["hablo"] + m["redacciones_escritas"] and not self.precalentadas.textos:', "if False:",
             (f"{VOZ}::test_la_simulacion_se_da_cuenta_si_el_cerebro_nunca_precalienta",)),
    Mutacion("topes_incoherentes_de_precalentar", "la pausa máxima de precalentar no puede ser menor que la inicial",
             "vtshow/personajes/paquete.py", 'if self.pausa_maxima_s < self.pausa_s:\n            raise ValueError("cerebro.yaml, voz:',
             'if False:\n            raise ValueError("cerebro.yaml, voz:',
             (f"{VOZ}::test_los_topes_de_precalentar_no_pueden_ser_cero_ni_incoherentes",)),
]


def _copiar(destino: Path) -> Path:
    ignorar = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", "*.db", "*.db-wal", "*.db-shm")
    for nombre in COPIAR:
        origen = RAIZ / nombre
        if origen.is_dir():
            shutil.copytree(origen, destino / nombre, ignore=ignorar)
        else:
            shutil.copy2(origen, destino / nombre)
    return destino


def _pytest(carpeta: Path, nodos: tuple[str, ...]) -> subprocess.CompletedProcess:
    # Con `python -m`, la carpeta de trabajo va primero en sys.path: se importa la copia, no el repo instalado.
    entorno = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": ""}
    return subprocess.run([sys.executable, "-m", "pytest", "-x", "-p", "no:cacheprovider", *nodos],
                          cwd=carpeta, env=entorno, capture_output=True, text=True, timeout=600)


def _cola(r: subprocess.CompletedProcess, lineas: int = 25) -> str:
    return "\n".join((r.stdout + r.stderr).strip().splitlines()[-lineas:])


def test_las_mutaciones_tienen_ids_unicos_y_apuntan_a_pruebas_que_existen():
    ids = [m.id for m in MUTACIONES]
    assert len(ids) == len(set(ids))
    for m in MUTACIONES:
        assert (RAIZ / m.archivo).is_file(), f"{m.id}: no existe {m.archivo}"
        assert (RAIZ / m.archivo).read_text(encoding="utf-8").count(m.viejo) == 1, \
            f"{m.id}: el texto a romper debe aparecer exactamente una vez en {m.archivo}"
        assert m.viejo != m.nuevo
        for nodo in m.pruebas:
            archivo, _, prueba = nodo.partition("::")
            assert (RAIZ / archivo).is_file()
            assert not prueba or f"def {prueba}(" in (RAIZ / archivo).read_text(encoding="utf-8"), f"{m.id}: {nodo}"


@pytest.fixture(scope="module")
def sin_mutar(tmp_path_factory) -> Path:
    return _copiar(tmp_path_factory.mktemp("sin_mutar"))


def test_la_copia_sin_mutar_usa_su_propio_codigo_y_pasa_todas_las_pruebas_que_vigilan(sin_mutar):
    sonda = subprocess.run([sys.executable, "-c", "import vtshow; print(vtshow.__file__)"], cwd=sin_mutar,
                           env={**os.environ, "PYTHONPATH": ""}, capture_output=True, text=True)
    assert sonda.stdout.strip().startswith(str(sin_mutar)), "si no, las mutaciones no tocarían el código que se prueba"
    nodos = tuple(dict.fromkeys(n for m in MUTACIONES for n in m.pruebas))
    r = _pytest(sin_mutar, nodos)
    assert r.returncode == 0, "las pruebas que vigilan deben pasar sin mutar:\n" + _cola(r)


@pytest.mark.parametrize("m", MUTACIONES, ids=[m.id for m in MUTACIONES])
def test_romper_la_regla_hace_fallar_su_prueba(m: Mutacion, tmp_path):
    copia = _copiar(tmp_path / "copia")
    ruta = copia / m.archivo
    ruta.write_text(ruta.read_text(encoding="utf-8").replace(m.viejo, m.nuevo, 1), encoding="utf-8")
    if ruta.suffix == ".py":
        py_compile.compile(str(ruta), doraise=True, cfile=str(tmp_path / "x.pyc"))   # rota la regla, no el archivo
    r = _pytest(copia, m.pruebas)
    assert r.returncode == 1, (f"«{m.regla}» se rompió y ninguna prueba lo notó "
                               f"(pytest salió con {r.returncode}):\n{_cola(r)}")
    assert "failed" in r.stdout, f"debe ser una prueba que falla, no un error de importación:\n{_cola(r)}"
