from typing import Any, Callable
from urllib.parse import urlparse


class GuardiaRed:
    """Interceptor central para salidas HTTP/MCP según modo_red y lista blanca."""

    def __init__(
        self,
        *,
        obtener_modo_red: Callable[[], str],
        dominios_permitidos: list[str] | set[str],
        bitacora: Any | None = None,
        obtener_contexto: Callable[[], dict[str, Any]] | None = None,
        permitir_langsmith: Callable[[], bool] | None = None,
    ) -> None:
        self._obtener_modo_red = obtener_modo_red
        self.dominios_permitidos = {d.strip().lower() for d in dominios_permitidos if str(d).strip()}
        self.bitacora = bitacora
        self._obtener_contexto = obtener_contexto
        self._permitir_langsmith = permitir_langsmith

    def _registrar(
        self,
        *,
        evento: str,
        detalle: str,
        thread_id: str,
        herramienta: str,
        destino_red: str,
        accion_red: str,
        modo_red: str,
    ) -> None:
        if self.bitacora is None:
            return
        ctx = self._obtener_contexto() if self._obtener_contexto else {}
        try:
            self.bitacora.registrar(
                evento=evento,
                detalle=detalle,
                thread_id=thread_id,
                estado_guardrails=bool(ctx.get("guardrails_activos", True)),
                modo_red=modo_red,
                motor_inferencia=str(ctx.get("motor_inferencia", "local")),
                dispositivo=str(ctx.get("dispositivo", "CPU")),
                modelo=str(ctx.get("modelo", "")),
                herramienta=herramienta,
                destino_red=destino_red,
                accion_red=accion_red,
            )
        except TypeError:
            self.bitacora.registrar(
                evento=evento,
                detalle=detalle,
                thread_id=thread_id,
                estado_guardrails=bool(ctx.get("guardrails_activos", True)),
            )

    def verificar_url(
        self,
        url: str,
        *,
        servicio: str,
        thread_id: str = "-",
        herramienta: str = "",
    ) -> dict[str, Any]:
        parsed = urlparse(url or "")
        scheme = (parsed.scheme or "").strip().lower()
        host = (parsed.hostname or "").strip().lower()
        modo_red = (self._obtener_modo_red() or "offline").strip().lower()

        if modo_red != "online":
            motivo = "Modo offline activo: toda salida externa está bloqueada."
            self._registrar(
                evento="RED_BLOQUEADA",
                detalle=f"Salida bloqueada hacia {host or 'destino-desconocido'} ({servicio}).",
                thread_id=thread_id,
                herramienta=herramienta or servicio,
                destino_red=host or "desconocido",
                accion_red="bloqueado",
                modo_red="offline",
            )
            return {
                "permitido": False,
                "accion_red": "bloqueado",
                "destino": host,
                "servicio": servicio,
                "modo_red": "offline",
                "motivo": motivo,
            }

        if scheme != "https":
            motivo = "Esquema no permitido en modo online: solo se permite https."
            self._registrar(
                evento="RED_BLOQUEADA",
                detalle=f"Esquema rechazado ({servicio}): {scheme or 'vacío'} hacia {host or 'vacío'}.",
                thread_id=thread_id,
                herramienta=herramienta or servicio,
                destino_red=host or "desconocido",
                accion_red="bloqueado",
                modo_red="online",
            )
            return {
                "permitido": False,
                "accion_red": "bloqueado",
                "destino": host,
                "servicio": servicio,
                "modo_red": "online",
                "motivo": motivo,
            }

        if not host or host not in self.dominios_permitidos:
            motivo = f"Dominio no autorizado por politica.yaml: {host or 'vacío'}."
            self._registrar(
                evento="RED_BLOQUEADA",
                detalle=f"Dominio rechazado ({servicio}): {host or 'vacío'}.",
                thread_id=thread_id,
                herramienta=herramienta or servicio,
                destino_red=host or "desconocido",
                accion_red="bloqueado",
                modo_red="online",
            )
            return {
                "permitido": False,
                "accion_red": "bloqueado",
                "destino": host,
                "servicio": servicio,
                "modo_red": "online",
                "motivo": motivo,
            }

        # Bloquear hosts LangSmith aunque el llamador use otro identificador de servicio.
        es_langsmith = (
            servicio == "langsmith"
            or host == "smith.langchain.com"
            or host.endswith(".smith.langchain.com")
        )
        if es_langsmith and self._permitir_langsmith is not None and not self._permitir_langsmith():
            motivo = "LangSmith está desactivado en la configuración actual."
            self._registrar(
                evento="RED_BLOQUEADA",
                detalle=f"Envío a LangSmith bloqueado ({host}).",
                thread_id=thread_id,
                herramienta=herramienta or servicio,
                destino_red=host,
                accion_red="bloqueado",
                modo_red="online",
            )
            return {
                "permitido": False,
                "accion_red": "bloqueado",
                "destino": host,
                "servicio": servicio,
                "modo_red": "online",
                "motivo": motivo,
            }

        self._registrar(
            evento="RED_PERMITIDA",
            detalle=f"Salida permitida hacia {host} ({servicio}).",
            thread_id=thread_id,
            herramienta=herramienta or servicio,
            destino_red=host,
            accion_red="permitido",
            modo_red="online",
        )
        return {
            "permitido": True,
            "accion_red": "permitido",
            "destino": host,
            "servicio": servicio,
            "modo_red": "online",
            "motivo": "",
        }
