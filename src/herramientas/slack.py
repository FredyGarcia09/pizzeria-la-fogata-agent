from datetime import datetime, timezone
import json
from typing import Any, Callable

import httpx

from src.config import Settings
from src.seguridad.guardia_red import GuardiaRed
from src.seguridad.politica import validar_ruta_en_datos


class NotificadorSlack:
    """Envía avisos de pedidos confirmados y alertas a Slack con guardia de red y respaldo local."""

    def __init__(
        self,
        settings: Settings,
        http_post: Callable[..., Any] | None = None,
        guardia_red: GuardiaRed | None = None,
    ) -> None:
        self.settings = settings
        self._http_post = http_post or httpx.post
        self.guardia_red = guardia_red or GuardiaRed(
            obtener_modo_red=lambda: settings.modo_red,
            dominios_permitidos=settings.dominios_permitidos_online,
        )
        self.historial_simulado: list[dict[str, Any]] = []

    def _guardar_local(self, texto: str, modo: str, detalle: str) -> dict[str, Any]:
        registro = {
            "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "modo": modo,
            "texto": texto,
        }
        self.historial_simulado.append(registro)
        log_path = validar_ruta_en_datos(
            self.settings.datos_dir / "slack_simulado.log",
            self.settings.datos_dir,
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(registro, ensure_ascii=False) + "\n")
        return {"ok": True, "modo": modo, "detalle": detalle}

    def _enviar_mensaje(self, texto: str) -> dict[str, Any]:
        webhook = self.settings.slack_webhook_url.strip()
        bot_token = self.settings.slack_bot_token.strip()
        channel_id = self.settings.slack_channel_id.strip()

        if webhook:
            verificacion = self.guardia_red.verificar_url(
                webhook,
                servicio="slack_webhook",
                herramienta="notificador_slack",
            )
            if not verificacion["permitido"]:
                modo = "bloqueado_offline" if verificacion.get("modo_red") == "offline" else "bloqueado_red"
                return self._guardar_local(texto, modo, verificacion["motivo"])
            try:
                resp = self._http_post(webhook, json={"text": texto}, timeout=8.0)
                ok = 200 <= resp.status_code < 300
                return {"ok": ok, "modo": "webhook", "status": resp.status_code}
            except Exception as exc:
                return {"ok": False, "modo": "webhook", "error": str(exc)}

        if bot_token and channel_id:
            url_bot = "https://slack.com/api/chat.postMessage"
            verificacion = self.guardia_red.verificar_url(
                url_bot,
                servicio="slack_bot_api",
                herramienta="notificador_slack",
            )
            if not verificacion["permitido"]:
                modo = "bloqueado_offline" if verificacion.get("modo_red") == "offline" else "bloqueado_red"
                return self._guardar_local(texto, modo, verificacion["motivo"])
            try:
                resp = self._http_post(
                    url_bot,
                    headers={"Authorization": f"Bearer {bot_token}"},
                    json={"channel": channel_id, "text": texto},
                    timeout=8.0,
                )
                data = resp.json() if hasattr(resp, "json") else {}
                ok = 200 <= resp.status_code < 300 and isinstance(data, dict) and bool(data.get("ok", False))
                resultado: dict[str, Any] = {"ok": ok, "modo": "bot_api", "status": resp.status_code}
                if not ok and isinstance(data, dict) and data.get("error"):
                    resultado["error"] = str(data["error"])
                return resultado
            except Exception as exc:
                return {"ok": False, "modo": "bot_api", "error": str(exc)}

        return self._guardar_local(
            texto,
            "simulado",
            "Sin credenciales Slack; guardado en bitácora local.",
        )

    def notificar_pedido_confirmado(self, pedido: dict[str, Any]) -> dict[str, Any]:
        texto = (
            f"Pedido #{pedido['id']} CONFIRMADO — Pizzería La Fogata\n"
            f"Cliente: {pedido['cliente_nombre']} | Entrega: {pedido['tipo_entrega']} | "
            f"Total: ${float(pedido['total']):.2f} MXN"
        )
        return self._enviar_mensaje(texto)

    def notificar_alerta_seguridad(self, motivo: str, thread_id: str) -> dict[str, Any]:
        texto = f"Alerta de control operativo (sesión {thread_id}): {motivo}"
        return self._enviar_mensaje(texto)
