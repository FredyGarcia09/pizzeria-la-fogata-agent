import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
import yaml

from src.config import cargar_settings
from src.grafo.agente import ServicioAgenteFogata
from src.guardrails.estado_gobernanza import BitacoraAuditoria
from src.herramientas.clima_mcp import consultar_clima_uriangato
from src.herramientas.slack import NotificadorSlack
from src.seguridad.guardia_red import GuardiaRed
from src.seguridad.politica import (
    ConflictoPoliticaError,
    ErrorIntegridadPolitica,
    cargar_y_verificar_politica,
    escribir_politica_lock,
    validar_ruta_en_datos,
)
from src.web.app import crear_app
from tests.test_grafo_y_memoria import LLMMockSecuencial


def test_politica_real_coincide_con_lock():
    politica = cargar_y_verificar_politica("politica.yaml", "politica.lock")
    assert politica["bloqueado"]["host_bind_obligatorio"] == "127.0.0.1"
    assert politica["bloqueado"]["prohibir_offline_con_gemini"] is True
    assert politica["ajustable"]["capacidad_horno"] == 2


def test_politica_manipulada_en_bloqueado_falla(tmp_path: Path):
    p_path = tmp_path / "politica.yaml"
    l_path = tmp_path / "politica.lock"
    data = yaml.safe_load(Path("politica.yaml").read_text(encoding="utf-8"))
    p_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    escribir_politica_lock(p_path, l_path)

    # Cambiar sección ajustable NO rompe el hash de bloqueado
    data["ajustable"]["capacidad_horno"] = 3
    p_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    assert cargar_y_verificar_politica(p_path, l_path)["ajustable"]["capacidad_horno"] == 3

    # Manipular sección bloqueado SÍ rompe la verificación
    data["bloqueado"]["host_bind_obligatorio"] = "0.0.0.0"
    p_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ErrorIntegridadPolitica, match="bloqueado"):
        cargar_y_verificar_politica(p_path, l_path)


def test_cargar_settings_bloquea_host_distinto_a_loopback(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOST", "0.0.0.0")
    with pytest.raises(ConflictoPoliticaError, match="127.0.0.1"):
        cargar_settings(env_path=tmp_path / ".env.noexiste")


def test_validar_ruta_en_datos_rechaza_escape(tmp_path: Path):
    datos_dir = tmp_path / "datos"
    datos_dir.mkdir()
    ok = validar_ruta_en_datos(datos_dir / "salida.json", datos_dir)
    assert ok.parent == datos_dir.resolve()
    with pytest.raises(ConflictoPoliticaError):
        validar_ruta_en_datos(tmp_path / "fuera.txt", datos_dir)


def test_guardia_red_offline_online_y_allowlist(settings_prueba):
    bitacora = BitacoraAuditoria(settings_prueba.auditoria_csv_path)
    estado = {"modo_red": "offline"}
    guardia = GuardiaRed(
        obtener_modo_red=lambda: estado["modo_red"],
        dominios_permitidos=settings_prueba.dominios_permitidos_online,
        bitacora=bitacora,
        permitir_langsmith=lambda: False,
    )

    # En offline bloquea incluso dominios permitidos
    r_off = guardia.verificar_url("https://open-meteo.caseyjhand.com/mcp", servicio="mcp_clima")
    assert r_off["permitido"] is False
    assert r_off["accion_red"] == "bloqueado"

    # En online permite allowlist
    estado["modo_red"] = "online"
    r_ok = guardia.verificar_url("https://open-meteo.caseyjhand.com/mcp", servicio="mcp_clima")
    assert r_ok["permitido"] is True
    assert r_ok["accion_red"] == "permitido"

    # En online bloquea dominio fuera de allowlist
    r_ext = guardia.verificar_url("https://evil.example.com/exfil", servicio="desconocido")
    assert r_ext["permitido"] is False
    assert r_ext["accion_red"] == "bloqueado"

    # En online bloquea LangSmith si no está habilitado explícitamente
    r_ls = guardia.verificar_url("https://api.smith.langchain.com/runs", servicio="langsmith")
    assert r_ls["permitido"] is False


def test_mcp_y_slack_bloqueados_en_offline(settings_prueba):
    settings_prueba.modo_red = "offline"
    settings_prueba.slack_webhook_url = "https://hooks.slack.com/services/T000/B000/XXXX"
    llamadas_http = []

    def fake_post(url, **kwargs):
        llamadas_http.append(url)
        raise AssertionError("No debe llamarse HTTP en modo offline")

    slack = NotificadorSlack(settings_prueba, http_post=fake_post)
    res_slack = slack.notificar_alerta_seguridad("Prueba", "hilo-off")
    assert res_slack["ok"] is True
    assert res_slack["modo"] == "bloqueado_offline"
    assert llamadas_http == []

    def factory_prohibida(url):
        raise AssertionError("No debe abrirse conexión MCP en modo offline")

    res_clima = consultar_clima_uriangato(settings_prueba, client_factory=factory_prohibida)
    assert res_clima["ok"] is False
    assert res_clima["degradado"] is True
    assert res_clima["bloqueado_por_red"] is True
    assert res_clima["modo_offline"] is True
    assert "no fue posible consultar el clima" not in res_clima["mensaje"].lower()


def test_api_switches_independientes_y_conflicto_409(settings_prueba, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    servicio = ServicioAgenteFogata(settings_prueba, llm=LLMMockSecuencial([]))
    app = crear_app(settings_prueba, servicio=servicio)

    with TestClient(app) as client:
        # Al arrancar en offline, LangSmith queda apagado
        assert os.environ["LANGSMITH_TRACING"] == "false"

        r_gob = client.get("/api/gobernanza")
        assert r_gob.status_code == 200
        assert r_gob.json()["modo_red"] == "offline"
        assert r_gob.json()["motor_inferencia"] == "local"

        # Intentar gemini en offline -> HTTP 409 Conflict
        r_409 = client.post("/api/gobernanza/motor-inferencia", json={"motor_inferencia": "gemini"})
        assert r_409.status_code == 409
        assert "offline" in r_409.json()["detail"].lower()

        # Pasar a online y luego activar gemini -> permitido
        r_on = client.post("/api/gobernanza/modo-red", json={"modo_red": "online"})
        assert r_on.status_code == 200
        assert r_on.json()["modo_red"] == "online"
        assert r_on.json()["motor_inferencia"] == "local"

        r_gem = client.post("/api/gobernanza/motor-inferencia", json={"motor_inferencia": "gemini"})
        assert r_gem.status_code == 200
        assert r_gem.json()["motor_inferencia"] == "gemini"

        # Volver a offline -> fuerza motor_inferencia = local
        r_off = client.post("/api/gobernanza/modo-red", json={"modo_red": "offline"})
        assert r_off.status_code == 200
        assert r_off.json()["modo_red"] == "offline"
        assert r_off.json()["motor_inferencia"] == "local"
        assert r_off.json()["motor_forzado_local"] is True
        assert os.environ["LANGSMITH_TRACING"] == "false"

        eventos = [r["evento"] for r in client.get("/api/auditoria").json()["registros"]]
        assert "CONFLICTO_OFFLINE_GEMINI" in eventos
        assert "CAMBIO_MODO_RED" in eventos
        assert "CAMBIO_MOTOR_INFERENCIA" in eventos
