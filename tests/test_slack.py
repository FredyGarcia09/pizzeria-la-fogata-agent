from src.herramientas.slack import NotificadorSlack


class RespuestaHttpFalsa:
    def __init__(self, status_code=200, json_data=None, text="ok"):
        self.status_code = status_code
        self._json = json_data if json_data is not None else {"ok": True}
        self.text = text

    def json(self):
        return self._json


def test_slack_modo_simulado_sin_credenciales(settings_prueba):
    notificador = NotificadorSlack(settings_prueba)
    res = notificador.notificar_pedido_confirmado({
        "id": 1,
        "cliente_nombre": "Carlos",
        "tipo_entrega": "sucursal",
        "total": 210.0,
    })
    assert res["ok"] is True
    assert res["modo"] == "simulado"


def test_slack_webhook_exitoso(settings_prueba):
    settings_prueba.modo_red = "online"
    settings_prueba.slack_webhook_url = "https://hooks.slack.com/services/T000/B000/XXXX"
    captura = {}

    def post_falso(url, **kwargs):
        captura["url"] = url
        captura["json"] = kwargs.get("json")
        return RespuestaHttpFalsa(200, text="ok")

    notificador = NotificadorSlack(settings_prueba, http_post=post_falso)
    res = notificador.notificar_pedido_confirmado({
        "id": 7,
        "cliente_nombre": "María",
        "tipo_entrega": "domicilio",
        "total": 350.0,
    })
    assert res["ok"] is True
    assert res["modo"] == "webhook"
    assert captura["url"] == settings_prueba.slack_webhook_url
    assert "#7" in captura["json"]["text"]


def test_slack_bot_token_exitoso(settings_prueba):
    settings_prueba.modo_red = "online"
    settings_prueba.slack_bot_token = "xoxb-test-token"
    settings_prueba.slack_channel_id = "C123456"
    captura = {}

    def post_falso(url, **kwargs):
        captura["url"] = url
        captura["headers"] = kwargs.get("headers")
        captura["json"] = kwargs.get("json")
        return RespuestaHttpFalsa(200, json_data={"ok": True})

    notificador = NotificadorSlack(settings_prueba, http_post=post_falso)
    res = notificador.notificar_alerta_seguridad("Bloqueo de prueba", "hilo-1")
    assert res["ok"] is True
    assert res["modo"] == "bot_api"
    assert captura["url"] == "https://slack.com/api/chat.postMessage"
    assert captura["headers"]["Authorization"] == "Bearer xoxb-test-token"
    assert captura["json"]["channel"] == "C123456"


def test_slack_bot_token_falla_si_falta_ok_o_es_false(settings_prueba):
    settings_prueba.modo_red = "online"
    settings_prueba.slack_bot_token = "xoxb-test-token"
    settings_prueba.slack_channel_id = "C123456"

    notificador_sin_ok = NotificadorSlack(
        settings_prueba,
        http_post=lambda url, **kwargs: RespuestaHttpFalsa(200, json_data={}),
    )
    res_sin_ok = notificador_sin_ok.notificar_alerta_seguridad("Prueba", "hilo-1")
    assert res_sin_ok["ok"] is False

    notificador_false = NotificadorSlack(
        settings_prueba,
        http_post=lambda url, **kwargs: RespuestaHttpFalsa(200, json_data={"ok": False, "error": "channel_not_found"}),
    )
    res_false = notificador_false.notificar_alerta_seguridad("Prueba", "hilo-1")
    assert res_false["ok"] is False
    assert res_false.get("error") == "channel_not_found"
