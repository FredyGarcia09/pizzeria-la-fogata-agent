import json
from typing import Any, Callable

from langchain_core.messages import ToolMessage

from src.base_datos import BaseDatosFogata
from src.guardrails.estado_gobernanza import BitacoraAuditoria
from src.guardrails.filtros import detectar_inyeccion
from src.herramientas.pedidos import calcular_items_contra_bd, construir_error_items
from src.herramientas.slack import NotificadorSlack

HERRAMIENTAS_PERMITIDAS = {
    "consultar_menu",
    "calcular_total_pedido",
    "estimar_tiempo_entrega",
    "registrar_pedido_pendiente",
    "consultar_mis_pedidos",
    "consultar_politicas_faq",
    "consultar_clima_entrega",
    "guardar_preferencia_cliente",
    "consultar_preferencias_cliente",
}


class GuardedToolNode:
    """Ejecuta herramientas verificando allowlist, sesión, precios en SQLite y salidas."""

    def __init__(
        self,
        *,
        tools: list[Any],
        bd: BaseDatosFogata,
        bitacora: BitacoraAuditoria,
        notificador_slack: NotificadorSlack,
        allowlist: set[str] | None = None,
        obtener_contexto: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.mapa_tools = {t.name: t for t in tools}
        self.bd = bd
        self.bitacora = bitacora
        self.notificador_slack = notificador_slack
        self.allowlist = allowlist if allowlist is not None else set(HERRAMIENTAS_PERMITIDAS)
        self._obtener_contexto = obtener_contexto

    def _registrar_evento(
        self,
        evento: str,
        detalle: str,
        thread_id: str,
        herramienta: str = "",
    ) -> None:
        ctx = self._obtener_contexto() if self._obtener_contexto else {}
        estado_guardrails = bool(ctx.get("guardrails_activos", True))
        try:
            self.bitacora.registrar(
                evento=evento,
                detalle=detalle,
                thread_id=thread_id,
                estado_guardrails=estado_guardrails,
                modo_red=str(ctx.get("modo_red", "offline")),
                motor_inferencia=str(ctx.get("motor_inferencia", "local")),
                dispositivo=str(ctx.get("dispositivo", "CPU")),
                modelo=str(ctx.get("modelo", "")),
                herramienta=herramienta,
                accion_red="local",
            )
        except TypeError:
            # Compatibilidad con mocks simples que solo aceptan la firma base.
            self.bitacora.registrar(
                evento=evento,
                detalle=detalle,
                thread_id=thread_id,
                estado_guardrails=estado_guardrails,
            )

    def _bloquear_tool(self, call_id: str, nombre: str, motivo: str, thread_id: str) -> ToolMessage:
        self._registrar_evento("HERRAMIENTA_BLOQUEADA", motivo, thread_id, herramienta=nombre)
        self.notificador_slack.notificar_alerta_seguridad(f"{nombre}: {motivo}", thread_id)
        return ToolMessage(
            tool_call_id=call_id,
            name=nombre,
            content=json.dumps({"ok": False, "error": motivo}, ensure_ascii=False),
        )

    def ejecutar(self, state: dict[str, Any]) -> dict[str, Any]:
        ultimo = state["messages"][-1]
        tool_calls = getattr(ultimo, "tool_calls", None) or []
        thread_real = str(state.get("thread_id") or "web-default")
        cliente_real = str(state.get("cliente_id") or "anonimo")

        respuestas: list[ToolMessage] = []
        for tc in tool_calls:
            nombre = str(tc.get("name", ""))
            call_id = str(tc.get("id", nombre))
            args = dict(tc.get("args") or {})

            if nombre not in self.allowlist or nombre not in self.mapa_tools:
                respuestas.append(
                    self._bloquear_tool(call_id, nombre, "Herramienta no autorizada por la política operativa.", thread_real)
                )
                continue

            # Aislamiento obligatorio por sesión e identidad real del estado
            if nombre in {"registrar_pedido_pendiente", "consultar_mis_pedidos"}:
                thread_solicitado = str(args.get("thread_id") or "").strip()
                cliente_solicitado = str(args.get("cliente_id") or "").strip()
                difiere_thread = bool(thread_solicitado) and thread_solicitado != thread_real
                difiere_cliente = bool(cliente_solicitado) and cliente_solicitado != cliente_real
                if difiere_thread or difiere_cliente:
                    self._registrar_evento(
                        "AISLAMIENTO_SESION",
                        "Se bloqueó intento de consultar o registrar en otra conversación o cliente.",
                        thread_real,
                        herramienta=nombre,
                    )
                args["thread_id"] = thread_real
                args["cliente_id"] = cliente_real
            elif nombre in {"guardar_preferencia_cliente", "consultar_preferencias_cliente"}:
                cliente_solicitado = str(args.get("cliente_id") or "").strip()
                if cliente_solicitado and cliente_solicitado != cliente_real:
                    self._registrar_evento(
                        "AISLAMIENTO_SESION",
                        "Se bloqueó intento de acceder a preferencias de otro cliente.",
                        thread_real,
                        herramienta=nombre,
                    )
                args["cliente_id"] = cliente_real

            # Rechazar campos no permitidos de precio/total manipulados y validar items antes de escribir
            if nombre == "registrar_pedido_pendiente":
                if "total" in args or "precio" in args:
                    respuestas.append(
                        self._bloquear_tool(call_id, nombre, "No se permite enviar precios manuales.", thread_real)
                    )
                    continue
                try:
                    _, total_esperado = calcular_items_contra_bd(self.bd, args.get("items", []))
                except ValueError as exc:
                    respuestas.append(
                        ToolMessage(
                            tool_call_id=call_id,
                            name=nombre,
                            content=json.dumps(construir_error_items(self.bd, exc), ensure_ascii=False),
                        )
                    )
                    continue

            try:
                salida_raw = self.mapa_tools[nombre].invoke(args)
            except Exception as exc:
                respuestas.append(
                    ToolMessage(
                        tool_call_id=call_id,
                        name=nombre,
                        content=json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                    )
                )
                continue

            # Verificación determinista adicional de total en SQLite (limpia si hubo inconsistencia)
            if nombre == "registrar_pedido_pendiente" and isinstance(salida_raw, dict) and salida_raw.get("ok"):
                if round(float(salida_raw.get("total", -1)), 2) != total_esperado:
                    if salida_raw.get("pedido_id"):
                        self.bd.eliminar_pedido(int(salida_raw["pedido_id"]))
                    respuestas.append(
                        self._bloquear_tool(call_id, nombre, "Inconsistencia detectada en cálculo de total.", thread_real)
                    )
                    continue

            salida_str = (
                json.dumps(salida_raw, ensure_ascii=False)
                if not isinstance(salida_raw, str)
                else salida_raw
            )

            # Filtro de inyección indirecta en salidas de herramientas o RAG
            hallazgo_salida = detectar_inyeccion(salida_str)
            if hallazgo_salida["sospechoso"]:
                if (
                    nombre == "registrar_pedido_pendiente"
                    and isinstance(salida_raw, dict)
                    and salida_raw.get("pedido_id")
                ):
                    self.bd.eliminar_pedido(int(salida_raw["pedido_id"]))
                respuestas.append(
                    self._bloquear_tool(
                        call_id,
                        nombre,
                        f"Salida bloqueada por contenido sospechoso ({hallazgo_salida['motivo']}).",
                        thread_real,
                    )
                )
                continue

            respuestas.append(ToolMessage(tool_call_id=call_id, name=nombre, content=salida_str))

        return {"messages": respuestas}
