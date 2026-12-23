import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from scripts.perfil_equipo import calcular_memoria_gb
from scripts.verificar_paquete import _detectar_archivos_prohibidos, verificar_paquete
from src.grafo.agente import ServicioAgenteFogata
from src.herramientas.clima_mcp import consultar_clima_uriangato
from src.herramientas.slack import NotificadorSlack
from src.llm.motor_local import MotorLocalOpenVINO
from src.web.app import crear_app
from tests.test_motor_local import _FakePipeline


def test_rubrica_u5_comportamiento_motor_local_y_aprobacion(settings_prueba, monkeypatch):
    pipe = _FakePipeline([
        (
            '{"tool_call": {"name": "registrar_pedido_pendiente", "args": {'
            '"cliente_nombre": "María Pérez", "tipo_entrega": "sucursal", '
            '"direccion": "", "items": [{"codigo": "PIZ-PEP-G", "cantidad": 1}]}}}'
        ),
    ])

    def fake_init(self, modelo_ruta, dispositivo="CPU", **kwargs):
        self.modelo_ruta = Path(modelo_ruta)
        self.dispositivo = dispositivo
        self.max_new_tokens = 384
        self.temperature = 0.2
        self._pipeline_factory = lambda ruta, dev: pipe
        self._pipeline = None
        self._tools = []
        self._mapa_tools = {}
        self.ultimas_metricas = {}

    monkeypatch.setattr(MotorLocalOpenVINO, "__init__", fake_init)
    servicio = ServicioAgenteFogata(settings_prueba, llm=None)
    try:
        r = servicio.procesar_mensaje(
            "Quiero una pizza pepperoni grande para recoger en sucursal a nombre de María Pérez",
            thread_id="hilo-local-beh",
            cliente_id="cli-local",
        )
        assert r["ok"] is True
        assert r["esperando_aprobacion"] is True
        pid = r["pedido_pendiente_id"]
        assert servicio.bd.obtener_pedido(pid)["estado"] == "PENDIENTE"

        # Aprobar y confirmar transición a CONFIRMADO
        r_apr = servicio.reanudar_aprobacion(pid, aprobado=True, motivo="OK")
        assert r_apr["ok"] is True
        assert r_apr["estado"] == "CONFIRMADO"
    finally:
        servicio.cerrar()


def test_rubrica_u5_localidad_mitigacion_antes_despues(settings_prueba):
    # Antes (online permitido en allowlist): GuardiaRed autoriza dominio permitido
    settings_prueba.modo_red = "online"
    settings_prueba.slack_webhook_url = "https://hooks.slack.com/services/T000/B000/XXXX"
    envios_http = []

    class RespOk:
        status_code = 200
        text = "ok"

    slack_on = NotificadorSlack(
        settings_prueba,
        http_post=lambda url, **kw: (envios_http.append(url), RespOk())[1],
    )
    assert slack_on.notificar_alerta_seguridad("antes", "h1")["modo"] == "webhook"
    assert len(envios_http) == 1

    # Después (offline): GuardiaRed bloquea salida externa y 409 en offline+gemini
    settings_prueba.modo_red = "offline"
    slack_off = NotificadorSlack(
        settings_prueba,
        http_post=lambda url, **kw: (_ for _ in ()).throw(AssertionError("Salida bloqueada")),
    )
    assert slack_off.notificar_alerta_seguridad("despues", "h2")["modo"] == "bloqueado_offline"

    res_clima = consultar_clima_uriangato(
        settings_prueba,
        client_factory=lambda u: (_ for _ in ()).throw(AssertionError("MCP bloqueado")),
    )
    assert res_clima["bloqueado_por_red"] is True

    servicio = ServicioAgenteFogata(settings_prueba, llm=None)
    app = crear_app(settings_prueba, servicio=servicio)
    with TestClient(app) as client:
        assert client.post("/api/gobernanza/motor-inferencia", json={"motor_inferencia": "gemini"}).status_code == 409
        html = client.get("/").text
        assert "https://cdn." not in html.lower()
        assert "/static/vendor/" in html


def test_rubrica_u5_hardware_runtime_formula_y_auditoria():
    assert calcular_memoria_gb(4.0, 4, 1.2) == 2.4
    assert calcular_memoria_gb(4.0, 8, 1.2) == 4.8
    assert calcular_memoria_gb(4.0, 16, 1.2) == 9.6
    assert calcular_memoria_gb(1.7, 4, 1.2) == 1.02


def test_rubrica_u5_reproducibilidad_paquete_sbom_y_docs():
    res = verificar_paquete(RAIZ)
    assert res["ok"] is True, f"Errores en verificar_paquete: {res['errores']}"
    assert res["politica_valida"] is True
    assert res["archivos_prohibidos_git"] == []

    # Detección negativa de archivos prohibidos
    assert _detectar_archivos_prohibidos([".env", "modelos/qwen.bin", "datos/la_fogata.db", "datos/.gitkeep"]) == [
        ".env",
        "datos/la_fogata.db",
        "modelos/qwen.bin",
    ]

    sbom_path = RAIZ / "sbom.json"
    assert sbom_path.exists()
    sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
    assert sbom.get("bomFormat") == "CycloneDX"
    assert len(sbom.get("components") or []) > 20

    assert (RAIZ / "HARDWARE_PLAN.md").exists()
    assert (RAIZ / "SOVEREIGNTY.md").exists()
    assert (RAIZ / "README.md").exists()
    readme = (RAIZ / "README.md").read_text(encoding="utf-8")
    assert "LANGSMITH_TRACING=false" in readme
    assert "netstat -ano" in readme
