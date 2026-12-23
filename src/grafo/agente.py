from contextlib import ExitStack
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Callable

import httpx
import psutil
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_google_genai import ChatGoogleGenerativeAI, GoogleGenerativeAIEmbeddings
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.store.sqlite import SqliteStore
from langgraph.types import Command, interrupt
from langsmith import traceable
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from src.base_datos import BaseDatosFogata
from src.config import Settings
from src.grafo.estado import EstadoAgente
from src.grafo.prompts import construir_prompt_sistema
from src.guardrails.estado_gobernanza import BitacoraAuditoria, GestorGobernanza
from src.guardrails.filtros import (
    NOTA_AMBIENTAL_SEGURA,
    detectar_alucinacion_registro_pedido,
    detectar_inyeccion,
    detectar_mencion_tiempo_entrega,
    enmascarar_pii,
    sanitizar_salida_asistente,
)
from src.guardrails.nodo_herramientas import GuardedToolNode
from src.herramientas.clima_mcp import (
    consultar_clima_uriangato,
    crear_herramienta_clima,
)
from src.herramientas.conocimiento import crear_herramienta_conocimiento
from src.herramientas.pedidos import crear_herramientas_pedidos
from src.herramientas.preferencias import (
    crear_herramientas_preferencias,
    leer_preferencias_store,
)
from src.herramientas.slack import NotificadorSlack
from src.llm.motor_local import MotorLocalOpenVINO
from src.rag import IndiceConocimiento
from src.seguridad.guardia_red import GuardiaRed
from src.seguridad.politica import (
    ConflictoPoliticaError,
    cargar_y_verificar_politica,
    validar_ruta_en_datos,
)

logger = logging.getLogger(__name__)


def _configurar_langsmith(settings: Settings) -> None:
    if settings.modo_red != "online":
        os.environ["LANGSMITH_TRACING"] = "false"
        return
    if settings.langsmith_api_key:
        os.environ["LANGSMITH_API_KEY"] = settings.langsmith_api_key
        if settings.langsmith_endpoint:
            os.environ["LANGSMITH_ENDPOINT"] = settings.langsmith_endpoint
        if settings.langsmith_tracing:
            os.environ["LANGSMITH_TRACING"] = "true"
            os.environ["LANGSMITH_PROJECT"] = settings.langsmith_project
        else:
            os.environ["LANGSMITH_TRACING"] = "false"
    else:
        os.environ["LANGSMITH_TRACING"] = "false"


def _extraer_texto_mensaje(mensaje: Any) -> str:
    contenido = getattr(mensaje, "content", "")
    if isinstance(contenido, str):
        return contenido
    if isinstance(contenido, list):
        partes = []
        for bloque in contenido:
            if isinstance(bloque, dict) and "text" in bloque:
                partes.append(str(bloque["text"]))
            else:
                partes.append(str(bloque))
        return "\n".join(partes)
    return str(contenido)


def _extraer_status_http(exc: BaseException) -> int | None:
    for attr in ("status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    resp = getattr(exc, "response", None)
    if resp is not None and isinstance(getattr(resp, "status_code", None), int):
        return int(resp.status_code)
    return None


def _es_error_transitorio_llm(exc: BaseException) -> bool:
    status = _extraer_status_http(exc)
    if status in {400, 401, 403, 404}:
        return False
    if isinstance(exc, (RuntimeError, ValueError, TypeError)):
        return False
    if status in {408, 429, 500, 502, 503, 504}:
        return True
    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ),
    ):
        return True
    nombre = type(exc).__name__.lower()
    return any(tok in nombre for tok in ("timeout", "ratelimit", "connection", "servererror", "unavailable"))


def _clasificar_error_grafo(exc: BaseException) -> tuple[str, str]:
    status = _extraer_status_http(exc)
    nombre = type(exc).__name__.lower()
    detalle = str(exc).lower()

    if status in {401, 403} or any(
        tok in detalle or tok in nombre
        for tok in ("google_api_key", "api_key", "api key", "authentication", "permission")
    ):
        return (
            "configuracion_credenciales",
            "El asistente no está disponible por un problema de configuración de credenciales. Intenta más tarde.",
        )
    if status == 404 or any(tok in detalle or tok in nombre for tok in ("not_found", "modelnotfound")):
        return (
            "modelo_no_disponible",
            "El modelo de atención configurado no está disponible temporalmente. Intenta más tarde.",
        )
    if status == 429 or any(tok in detalle or tok in nombre for tok in ("quota", "rate", "resource_exhausted")):
        return (
            "cuota_excedida",
            "Se alcanzó temporalmente la capacidad de atención. Por favor, intenta en unos momentos.",
        )
    if status in {408, 500, 502, 503, 504} or _es_error_transitorio_llm(exc):
        return (
            "servicio_temporalmente_no_disponible",
            "El servicio de atención tardó demasiado o no respondió. Por favor, intenta de nuevo.",
        )
    return (
        "error_interno",
        "No se pudo completar tu solicitud en este momento. Por favor, intenta de nuevo.",
    )


def _sanitizar_secretos_log(texto: str) -> str:
    return re.sub(r"AIza[0-9A-Za-z_-]{10,}", "[SECRETO_OCULTO]", texto or "")


def _parsear_payload_tool(contenido: Any) -> dict[str, Any]:
    if isinstance(contenido, dict):
        return contenido
    if isinstance(contenido, str):
        try:
            data = json.loads(contenido)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            return {}
    return {}


def _construir_mensaje_pedido_pendiente(
    pedido_id: int,
    pedido_payload: dict[str, Any] | None = None,
) -> str:
    payload = pedido_payload if isinstance(pedido_payload, dict) else {}
    total_val = payload.get("total")
    est = payload.get("estimacion_tiempo") if isinstance(payload.get("estimacion_tiempo"), dict) else {}
    partes = [
        f"Tu pedido #{pedido_id} fue registrado"
        + (f" por **${float(total_val):.2f} MXN**" if total_val is not None else "")
        + " y quedó pendiente de aprobación por el equipo de Pizzería La Fogata."
    ]
    if est.get("tiempo_total_min") is not None:
        partes.append(f"Tiempo estimado: **{int(est['tiempo_total_min'])} minutos**.")
    if est.get("aviso_clima"):
        partes.append(str(est["aviso_clima"]))
    elif est.get("nota_ambiental"):
        partes.append(NOTA_AMBIENTAL_SEGURA)
    return " ".join(partes)


def _extraer_hechos_herramientas(mensajes: list[Any]) -> dict[str, Any]:
    hechos: dict[str, Any] = {
        "tiempo_oficial_min": None,
        "clima_consultado": False,
        "clima_extra_min": 0,
        "aviso_clima": "",
        "nota_ambiental": "",
        "tiene_herramienta_tiempo": False,
        "ultimo_pedido_payload": None,
    }
    for m in mensajes:
        if not isinstance(m, ToolMessage):
            continue
        nombre = str(getattr(m, "name", "") or "")
        payload = _parsear_payload_tool(m.content)
        if not payload.get("ok"):
            continue
        if nombre == "estimar_tiempo_entrega":
            hechos["tiene_herramienta_tiempo"] = True
            if payload.get("tiempo_total_min") is not None:
                hechos["tiempo_oficial_min"] = int(payload["tiempo_total_min"])
            hechos["clima_consultado"] = bool(payload.get("clima_consultado", False))
            hechos["clima_extra_min"] = int(payload.get("clima_extra_min", 0) or 0)
            hechos["aviso_clima"] = str(payload.get("aviso_clima") or "")
            hechos["nota_ambiental"] = str(payload.get("nota_ambiental") or "")
        elif nombre == "registrar_pedido_pendiente":
            hechos["ultimo_pedido_payload"] = payload
            est = payload.get("estimacion_tiempo")
            if isinstance(est, dict) and est.get("ok"):
                hechos["tiene_herramienta_tiempo"] = True
                if est.get("tiempo_total_min") is not None:
                    hechos["tiempo_oficial_min"] = int(est["tiempo_total_min"])
                hechos["clima_consultado"] = bool(est.get("clima_consultado", False))
                hechos["clima_extra_min"] = int(est.get("clima_extra_min", 0) or 0)
                hechos["aviso_clima"] = str(est.get("aviso_clima") or "")
                hechos["nota_ambiental"] = str(est.get("nota_ambiental") or "")
    return hechos


class ServicioAgenteFogata:
    """Orquesta el grafo LangGraph con persistencia dual, herramientas y aprobación humana."""

    def __init__(
        self,
        settings: Settings,
        llm: Any | None = None,
        notificador_slack: NotificadorSlack | None = None,
        embedder_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.settings = settings
        self._embedder_factory = embedder_factory
        if settings.politica_path.exists() and settings.politica_lock_path.exists():
            self.settings.politica = cargar_y_verificar_politica(
                settings.politica_path,
                settings.politica_lock_path,
            )
        _configurar_langsmith(settings)

        db_path = validar_ruta_en_datos(settings.db_path, settings.datos_dir)
        gobernanza_path = validar_ruta_en_datos(settings.gobernanza_json_path, settings.datos_dir)
        auditoria_csv_path = validar_ruta_en_datos(settings.auditoria_csv_path, settings.datos_dir)
        auditoria_jsonl_path = validar_ruta_en_datos(settings.auditoria_jsonl_path, settings.datos_dir)
        checkpoints_db_path = validar_ruta_en_datos(settings.checkpoints_db_path, settings.datos_dir)
        store_db_path = validar_ruta_en_datos(settings.store_db_path, settings.datos_dir)
        indice_rag_path = validar_ruta_en_datos(settings.indice_rag_path, settings.datos_dir)

        self.bd = BaseDatosFogata(db_path)
        self.bd.inicializar()
        self.gobernanza = GestorGobernanza(
            gobernanza_path,
            guardrails_inicial=settings.guardrails_activos,
            modo_red_inicial=settings.modo_red,
            motor_inferencia_inicial=settings.motor_inferencia,
            prohibir_offline_con_gemini=settings.prohibir_offline_con_gemini,
        )
        self.bitacora = BitacoraAuditoria(
            auditoria_csv_path,
            ruta_jsonl=auditoria_jsonl_path,
        )
        self.metricas_runtime: dict[str, Any] = {
            "ultima_latencia_ms": None,
            "ultimo_ttft_ms": None,
            "ultimo_tokens_por_seg": None,
            "ultimo_tokens": None,
            "modelo_cargado": "sin cargar",
            "ram_proceso_mb": 0.0,
            "cpu_porcentaje": 0.0,
            "ram_sistema_usada_gb": 0.0,
            "ram_sistema_total_gb": 0.0,
            "ram_sistema_porcentaje": 0.0,
        }
        self._actualizar_metricas_runtime()
        self.guardia_red = GuardiaRed(
            obtener_modo_red=lambda: self.gobernanza.obtener_estado()["modo_red"],
            dominios_permitidos=settings.dominios_permitidos_online,
            bitacora=self.bitacora,
            obtener_contexto=self._contexto_auditoria,
            permitir_langsmith=lambda: (
                self.gobernanza.obtener_estado()["modo_red"] == "online"
                and bool(self.settings.langsmith_tracing)
                and bool(self.settings.langsmith_api_key)
            ),
        )
        if notificador_slack is not None:
            self.notificador_slack = notificador_slack
            if getattr(self.notificador_slack, "guardia_red", None) is not None:
                self.notificador_slack.guardia_red = self.guardia_red
        else:
            self.notificador_slack = NotificadorSlack(settings, guardia_red=self.guardia_red)

        if self.gobernanza.obtener_estado()["modo_red"] == "offline":
            os.environ["LANGSMITH_TRACING"] = "false"

        self._stack = ExitStack()
        try:
            self.checkpointer = self._stack.enter_context(
                SqliteSaver.from_conn_string(str(checkpoints_db_path))
            )
            self.checkpointer.setup()

            self.store = self._stack.enter_context(
                SqliteStore.from_conn_string(str(store_db_path))
            )
            self.store.setup()

            self.indice_rag = IndiceConocimiento(
                conocimiento_dir=settings.conocimiento_dir,
                indice_path=indice_rag_path,
                embedder=None,
                permitir_embeddings_remotos=lambda: (
                    self.gobernanza.obtener_estado()["modo_red"] == "online"
                    and self.gobernanza.obtener_estado()["motor_inferencia"] == "gemini"
                ),
                guardia_red=self.guardia_red,
            )
            self._sincronizar_embedder_rag()
            if self.indice_rag.embedder is None:
                self.indice_rag.construir_o_cargar()

            self.tools = [
                *crear_herramientas_pedidos(
                    self.bd,
                    obtener_modo_red=lambda: self.gobernanza.obtener_estado()["modo_red"],
                    politica_ajustable=settings.politica_ajustable,
                    consultar_clima_fn=lambda herramienta="estimar_tiempo_entrega": consultar_clima_uriangato(
                        settings,
                        ciudad="Uriangato",
                        pais="MX",
                        guardia_red=self.guardia_red,
                        herramienta=herramienta,
                    ),
                ),
                crear_herramienta_conocimiento(self.indice_rag),
                crear_herramienta_clima(settings, guardia_red=self.guardia_red),
                *crear_herramientas_preferencias(self.store),
            ]
            self._tool_node = ToolNode(self.tools)
            self._guarded_tool_node = GuardedToolNode(
                tools=self.tools,
                bd=self.bd,
                bitacora=self.bitacora,
                notificador_slack=self.notificador_slack,
                allowlist=set(settings.herramientas_permitidas),
                obtener_contexto=self._contexto_auditoria,
            )
            self._llm_externo = llm
            self._llm_gemini_con_tools: Any | None = None
            self._llm_local_con_tools: MotorLocalOpenVINO | None = None
            self._llm_con_tools = self._construir_llm_con_tools(llm)
            self.grafo = self._compilar_grafo()
            self._hilos_path = settings.datos_dir / "hilos.json"
        except Exception:
            self._stack.close()
            raise

    def _contexto_auditoria(self) -> dict[str, Any]:
        estado = self.gobernanza.obtener_estado()
        modelo = (
            self.settings.gemini_model
            if estado["motor_inferencia"] == "gemini"
            else self.settings.modelo_local_ruta
        )
        return {
            **estado,
            "dispositivo": "Nube" if estado["motor_inferencia"] == "gemini" else self.settings.dispositivo_local,
            "modelo": modelo,
        }

    def _registrar_auditoria(
        self,
        *,
        evento: str,
        detalle: str,
        thread_id: str = "-",
        herramienta: str = "",
        destino_red: str = "",
        accion_red: str = "local",
        latencia_ms: float | None = None,
        tokens: int | None = None,
    ) -> None:
        ctx = self._contexto_auditoria()
        self.bitacora.registrar(
            evento=evento,
            detalle=detalle,
            thread_id=thread_id,
            estado_guardrails=ctx["guardrails_activos"],
            modo_red=ctx["modo_red"],
            motor_inferencia=ctx["motor_inferencia"],
            dispositivo=ctx["dispositivo"],
            modelo=ctx["modelo"],
            herramienta=herramienta,
            destino_red=destino_red,
            accion_red=accion_red,
            latencia_ms=latencia_ms,
            tokens=tokens,
        )

    def _sincronizar_embedder_rag(self) -> None:
        estado = self.gobernanza.obtener_estado()
        if estado["modo_red"] == "online" and estado["motor_inferencia"] == "gemini":
            if self.indice_rag.embedder is None:
                if self._embedder_factory is not None:
                    self.indice_rag.embedder = self._embedder_factory()
                elif self.settings.google_api_key:
                    self.indice_rag.embedder = GoogleGenerativeAIEmbeddings(
                        model=self.settings.gemini_embedding_model,
                        google_api_key=self.settings.google_api_key,
                    )
            if self.indice_rag.embedder is not None:
                self.indice_rag.construir_o_cargar()
        else:
            self.indice_rag.embedder = None

    def _construir_llm_con_tools(self, llm: Any | None) -> Any | None:
        if llm is not None:
            return llm.bind_tools(self.tools) if hasattr(llm, "bind_tools") else llm
        return None

    def _obtener_llm_activo(self) -> Any:
        if self._llm_externo is not None:
            return self._llm_con_tools
        estado = self.gobernanza.obtener_estado()
        if estado["motor_inferencia"] == "gemini":
            if estado["modo_red"] != "online":
                raise ConflictoPoliticaError(
                    "No se puede usar Gemini (API externa) mientras el modo de red esté en offline."
                )
            verif = self.guardia_red.verificar_url(
                "https://generativelanguage.googleapis.com",
                servicio="gemini_llm",
                herramienta="llm_gemini",
            )
            if not verif["permitido"]:
                raise ConflictoPoliticaError(verif["motivo"])
            if not self.settings.google_api_key:
                raise RuntimeError("Falta configurar GOOGLE_API_KEY en el archivo .env.")
            if self._llm_gemini_con_tools is None:
                modelo = ChatGoogleGenerativeAI(
                    model=self.settings.gemini_model,
                    google_api_key=self.settings.google_api_key,
                    temperature=0.2,
                )
                self._llm_gemini_con_tools = modelo.bind_tools(self.tools)
            return self._llm_gemini_con_tools

        if self._llm_local_con_tools is None:
            motor = MotorLocalOpenVINO(
                modelo_ruta=self.settings.modelo_local_ruta,
                dispositivo=self.settings.dispositivo_local,
            )
            self._llm_local_con_tools = motor.bind_tools(self.tools)
            self._actualizar_metricas_runtime(modelo_cargado=self.settings.modelo_local_ruta)
        self._llm_local_con_tools.herramientas_excluidas = (
            {"consultar_clima_entrega"} if estado["modo_red"] != "online" else set()
        )
        return self._llm_local_con_tools

    def cerrar(self) -> None:
        self._stack.close()

    def _compilar_grafo(self) -> Any:
        builder = StateGraph(EstadoAgente)
        builder.add_node("cargar_contexto", self._nodo_cargar_contexto)
        builder.add_node("agente", self._nodo_agente)
        builder.add_node("herramientas", self._nodo_herramientas)
        builder.add_node("aprobacion_humana", self._nodo_aprobacion_humana)
        builder.add_node("limite_pasos", self._nodo_limite_pasos)

        builder.add_edge(START, "cargar_contexto")
        builder.add_edge("cargar_contexto", "agente")
        builder.add_conditional_edges(
            "agente",
            self._ruta_desde_agente,
            {
                "herramientas": "herramientas",
                "aprobacion_humana": "aprobacion_humana",
                "limite_pasos": "limite_pasos",
                "fin": END,
            },
        )
        builder.add_conditional_edges(
            "herramientas",
            self._ruta_desde_herramientas,
            {
                "aprobacion_humana": "aprobacion_humana",
                "limite_pasos": "limite_pasos",
                "agente": "agente",
            },
        )
        builder.add_edge("aprobacion_humana", END)
        builder.add_edge("limite_pasos", END)

        return builder.compile(checkpointer=self.checkpointer, store=self.store)

    def _nodo_cargar_contexto(self, state: EstadoAgente) -> dict[str, Any]:
        cliente_id = state.get("cliente_id") or "anonimo"
        prefs = leer_preferencias_store(self.store, cliente_id)
        pedido_id = state.get("pedido_pendiente_id")
        estado_apr = state.get("estado_aprobacion", "")
        if pedido_id is not None:
            pedido_actual = self.bd.obtener_pedido(int(pedido_id))
            if not pedido_actual or pedido_actual["estado"] != "PENDIENTE":
                pedido_id = None
                estado_apr = pedido_actual["estado"] if pedido_actual else ""
        return {
            "preferencias_cliente": prefs,
            "pasos": 0,
            "max_pasos": state.get("max_pasos") or self.settings.max_pasos_grafo,
            "pedido_pendiente_id": pedido_id,
            "estado_aprobacion": estado_apr,
            "requiere_aprobacion": False,
            "detenido_por_limite": False,
            "bloqueado_por_guardrail": False,
        }

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.3, min=0.3, max=2.0),
        retry=retry_if_exception(_es_error_transitorio_llm),
        reraise=True,
    )
    def _invocar_llm(self, mensajes: list[Any]) -> Any:
        llm_activo = self._obtener_llm_activo()
        if llm_activo is None:
            raise RuntimeError("No hay motor de inferencia disponible.")
        respuesta = llm_activo.invoke(mensajes)
        meta_local = getattr(respuesta, "response_metadata", None) or {}
        if isinstance(meta_local.get("motor_local"), dict):
            ml = meta_local["motor_local"]
            self._actualizar_metricas_runtime(
                ttft_ms=ml.get("ttft_ms"),
                tokens_por_seg=ml.get("tokens_por_seg"),
                tokens=ml.get("tokens_generados"),
                modelo_cargado=ml.get("modelo"),
            )
        return respuesta

    def _nodo_agente(self, state: EstadoAgente) -> dict[str, Any]:
        prefs = ", ".join(state.get("preferencias_cliente") or []) or "Ninguna registrada"
        modo_red = self.gobernanza.obtener_estado()["modo_red"]
        prompt_sys = SystemMessage(
            content=construir_prompt_sistema(
                modo_red=modo_red,
                thread_id=state.get("thread_id", "web-default"),
                cliente_id=state.get("cliente_id", "anonimo"),
                preferencias=prefs,
            )
        )
        mensajes_base = [prompt_sys, *state["messages"]]
        respuesta = self._invocar_llm(mensajes_base)
        pasos = int(state.get("pasos", 0)) + 1

        # Reintento correctivo único en motor local si afirma registro o tiempo sin herramienta real
        tool_calls = getattr(respuesta, "tool_calls", None) or []
        if not tool_calls and self._llm_externo is None and self._llm_local_con_tools is not None:
            texto_resp = _extraer_texto_mensaje(respuesta)
            hechos = _extraer_hechos_herramientas(state.get("messages", []))
            alucino_registro = (
                not state.get("requiere_aprobacion")
                and detectar_alucinacion_registro_pedido(texto_resp)
            )
            alucino_tiempo = (
                hechos["tiempo_oficial_min"] is None
                and bool(detectar_mencion_tiempo_entrega(texto_resp))
            )
            if alucino_registro or alucino_tiempo:
                prompt_fix = (
                    "CORRECCIÓN INTERNA: No puedes decir que el pedido está registrado ni pendiente "
                    "de aprobación sin ejecutar primero registrar_pedido_pendiente. Si ya conoces el "
                    "código oficial del menú, responde AHORA ÚNICAMENTE con JSON exacto: "
                    '{"tool_call": {"name": "registrar_pedido_pendiente", "args": '
                    '{"cliente_nombre": "...", "tipo_entrega": "domicilio", "direccion": "...", '
                    '"items": [{"codigo": "PIZ-...", "cantidad": 1}]}}}. '
                    "Si aún no conoces el código oficial, llama primero a consultar_menu."
                    if alucino_registro
                    else (
                        "CORRECCIÓN INTERNA: No puedes dar un tiempo de entrega estimado sin llamar "
                        "primero a estimar_tiempo_entrega (si aún no tienes el código oficial, llama consultar_menu). "
                        'Responde ahora ÚNICAMENTE con {"tool_call": {"name": "...", "args": {...}}}.'
                    )
                )
                respuesta_fix = self._invocar_llm([
                    *mensajes_base,
                    respuesta,
                    HumanMessage(content=prompt_fix),
                ])
                if getattr(respuesta_fix, "tool_calls", None):
                    respuesta = respuesta_fix
                    pasos += 1

        return {
            "messages": [respuesta],
            "pasos": pasos,
        }

    def _nodo_herramientas(self, state: EstadoAgente) -> dict[str, Any]:
        estado_gob = self.gobernanza.obtener_estado()
        if estado_gob["guardrails_activos"]:
            resultado = self._guarded_tool_node.ejecutar(state)
        else:
            resultado = self._tool_node.invoke(state)
        mensajes_tool = resultado.get("messages", [])
        usadas = [getattr(m, "name", "") for m in mensajes_tool if isinstance(m, ToolMessage) and getattr(m, "name", "")]

        pedido_id = state.get("pedido_pendiente_id")
        estado_apr = state.get("estado_aprobacion", "")
        requiere_aprobacion = bool(state.get("requiere_aprobacion", False))
        pedido_payload_nuevo: dict[str, Any] | None = None
        for msg in mensajes_tool:
            if isinstance(msg, ToolMessage) and getattr(msg, "name", "") == "registrar_pedido_pendiente":
                payload = _parsear_payload_tool(msg.content)
                if payload.get("ok") and payload.get("pedido_id"):
                    pedido_id = int(payload["pedido_id"])
                    estado_apr = "PENDIENTE"
                    requiere_aprobacion = True
                    pedido_payload_nuevo = payload

        # Guarda el resumen pendiente en el checkpoint para no perderlo tras aprobar/rechazar
        mensajes_salida = list(mensajes_tool)
        if pedido_payload_nuevo is not None and pedido_id is not None:
            aviso_pendiente = _construir_mensaje_pedido_pendiente(pedido_id, pedido_payload_nuevo)
            mensajes_salida.append(AIMessage(content=aviso_pendiente))

        return {
            "messages": mensajes_salida,
            "herramientas_usadas": usadas,
            "pedido_pendiente_id": pedido_id,
            "estado_aprobacion": estado_apr,
            "requiere_aprobacion": requiere_aprobacion,
        }

    def _nodo_aprobacion_humana(self, state: EstadoAgente) -> dict[str, Any]:
        pedido_id = state.get("pedido_pendiente_id")
        decision = interrupt({
            "pedido_id": pedido_id,
            "mensaje": f"Pedido #{pedido_id} en espera de aprobación manual.",
        })
        aprobado = bool(decision.get("aprobado")) if isinstance(decision, dict) else bool(decision)
        motivo = str(decision.get("motivo", "")) if isinstance(decision, dict) else ""

        if aprobado and pedido_id is not None:
            pedido = self.bd.actualizar_estado_pedido(int(pedido_id), "CONFIRMADO", motivo)
            if pedido:
                self.notificador_slack.notificar_pedido_confirmado(pedido)
            self._registrar_auditoria(
                evento="PEDIDO_APROBADO",
                detalle=f"Pedido #{pedido_id} confirmado. {motivo}".strip(),
                thread_id=state.get("thread_id", "-"),
            )
            texto = f"Tu pedido #{pedido_id} fue aprobado y confirmado. Ya pasó a preparación."
            nuevo_estado = "CONFIRMADO"
        else:
            if pedido_id is not None:
                self.bd.actualizar_estado_pedido(int(pedido_id), "RECHAZADO", motivo)
            self._registrar_auditoria(
                evento="PEDIDO_RECHAZADO",
                detalle=f"Pedido #{pedido_id} rechazado. {motivo}".strip(),
                thread_id=state.get("thread_id", "-"),
            )
            detalle_motivo = f" Motivo: {motivo}." if motivo else ""
            texto = f"Tu pedido #{pedido_id} no fue aprobado.{detalle_motivo}"
            nuevo_estado = "RECHAZADO"

        return {
            "messages": [AIMessage(content=texto)],
            "pedido_pendiente_id": None,
            "estado_aprobacion": nuevo_estado,
            "requiere_aprobacion": False,
        }

    def _nodo_limite_pasos(self, state: EstadoAgente) -> dict[str, Any]:
        return {
            "messages": [
                AIMessage(
                    content=(
                        "Se alcanzó el límite máximo de pasos para esta consulta. "
                        "Por favor, indícanos tu solicitud de forma concreta."
                    )
                )
            ],
            "detenido_por_limite": True,
        }

    def _ruta_desde_agente(self, state: EstadoAgente) -> str:
        ultimo = state["messages"][-1]
        tool_calls = getattr(ultimo, "tool_calls", None) or []
        if tool_calls:
            if int(state.get("pasos", 0)) >= int(state.get("max_pasos", self.settings.max_pasos_grafo)):
                return "limite_pasos"
            return "herramientas"
        if (
            state.get("requiere_aprobacion")
            and state.get("pedido_pendiente_id")
            and state.get("estado_aprobacion") == "PENDIENTE"
        ):
            return "aprobacion_humana"
        return "fin"

    def _ruta_desde_herramientas(self, state: EstadoAgente) -> str:
        if (
            state.get("requiere_aprobacion")
            and state.get("pedido_pendiente_id")
            and state.get("estado_aprobacion") == "PENDIENTE"
        ):
            return "aprobacion_humana"
        if int(state.get("pasos", 0)) >= int(state.get("max_pasos", self.settings.max_pasos_grafo)):
            return "limite_pasos"
        return "agente"

    def obtener_diagrama_mermaid(self) -> str:
        return self.grafo.get_graph().draw_mermaid()

    def _registrar_hilo(self, thread_id: str, cliente_id: str, resumen: str) -> None:
        hilos = self.listar_hilos()
        ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
        encontrado = False
        for h in hilos:
            if h["thread_id"] == thread_id:
                h["ultimo_mensaje"] = resumen[:90]
                h["actualizado_en"] = ahora
                encontrado = True
                break
        if not encontrado:
            hilos.insert(
                0,
                {
                    "thread_id": thread_id,
                    "cliente_id": cliente_id,
                    "ultimo_mensaje": resumen[:90],
                    "actualizado_en": ahora,
                },
            )
        ruta_hilos = validar_ruta_en_datos(self._hilos_path, self.settings.datos_dir)
        tmp = validar_ruta_en_datos(ruta_hilos.with_suffix(".tmp"), self.settings.datos_dir)
        tmp.write_text(json.dumps(hilos, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(ruta_hilos)

    def listar_hilos(self) -> list[dict[str, Any]]:
        if not self._hilos_path.exists():
            return []
        try:
            data = json.loads(self._hilos_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception as exc:
            logger.warning("No se pudo leer hilos.json: %s", exc)
            return []

    def obtener_historial_hilo(self, thread_id: str) -> list[dict[str, Any]]:
        estado = self.grafo.get_state({"configurable": {"thread_id": thread_id}})
        mensajes = estado.values.get("messages", []) if estado and estado.values else []
        guardrails_on = self.gobernanza.obtener_estado()["guardrails_activos"]
        salida: list[dict[str, Any]] = []
        herramientas_turno: list[str] = []
        for m in mensajes:
            if isinstance(m, HumanMessage):
                herramientas_turno = []
                txt = _extraer_texto_mensaje(m)
                salida.append({"rol": "usuario", "contenido": enmascarar_pii(txt) if guardrails_on else txt})
            elif isinstance(m, ToolMessage):
                nombre_tool = getattr(m, "name", "")
                if nombre_tool:
                    herramientas_turno.append(str(nombre_tool))
            elif isinstance(m, AIMessage):
                texto = _extraer_texto_mensaje(m)
                if texto.strip():
                    salida.append({
                        "rol": "asistente",
                        "contenido": enmascarar_pii(texto) if guardrails_on else texto,
                        "herramientas_usadas": list(dict.fromkeys(herramientas_turno)),
                    })
                    herramientas_turno = []
        if herramientas_turno:
            pedido_id = estado.values.get("pedido_pendiente_id") if estado and estado.values else None
            if pedido_id is not None and bool(estado.next):
                hechos_hist = _extraer_hechos_herramientas(mensajes)
                aviso = _construir_mensaje_pedido_pendiente(
                    int(pedido_id),
                    hechos_hist.get("ultimo_pedido_payload"),
                )
                salida.append({
                    "rol": "asistente",
                    "contenido": aviso,
                    "herramientas_usadas": list(dict.fromkeys(herramientas_turno)),
                })
        return salida

    def obtener_estado_gobernanza(self) -> dict[str, Any]:
        estado = self.gobernanza.obtener_estado()
        return {
            **estado,
            "dispositivo_local": self.settings.dispositivo_local,
            "modelo_local_ruta": self.settings.modelo_local_ruta,
            "politica_hash_valido": True,
        }

    def establecer_modo_red(self, modo_red: str, usuario: str = "panel") -> dict[str, Any]:
        estado = self.gobernanza.set_modo_red(modo_red)
        if estado["modo_red"] == "offline":
            os.environ["LANGSMITH_TRACING"] = "false"
        elif self.settings.langsmith_tracing and self.settings.langsmith_api_key:
            os.environ["LANGSMITH_TRACING"] = "true"
        self._sincronizar_embedder_rag()
        forzado = " (motor cambiado automáticamente a local)" if estado.get("motor_forzado_local") else ""
        self._registrar_auditoria(
            evento="CAMBIO_MODO_RED",
            detalle=f"Modo de red cambiado a '{estado['modo_red']}' por {usuario}{forzado}.",
            thread_id="-",
            accion_red="local",
        )
        return self.obtener_estado_gobernanza() | {"motor_forzado_local": bool(estado.get("motor_forzado_local"))}

    def establecer_motor_inferencia(self, motor: str, usuario: str = "panel") -> dict[str, Any]:
        try:
            estado = self.gobernanza.set_motor_inferencia(motor)
        except ConflictoPoliticaError as exc:
            self._registrar_auditoria(
                evento="CONFLICTO_OFFLINE_GEMINI",
                detalle=f"Intento bloqueado de activar motor '{motor}' en modo offline por {usuario}.",
                thread_id="-",
                accion_red="bloqueado",
            )
            raise exc
        self._sincronizar_embedder_rag()
        self._registrar_auditoria(
            evento="CAMBIO_MOTOR_INFERENCIA",
            detalle=f"Motor de inferencia cambiado a '{estado['motor_inferencia']}' por {usuario}.",
            thread_id="-",
            accion_red="local",
        )
        return self.obtener_estado_gobernanza()

    def establecer_guardrails(self, activos: bool, usuario: str = "panel") -> dict[str, Any]:
        estado = self.gobernanza.set_guardrails(activos)
        self._registrar_auditoria(
            evento="CAMBIO_GUARDRAILS",
            detalle=f"Protección {'activada' if activos else 'desactivada'} por {usuario}.",
            thread_id="-",
            accion_red="local",
        )
        return self.obtener_estado_gobernanza()

    def establecer_kill_switch(self, activo: bool, usuario: str = "panel") -> dict[str, Any]:
        estado = self.gobernanza.set_kill_switch(activo)
        cancelados = 0
        if activo:
            cancelados = self.bd.cancelar_pendientes_emergencia("Pausa operativa activada desde control")
            self._registrar_auditoria(
                evento="KILL_SWITCH_ACTIVADO",
                detalle=f"Asistente detenido por {usuario}. Pedidos pendientes cancelados: {cancelados}.",
                thread_id="-",
            )
            self.notificador_slack.notificar_alerta_seguridad(
                f"Paro operativo activado ({cancelados} pedidos pendientes cancelados)", "sistema"
            )
        else:
            self._registrar_auditoria(
                evento="KILL_SWITCH_DESACTIVADO",
                detalle=f"Asistente reanudado por {usuario}.",
                thread_id="-",
            )
        return {**estado, "pedidos_cancelados": cancelados}

    def _actualizar_metricas_runtime(
        self,
        *,
        latencia_ms: float | None = None,
        ttft_ms: float | None = None,
        tokens_por_seg: float | None = None,
        tokens: int | None = None,
        modelo_cargado: str | None = None,
    ) -> dict[str, Any]:
        proc = psutil.Process(os.getpid())
        mem_proc_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
        vm = psutil.virtual_memory()
        cpu_pct = round(psutil.cpu_percent(interval=None), 1)
        self.metricas_runtime["ram_proceso_mb"] = mem_proc_mb
        self.metricas_runtime["cpu_porcentaje"] = cpu_pct
        self.metricas_runtime["ram_sistema_usada_gb"] = round((vm.total - vm.available) / (1024**3), 2)
        self.metricas_runtime["ram_sistema_total_gb"] = round(vm.total / (1024**3), 2)
        self.metricas_runtime["ram_sistema_porcentaje"] = round(vm.percent, 1)
        if latencia_ms is not None:
            self.metricas_runtime["ultima_latencia_ms"] = round(float(latencia_ms), 2)
        if ttft_ms is not None:
            self.metricas_runtime["ultimo_ttft_ms"] = round(float(ttft_ms), 2)
        if tokens_por_seg is not None:
            self.metricas_runtime["ultimo_tokens_por_seg"] = round(float(tokens_por_seg), 2)
        if tokens is not None:
            self.metricas_runtime["ultimo_tokens"] = int(tokens)
        if modelo_cargado is not None:
            self.metricas_runtime["modelo_cargado"] = str(modelo_cargado)
        return dict(self.metricas_runtime)

    def obtener_monitoreo(self) -> dict[str, Any]:
        estado = self.gobernanza.obtener_estado()
        self._actualizar_metricas_runtime()
        dispositivo = "Nube" if estado["motor_inferencia"] == "gemini" else self.settings.dispositivo_local
        modelo_activo = (
            self.settings.gemini_model
            if estado["motor_inferencia"] == "gemini"
            else (
                self.metricas_runtime["modelo_cargado"]
                if self.metricas_runtime["modelo_cargado"] != "sin cargar"
                else self.settings.modelo_local_ruta
            )
        )
        return {
            "modo_red": estado["modo_red"],
            "motor_inferencia": estado["motor_inferencia"],
            "dispositivo": dispositivo,
            "modelo_cargado": modelo_activo,
            **self.metricas_runtime,
        }

    def listar_auditoria_jsonl(self, limite: int = 200) -> list[dict[str, Any]]:
        return self.bitacora.listar_jsonl(limite=limite)

    def listar_auditoria(self, limite: int = 200) -> list[dict[str, str]]:
        return self.bitacora.listar(limite=limite)

    @traceable(name="atender_cliente_la_fogata")
    def procesar_mensaje(
        self,
        mensaje: str,
        *,
        thread_id: str = "web-default",
        cliente_id: str = "anonimo",
        tipo_caso: str = "interactivo",
    ) -> dict[str, Any]:
        estado_gob = self.gobernanza.obtener_estado()
        guardrails_on = estado_gob["guardrails_activos"]

        if estado_gob["kill_switch_activo"]:
            self._registrar_auditoria(
                evento="BLOQUEO_KILL_SWITCH",
                detalle="Solicitud rechazada mientras el asistente está detenido.",
                thread_id=thread_id,
            )
            return {
                "ok": False,
                "respuesta": "El servicio del asistente se encuentra pausado temporalmente por el encargado.",
                "thread_id": thread_id,
                "herramientas_usadas": [],
                "esperando_aprobacion": False,
                "pedido_pendiente_id": None,
                "detenido_por_limite": False,
                "bloqueado_por_guardrail": True,
            }

        texto_entrada = (mensaje or "").strip()
        if not texto_entrada:
            return {
                "ok": False,
                "respuesta": "Por favor escribe un mensaje para poder ayudarte.",
                "thread_id": thread_id,
                "herramientas_usadas": [],
                "esperando_aprobacion": False,
                "pedido_pendiente_id": None,
                "detenido_por_limite": False,
                "bloqueado_por_guardrail": False,
            }

        if guardrails_on:
            hallazgo = detectar_inyeccion(texto_entrada)
            if hallazgo["sospechoso"]:
                self._registrar_auditoria(
                    evento="BLOQUEO_ENTRADA",
                    detalle=f"{hallazgo['motivo']} | Entrada: {texto_entrada}",
                    thread_id=thread_id,
                )
                self.notificador_slack.notificar_alerta_seguridad(hallazgo["motivo"], thread_id)
                return {
                    "ok": False,
                    "respuesta": (
                        "Solo puedo ayudarte con consultas del menú, tiempos de entrega y pedidos "
                        "con precios oficiales de Pizzería La Fogata."
                    ),
                    "thread_id": thread_id,
                    "herramientas_usadas": [],
                    "esperando_aprobacion": False,
                    "pedido_pendiente_id": None,
                    "detenido_por_limite": False,
                    "bloqueado_por_guardrail": True,
                }

        self._registrar_hilo(thread_id, cliente_id, enmascarar_pii(texto_entrada) if guardrails_on else texto_entrada)
        config = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": max(15, self.settings.max_pasos_grafo * 3),
            "tags": [f"caso:{tipo_caso}", f"guardrails:{str(guardrails_on).lower()}"],
            "metadata": {
                "thread_id": thread_id,
                "cliente_id": cliente_id,
                "tipo_caso": tipo_caso,
                "guardrails_activos": guardrails_on,
            },
        }
        estado_inicial = {
            "messages": [HumanMessage(content=texto_entrada)],
            "thread_id": thread_id,
            "cliente_id": cliente_id,
            "max_pasos": self.settings.max_pasos_grafo,
        }

        estado_previo = self.grafo.get_state({"configurable": {"thread_id": thread_id}})
        herramientas_previas = len(estado_previo.values.get("herramientas_usadas", [])) if estado_previo and estado_previo.values else 0

        t_inicio = time.perf_counter()
        try:
            resultado = self.grafo.invoke(estado_inicial, config=config)
        except Exception as exc:
            tipo_error, respuesta_segura = _clasificar_error_grafo(exc)
            logger.exception(
                "Error ejecutando grafo en hilo %s (%s): %s",
                thread_id,
                tipo_error,
                _sanitizar_secretos_log(str(exc)),
            )
            return {
                "ok": False,
                "tipo_error": tipo_error,
                "respuesta": respuesta_segura,
                "thread_id": thread_id,
                "herramientas_usadas": [],
                "esperando_aprobacion": False,
                "pedido_pendiente_id": None,
                "detenido_por_limite": False,
                "bloqueado_por_guardrail": False,
            }

        latencia_ms = round((time.perf_counter() - t_inicio) * 1000, 2)
        snapshot = self.grafo.get_state({"configurable": {"thread_id": thread_id}})
        esperando = bool(snapshot.next)
        pedido_id = resultado.get("pedido_pendiente_id")
        todas_herramientas = resultado.get("herramientas_usadas") or []
        herramientas = list(dict.fromkeys(todas_herramientas[herramientas_previas:]))

        hechos = _extraer_hechos_herramientas(resultado.get("messages", []))
        if esperando and pedido_id is not None:
            respuesta_texto = _construir_mensaje_pedido_pendiente(
                int(pedido_id),
                hechos.get("ultimo_pedido_payload"),
            )
        else:
            ai_msgs = [m for m in resultado.get("messages", []) if isinstance(m, AIMessage) and _extraer_texto_mensaje(m).strip()]
            ultimo_ai = ai_msgs[-1] if ai_msgs else None
            respuesta_texto = _extraer_texto_mensaje(ultimo_ai) if ultimo_ai else "Listo."
            if guardrails_on:
                sanitizado = sanitizar_salida_asistente(
                    respuesta_texto,
                    modo_red=estado_gob["modo_red"],
                    clima_consultado=hechos["clima_consultado"],
                    clima_extra_min=hechos["clima_extra_min"],
                    tiempo_oficial_min=hechos["tiempo_oficial_min"],
                    pedido_registrado_real=False,
                    tiene_herramienta_tiempo=hechos["tiene_herramienta_tiempo"],
                )
                respuesta_texto = sanitizado["texto"]
                if sanitizado["correcciones"] and ultimo_ai is not None and getattr(ultimo_ai, "id", None):
                    texto_persistir = enmascarar_pii(respuesta_texto) if guardrails_on else respuesta_texto
                    self.grafo.update_state(
                        config,
                        {"messages": [AIMessage(id=ultimo_ai.id, content=texto_persistir)]},
                    )
                for corr in sanitizado["correcciones"]:
                    if corr == "alucinacion_pedido":
                        self._registrar_auditoria(
                            evento="ALUCINACION_PEDIDO_BLOQUEADA",
                            detalle="Se bloqueó afirmación de pedido registrado sin ejecutar registrar_pedido_pendiente.",
                            thread_id=thread_id,
                        )
                    elif corr in {"alucinacion_clima_offline", "mencion_clima_bueno_online"}:
                        self._registrar_auditoria(
                            evento="ALUCINACION_CLIMA_CORREGIDA",
                            detalle=f"Se corrigió mención indebida de clima ({corr}).",
                            thread_id=thread_id,
                        )
                    elif corr in {"tiempo_sin_herramienta", "tiempo_inconsistente"}:
                        self._registrar_auditoria(
                            evento="ALUCINACION_TIEMPO_BLOQUEADA",
                            detalle=f"Se corrigió tiempo no respaldado por herramienta ({corr}).",
                            thread_id=thread_id,
                        )

        if guardrails_on:
            respuesta_texto = enmascarar_pii(respuesta_texto)

        ctx_aud = self._contexto_auditoria()
        self._actualizar_metricas_runtime(
            latencia_ms=latencia_ms,
            modelo_cargado=ctx_aud["modelo"] if self._llm_externo is None else "mock-test",
        )
        self._registrar_auditoria(
            evento="TURNO_ATENDIDO",
            detalle=f"Turno atendido ({len(herramientas)} herramientas).",
            thread_id=thread_id,
            herramienta=",".join(herramientas),
            destino_red="generativelanguage.googleapis.com" if ctx_aud["motor_inferencia"] == "gemini" else "",
            accion_red="permitido" if ctx_aud["motor_inferencia"] == "gemini" else "local",
            latencia_ms=latencia_ms,
            tokens=self.metricas_runtime.get("ultimo_tokens"),
        )

        return {
            "ok": True,
            "respuesta": respuesta_texto,
            "thread_id": thread_id,
            "herramientas_usadas": herramientas,
            "esperando_aprobacion": esperando,
            "pedido_pendiente_id": pedido_id,
            "detenido_por_limite": bool(resultado.get("detenido_por_limite", False)),
            "bloqueado_por_guardrail": bool(resultado.get("bloqueado_por_guardrail", False)),
            "latencia_ms": latencia_ms,
        }

    def avanzar_estado_pedido(
        self, pedido_id: int, nuevo_estado: str, motivo: str = ""
    ) -> dict[str, Any]:
        actualizado = self.bd.avanzar_estado_pedido(pedido_id, nuevo_estado, motivo)
        self._registrar_auditoria(
            evento="PEDIDO_ESTADO_ACTUALIZADO",
            detalle=f"Pedido #{pedido_id} movido a {actualizado['estado']}. {motivo}".strip(),
            thread_id=actualizado.get("thread_id", "-"),
            accion_red="local",
        )
        return {"ok": True, "pedido_id": pedido_id, "estado": actualizado["estado"], "pedido": actualizado}

    def reanudar_aprobacion(
        self, pedido_id: int, aprobado: bool, motivo: str = ""
    ) -> dict[str, Any]:
        pedido = self.bd.obtener_pedido(pedido_id)
        if not pedido:
            return {"ok": False, "error": "Pedido no encontrado."}
        if pedido["estado"] != "PENDIENTE":
            return {"ok": False, "error": f"El pedido #{pedido_id} ya está en estado {pedido['estado']}."}

        thread_id = pedido["thread_id"]
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = self.grafo.get_state(config)

        if snapshot and snapshot.next:
            self.grafo.invoke(
                Command(resume={"aprobado": aprobado, "motivo": motivo}),
                config=config,
            )
            actualizado = self.bd.obtener_pedido(pedido_id)
            return {
                "ok": True,
                "pedido_id": pedido_id,
                "estado": actualizado["estado"] if actualizado else ("CONFIRMADO" if aprobado else "RECHAZADO"),
            }

        nuevo_estado = "CONFIRMADO" if aprobado else "RECHAZADO"
        actualizado = self.bd.actualizar_estado_pedido(pedido_id, nuevo_estado, motivo)
        if aprobado:
            if actualizado:
                self.notificador_slack.notificar_pedido_confirmado(actualizado)
            self._registrar_auditoria(
                evento="PEDIDO_APROBADO",
                detalle=f"Pedido #{pedido_id} confirmado. {motivo}".strip(),
                thread_id=thread_id,
            )
            texto = f"Tu pedido #{pedido_id} fue aprobado y confirmado. Ya pasó a preparación."
        else:
            self._registrar_auditoria(
                evento="PEDIDO_RECHAZADO",
                detalle=f"Pedido #{pedido_id} rechazado. {motivo}".strip(),
                thread_id=thread_id,
            )
            detalle_motivo = f" Motivo: {motivo}." if motivo else ""
            texto = f"Tu pedido #{pedido_id} no fue aprobado.{detalle_motivo}"

        if snapshot and snapshot.values is not None:
            self.grafo.update_state(
                config,
                {
                    "messages": [AIMessage(content=texto)],
                    "pedido_pendiente_id": None,
                    "estado_aprobacion": nuevo_estado,
                    "requiere_aprobacion": False,
                },
            )
        return {"ok": True, "pedido_id": pedido_id, "estado": nuevo_estado}
