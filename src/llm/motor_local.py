import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable
import uuid

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
import psutil


def _extraer_schema_tool(tool: Any) -> tuple[dict[str, Any], list[str]]:
    esquema = getattr(tool, "args_schema", None)
    if esquema is None:
        return {}, []
    if isinstance(esquema, dict):
        return dict(esquema.get("properties") or {}), list(esquema.get("required") or [])
    if hasattr(esquema, "model_json_schema"):
        data = esquema.model_json_schema()
        return dict(data.get("properties") or {}), list(data.get("required") or [])
    return {}, []


def formatear_catalogo_herramientas(tools: list[Any]) -> str:
    """Genera un catálogo compacto en español para prompt de tool calling local."""
    if not tools:
        return ""
    lineas = [
        "Herramientas disponibles (si necesitas datos oficiales, responde ÚNICAMENTE con JSON exacto):",
        'Formato obligatorio para llamar una herramienta: {"tool_call": {"name": "nombre", "args": {...}}}',
        'Ejemplo: {"tool_call": {"name": "consultar_menu", "args": {"categoria": "pizza"}}}',
        "Nunca pidas códigos internos al cliente. Si no conoces el codigo oficial exacto de un producto, llama primero a consultar_menu.",
        "Si NO necesitas herramienta, responde directamente al cliente en español natural (sin JSON).",
    ]
    for t in tools:
        props, req = _extraer_schema_tool(t)
        resumen_args = []
        for k, info in props.items():
            tipo = info.get("type", "any") if isinstance(info, dict) else "any"
            marca = "*" if k in req else ""
            resumen_args.append(f"{k}{marca}:{tipo}")
        desc = " ".join((getattr(t, "description", "") or "").split())
        lineas.append(f"- {t.name}({', '.join(resumen_args)}): {desc}")
    return "\n".join(lineas)


def _limpiar_json_candidato(texto: str) -> str:
    limpio = texto.strip()
    limpio = re.sub(r"^```(?:json)?\s*", "", limpio, flags=re.IGNORECASE)
    limpio = re.sub(r"\s*```$", "", limpio)
    limpio = re.sub(r",\s*([}\]])", r"\1", limpio)
    return limpio.strip()


def _validar_tool_call(
    nombre: Any,
    args: Any,
    mapa_tools: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(nombre, str) or not nombre.strip():
        return None, "El campo 'name' de tool_call debe ser un texto no vacío."
    nombre_limpio = nombre.strip()
    if nombre_limpio not in mapa_tools:
        return None, f"La herramienta '{nombre_limpio}' no existe en el catálogo permitido."
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None, f"El campo 'args' para '{nombre_limpio}' debe ser un objeto JSON."
    _, requeridos = _extraer_schema_tool(mapa_tools[nombre_limpio])
    faltantes = [r for r in requeridos if r not in args]
    if faltantes:
        return None, f"Faltan argumentos requeridos para '{nombre_limpio}': {', '.join(faltantes)}."
    return {
        "id": f"local-{uuid.uuid4().hex[:10]}",
        "name": nombre_limpio,
        "args": args,
    }, None


def parsear_tool_call_estricto(
    texto: str,
    mapa_tools: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """Parsea y valida una llamada a herramienta JSON estricta.

    Retorna (tool_call_valido, error_recuperable).
    - (dict, None): tool call válido.
    - (None, None): respuesta de texto normal sin intención de tool call.
    - (None, str): intentó emitir un tool call pero resultó mal formado o inválido.
    """
    crudo = (texto or "").strip()
    if not crudo:
        return None, None

    # 1. Formato <tool_call>...</tool_call> (nativo Qwen)
    match_xml = re.search(r"<tool_call>\s*([\s\S]*?)\s*</tool_call>", crudo, flags=re.IGNORECASE)
    if match_xml:
        candidato = _limpiar_json_candidato(match_xml.group(1))
        try:
            data = json.loads(candidato)
        except json.JSONDecodeError as exc:
            return None, f"JSON inválido dentro de <tool_call>: {exc.msg}"
        if not isinstance(data, dict):
            return None, "El bloque <tool_call> debe contener un objeto JSON."
        return _validar_tool_call(data.get("name"), data.get("arguments", data.get("args", {})), mapa_tools)

    # 2. Formato {"tool_call": {"name": ..., "args": {...}}}
    # Exige objeto JSON real o clave "tool_call": para no reparar prosa que solo menciona el término.
    limpio_sin_fence = re.sub(r"^```(?:json)?\s*", "", crudo, flags=re.IGNORECASE)
    limpio_sin_fence = re.sub(r"\s*```$", "", limpio_sin_fence).strip()
    parece_tool_call = limpio_sin_fence.startswith("{") or bool(
        re.search(r'["\']tool_call["\']\s*:', crudo)
    )
    if not parece_tool_call:
        return None, None

    candidato = _limpiar_json_candidato(crudo)
    bloque_match = re.search(r"\{[\s\S]*\}", candidato)
    if bloque_match:
        candidato = _limpiar_json_candidato(bloque_match.group(0))

    try:
        data = json.loads(candidato)
    except json.JSONDecodeError as exc:
        return None, f"JSON mal formado en tool_call: {exc.msg}"

    if not isinstance(data, dict):
        return None, "La llamada a herramienta debe ser un objeto JSON."

    if "tool_call" in data:
        inner = data["tool_call"]
        if not isinstance(inner, dict):
            return None, "El campo 'tool_call' debe ser un objeto con 'name' y 'args'."
        return _validar_tool_call(inner.get("name"), inner.get("args", inner.get("arguments", {})), mapa_tools)

    if "name" in data and ("args" in data or "arguments" in data):
        return _validar_tool_call(data.get("name"), data.get("args", data.get("arguments", {})), mapa_tools)

    return None, None


def _mensajes_a_prompt_chatml(mensajes: list[BaseMessage], catalogo_tools: str) -> str:
    partes: list[str] = []
    sistema_inyectado = False
    for m in mensajes:
        if isinstance(m, SystemMessage):
            contenido = str(m.content)
            if catalogo_tools and not sistema_inyectado:
                contenido = f"{contenido}\n\n{catalogo_tools}"
                sistema_inyectado = True
            partes.append(f"<|im_start|>system\n{contenido}<|im_end|>")
        elif isinstance(m, HumanMessage):
            partes.append(f"<|im_start|>user\n{m.content}<|im_end|>")
        elif isinstance(m, AIMessage):
            tcs = getattr(m, "tool_calls", None) or []
            if tcs:
                tc_json = json.dumps(
                    {"tool_call": {"name": tcs[0]["name"], "args": tcs[0].get("args", {})}},
                    ensure_ascii=False,
                )
                partes.append(f"<|im_start|>assistant\n{tc_json}<|im_end|>")
            else:
                partes.append(f"<|im_start|>assistant\n{m.content}<|im_end|>")
        elif isinstance(m, ToolMessage):
            partes.append(
                f"<|im_start|>user\n[RESULTADO_HERRAMIENTA {getattr(m, 'name', '')}]: {m.content}<|im_end|>"
            )
    if catalogo_tools and not sistema_inyectado:
        partes.insert(0, f"<|im_start|>system\n{catalogo_tools}<|im_end|>")
    partes.append("<|im_start|>assistant\n")
    return "\n".join(partes)


def _limpiar_salida_modelo(texto: str) -> str:
    limpio = (texto or "").replace("<|im_end|>", "").replace("<|endoftext|>", "")
    limpio = re.sub(r"<think>[\s\S]*?</think>", "", limpio, flags=re.IGNORECASE)
    return limpio.strip()


class MotorLocalOpenVINO:
    """Adaptador en proceso sobre OpenVINO GenAI (CPU, INT4) compatible con LangGraph."""

    def __init__(
        self,
        modelo_ruta: Path | str,
        dispositivo: str = "CPU",
        *,
        max_new_tokens: int = 384,
        temperature: float = 0.0,
        pipeline_factory: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.modelo_ruta = Path(modelo_ruta)
        self.dispositivo = (dispositivo or "CPU").strip().upper()
        self.max_new_tokens = max(32, int(max_new_tokens))
        self.temperature = float(temperature)
        self._pipeline_factory = pipeline_factory
        self._pipeline: Any | None = None
        self._tools: list[Any] = []
        self._mapa_tools: dict[str, Any] = {}
        self.herramientas_excluidas: set[str] = set()
        self.ultimas_metricas: dict[str, Any] = {
            "ttft_ms": None,
            "latencia_ms": None,
            "tokens_generados": None,
            "tokens_por_seg": None,
            "ram_mb_tras_inferencia": None,
            "cpu_porcentaje": None,
            "modelo": str(self.modelo_ruta),
            "dispositivo": self.dispositivo,
        }

    def cargar_modelo(self) -> Any:
        if self._pipeline is not None:
            return self._pipeline
        if self._pipeline_factory is not None:
            self._pipeline = self._pipeline_factory(str(self.modelo_ruta), self.dispositivo)
            return self._pipeline
        if not self.modelo_ruta.exists():
            raise RuntimeError(
                f"No se encontró el modelo local en '{self.modelo_ruta}'. "
                "Ejecuta scripts/descargar_y_convertir_modelo.py para exportarlo en INT4."
            )
        import openvino_genai as ov_genai

        self._pipeline = ov_genai.LLMPipeline(str(self.modelo_ruta), self.dispositivo)
        return self._pipeline

    def bind_tools(self, tools: list[Any]) -> "MotorLocalOpenVINO":
        self._tools = list(tools)
        self._mapa_tools = {t.name: t for t in tools}
        return self

    def _generar_crudo(self, prompt: str) -> tuple[str, dict[str, Any]]:
        pipe = self.cargar_modelo()
        t0 = time.perf_counter()

        config: Any | None = None
        try:
            import openvino_genai as ov_genai

            if self._pipeline_factory is None:
                config = ov_genai.GenerationConfig()
                config.max_new_tokens = self.max_new_tokens
                config.do_sample = self.temperature > 0.0
                if config.do_sample:
                    config.temperature = self.temperature
                config.apply_chat_template = False
                config.stop_strings = {"<|im_end|>", "<|endoftext|>"}
        except Exception:
            config = None

        if config is not None:
            resultado = pipe.generate([prompt], config)
        else:
            resultado = pipe.generate(prompt)

        latencia_ms = round((time.perf_counter() - t0) * 1000, 2)
        ttft_ms: float | None = None
        tokens_gen: int | None = None
        tok_seg: float | None = None

        if hasattr(resultado, "texts"):
            texto = str(resultado.texts[0]) if resultado.texts else ""
            pm = getattr(resultado, "perf_metrics", None)
            if pm is not None:
                try:
                    ttft_ms = round(float(pm.get_ttft().mean), 2)
                except Exception:
                    pass
                try:
                    tokens_gen = int(pm.get_num_generated_tokens())
                except Exception:
                    pass
                try:
                    tok_seg = round(float(pm.get_throughput().mean), 2)
                except Exception:
                    pass
        else:
            texto = str(resultado)

        if tokens_gen is None:
            tokens_gen = max(1, len(texto.split()))
        if tok_seg is None and latencia_ms > 0:
            tok_seg = round(tokens_gen / (latencia_ms / 1000.0), 2)
        if ttft_ms is None:
            ttft_ms = latencia_ms

        ram_mb = round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 1)
        cpu_pct = round(psutil.cpu_percent(interval=None), 1)
        metricas = {
            "ttft_ms": ttft_ms,
            "latencia_ms": latencia_ms,
            "tokens_generados": tokens_gen,
            "tokens_por_seg": tok_seg,
            "ram_mb_tras_inferencia": ram_mb,
            "cpu_porcentaje": cpu_pct,
            "modelo": self.modelo_ruta.name or str(self.modelo_ruta),
            "dispositivo": self.dispositivo,
        }
        self.ultimas_metricas = metricas
        return _limpiar_salida_modelo(texto), metricas

    def invoke(self, messages: list[BaseMessage], config: Any = None) -> AIMessage:
        del config
        excluidas = set(getattr(self, "herramientas_excluidas", set()) or set())
        tools_activas = [t for t in self._tools if t.name not in excluidas]
        mapa_activo = {t.name: t for t in tools_activas}
        catalogo = formatear_catalogo_herramientas(tools_activas)
        prompt = _mensajes_a_prompt_chatml(messages, catalogo)
        texto, metricas = self._generar_crudo(prompt)

        tc, err = parsear_tool_call_estricto(texto, mapa_activo)
        if tc is not None:
            return AIMessage(
                content="",
                tool_calls=[tc],
                response_metadata={"motor_local": metricas},
            )

        if err is not None:
            prompt_reparacion = (
                f"{prompt}{texto}<|im_end|>\n"
                f"<|im_start|>user\nError de formato en tu JSON ({err}). "
                'Responde ÚNICAMENTE con un JSON válido {"tool_call": {"name": "...", "args": {...}}} '
                "o con texto claro en español sin JSON.<|im_end|>\n<|im_start|>assistant\n"
            )
            texto_rep, metricas_rep = self._generar_crudo(prompt_reparacion)
            tc_rep, err_rep = parsear_tool_call_estricto(texto_rep, mapa_activo)
            metricas_final = {
                **metricas_rep,
                "recuperacion_json": True,
                "latencia_ms": round(
                    float(metricas["latencia_ms"] or 0.0) + float(metricas_rep["latencia_ms"] or 0.0), 2
                ),
            }
            self.ultimas_metricas = metricas_final
            if tc_rep is not None:
                return AIMessage(
                    content="",
                    tool_calls=[tc_rep],
                    response_metadata={"motor_local": metricas_final},
                )
            if err_rep is None and texto_rep:
                return AIMessage(
                    content=texto_rep,
                    response_metadata={"motor_local": metricas_final},
                )
            return AIMessage(
                content="Disculpa, no pude interpretar correctamente la consulta interna. ¿Puedes indicarme de nuevo qué deseas ordenar o consultar?",
                response_metadata={"motor_local": metricas_final, "json_invalido": err_rep},
            )

        return AIMessage(
            content=texto or "Quedo a tus órdenes en Pizzería La Fogata.",
            response_metadata={"motor_local": metricas},
        )
