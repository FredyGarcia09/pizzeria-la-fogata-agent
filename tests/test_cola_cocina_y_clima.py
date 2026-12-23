from fastapi.testclient import TestClient
import pytest

from src.grafo.agente import ServicioAgenteFogata
from src.herramientas.pedidos import (
    NOTA_AMBIENTAL_OFFLINE,
    estimar_tiempo_pedido,
)
from src.rag import IndiceConocimiento
from src.web.app import crear_app
from tests.test_grafo_y_memoria import LLMMockSecuencial


def _crear_pedido_con_estado(bd, items_detalle, estado: str):
    total = sum(float(i["subtotal"]) for i in items_detalle)
    p = bd.crear_pedido_pendiente(
        thread_id="hilo-cola",
        cliente_id="cli-cola",
        cliente_nombre="Cliente Cola",
        tipo_entrega="domicilio",
        direccion="Calle Prueba 123",
        items_detalle=items_detalle,
        total=total,
    )
    if estado != "PENDIENTE":
        bd.actualizar_estado_pedido(p["id"], estado, "test")
    return bd.obtener_pedido(p["id"])


def test_transiciones_estado_y_api(settings_prueba):
    servicio = ServicioAgenteFogata(settings_prueba, llm=LLMMockSecuencial([]))
    app = crear_app(settings_prueba, servicio=servicio)
    p = _crear_pedido_con_estado(
        servicio.bd,
        [{"codigo": "PIZ-MAR-M", "cantidad": 1, "precio_unitario": 165.0, "subtotal": 165.0}],
        "CONFIRMADO",
    )

    with TestClient(app) as client:
        # Transición inválida: CONFIRMADO -> ENTREGADO directo
        r_inv = client.post(f"/api/pedidos/{p['id']}/estado", json={"estado": "ENTREGADO"})
        assert r_inv.status_code == 400

        # Flujo válido: CONFIRMADO -> EN_PREPARACION -> EN_REPARTO -> ENTREGADO
        for destino in ("EN_PREPARACION", "EN_REPARTO", "ENTREGADO"):
            r_ok = client.post(f"/api/pedidos/{p['id']}/estado", json={"estado": destino})
            assert r_ok.status_code == 200
            assert r_ok.json()["estado"] == destino

        # Una vez entregado ya no aparece en cola activa
        assert servicio.bd.listar_pedidos_activos_cocina() == []


def test_calculo_determinista_cola_cocina_y_exclusiones(bd_prueba):
    # Pedidos activos (sí cuentan): PENDIENTE, CONFIRMADO, EN_PREPARACION
    # 1 mediana (8 + 5*1 = 13)
    _crear_pedido_con_estado(
        bd_prueba,
        [{"codigo": "PIZ-MAR-M", "cantidad": 1, "precio_unitario": 165.0, "subtotal": 165.0}],
        "PENDIENTE",
    )
    # 1 grande + 1 bebida (8 + 7*1 + 0 = 15)
    _crear_pedido_con_estado(
        bd_prueba,
        [
            {"codigo": "PIZ-PEP-G", "cantidad": 1, "precio_unitario": 250.0, "subtotal": 250.0},
            {"codigo": "BEB-REF-1", "cantidad": 2, "precio_unitario": 48.0, "subtotal": 96.0},
        ],
        "CONFIRMADO",
    )
    # 1 complemento (8 + 2*1 = 10) -> carga total = 13 + 15 + 10 = 38 -> ceil(38/2) = 19
    _crear_pedido_con_estado(
        bd_prueba,
        [{"codigo": "COM-PAN-A", "cantidad": 1, "precio_unitario": 75.0, "subtotal": 75.0}],
        "EN_PREPARACION",
    )
    # Pedidos NO activos (NO cuentan): EN_REPARTO, ENTREGADO, RECHAZADO, CANCELADO
    for estado_excluido in ("EN_REPARTO", "ENTREGADO", "RECHAZADO", "CANCELADO"):
        _crear_pedido_con_estado(
            bd_prueba,
            [{"codigo": "PIZ-PEP-G", "cantidad": 3, "precio_unitario": 250.0, "subtotal": 750.0}],
            estado_excluido,
        )

    # Pedido actual: 1 mediana + 1 grande + 1 complemento + 1 bebida
    # prep_actual = 20 + 5*1 + 7*1 + 2*1 + 0 = 34
    # espera_cola = ceil(38 / 2) = 19
    # traslado domicilio = 15
    res_dom = estimar_tiempo_pedido(
        bd_prueba,
        [
            {"codigo": "PIZ-MAR-M", "cantidad": 1},
            {"codigo": "PIZ-PEP-G", "cantidad": 1},
            {"codigo": "COM-PAN-A", "cantidad": 1},
            {"codigo": "BEB-REF-1", "cantidad": 1},
        ],
        tipo_entrega="domicilio",
        modo_red="offline",
        politica_ajustable={"capacidad_horno": 2},
        consultar_clima_fn=lambda: (_ for _ in ()).throw(AssertionError("No debe consultar clima en offline")),
    )
    assert res_dom["ok"] is True
    assert res_dom["pedidos_en_cola"] == 3
    assert res_dom["prep_actual_min"] == 34
    assert res_dom["espera_cola_min"] == 19
    assert res_dom["traslado_min"] == 15
    assert res_dom["clima_extra_min"] == 0
    assert res_dom["tiempo_total_min"] == 34 + 19 + 15
    assert res_dom["mencionar_clima"] is False
    assert res_dom["clima_consultado"] is False
    assert res_dom["nota_ambiental"] == NOTA_AMBIENTAL_OFFLINE
    assert "no afirmes que el clima actual es bueno" in res_dom["instruccion_respuesta"].lower()
    assert "clima o el tráfico" in res_dom["instruccion_respuesta"].lower()
    assert "no pude consultar el clima" not in res_dom["mensaje"].lower()

    # Sucursal: traslado = 0
    res_suc = estimar_tiempo_pedido(
        bd_prueba,
        [{"codigo": "PIZ-MAR-M", "cantidad": 1}],
        tipo_entrega="sucursal",
        modo_red="offline",
    )
    assert res_suc["traslado_min"] == 0
    assert res_suc["prep_actual_min"] == 25


@pytest.mark.parametrize(
    "clima,extra_esperado,mencionar",
    [
        ({"ok": True, "weather_code": 0, "precipitacion_mm": 0.0, "temperatura_c": 22.0, "viento_kmh": 8.0}, 0, False),
        ({"ok": True, "weather_code": 63, "precipitacion_mm": 3.0, "temperatura_c": 18.0, "viento_kmh": 12.0}, 15, True),
        ({"ok": True, "weather_code": 95, "precipitacion_mm": 8.0, "temperatura_c": 14.0, "viento_kmh": 40.0}, 20, True),
        ({"ok": True, "weather_code": 1, "precipitacion_mm": 0.0, "temperatura_c": 9.0, "viento_kmh": 5.0}, 10, True),
        ({"ok": True, "weather_code": 1, "precipitacion_mm": 0.0, "temperatura_c": 20.0, "viento_kmh": 35.0}, 10, True),
    ],
)
def test_regla_clima_online_domicilio(bd_prueba, clima, extra_esperado, mencionar):
    res = estimar_tiempo_pedido(
        bd_prueba,
        [{"codigo": "PIZ-MAR-M", "cantidad": 1}],
        tipo_entrega="domicilio",
        modo_red="online",
        consultar_clima_fn=lambda: clima,
    )
    assert res["ok"] is True
    assert res["clima_consultado"] is True
    assert res["clima_extra_min"] == extra_esperado
    assert res["mencionar_clima"] is mencionar
    assert res["tiempo_total_min"] == 25 + 0 + 15 + extra_esperado
    if not mencionar:
        assert res["aviso_clima"] == ""
        assert "clima" not in res["mensaje"].lower()
        assert "no menciones el clima" in res["instruccion_respuesta"].lower()
    else:
        assert res["aviso_clima"] != ""
        assert str(extra_esperado) in res["aviso_clima"]
        assert "minutos adicionales" in res["instruccion_respuesta"].lower()


def test_rag_usa_lexico_directo_en_offline_sin_llamar_embedder(settings_prueba):
    llamadas = {"docs": 0, "query": 0}

    class EmbedderProhibido:
        def embed_documents(self, texts):
            llamadas["docs"] += 1
            raise AssertionError("No debe llamarse embed_documents en offline/local")

        def embed_query(self, text):
            llamadas["query"] += 1
            raise AssertionError("No debe llamarse embed_query en offline/local")

    rag = IndiceConocimiento(
        conocimiento_dir=settings_prueba.conocimiento_dir,
        indice_path=settings_prueba.indice_rag_path,
        embedder=EmbedderProhibido(),
        permitir_embeddings_remotos=False,
    )
    rag.construir_o_cargar()
    res = rag.buscar("horarios de entrega", top_k=2)
    assert len(res) >= 1
    assert all(r["modo"] == "lexico" for r in res)
    assert llamadas == {"docs": 0, "query": 0}
