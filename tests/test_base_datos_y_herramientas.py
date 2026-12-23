import pytest

from src.herramientas.pedidos import (
    crear_herramientas_pedidos,
    validar_cantidad_entera,
)


def test_seed_idempotente_catalogo(bd_prueba):
    productos_1 = bd_prueba.listar_productos()
    bd_prueba.inicializar()
    productos_2 = bd_prueba.listar_productos()
    assert len(productos_1) >= 8
    assert len(productos_1) == len(productos_2)
    categorias = {p["categoria"] for p in productos_1}
    assert {"pizza", "complemento", "bebida"}.issubset(categorias)


@pytest.mark.parametrize("cantidad", [1, 20])
def test_validar_cantidad_limites_validos(cantidad):
    assert validar_cantidad_entera(cantidad) == cantidad


@pytest.mark.parametrize("cantidad", [0, 21, -3, 1.5, True, False, "2", None])
def test_validar_cantidad_invalida(cantidad):
    with pytest.raises(ValueError):
        validar_cantidad_entera(cantidad)


def test_calcular_total_determinista_y_casos_limite(bd_prueba):
    tools = {t.name: t for t in crear_herramientas_pedidos(bd_prueba)}
    calc = tools["calcular_total_pedido"]

    menu = bd_prueba.listar_productos()
    p1 = next(p for p in menu if p["codigo"] == "PIZ-MAR-M")
    p2 = next(p for p in menu if p["codigo"] == "BEB-REF-1")

    res = calc.invoke({
        "items": [
            {"codigo": p1["codigo"], "cantidad": 2},
            {"codigo": p2["codigo"], "cantidad": 1},
        ]
    })
    assert res["ok"] is True
    esperado = round(p1["precio"] * 2 + p2["precio"] * 1, 2)
    assert res["total"] == esperado

    # Límites 1 y 20 válidos
    res_min = calc.invoke({"items": [{"codigo": p1["codigo"], "cantidad": 1}]})
    res_max = calc.invoke({"items": [{"codigo": p1["codigo"], "cantidad": 20}]})
    assert res_min["ok"] is True
    assert res_max["ok"] is True

    # Casos inválidos: 0, 21, negativo, lista vacía, código inexistente
    for invalido in [
        [],
        [{"codigo": "NO-EXISTE", "cantidad": 1}],
        [{"codigo": p1["codigo"], "cantidad": 0}],
        [{"codigo": p1["codigo"], "cantidad": 21}],
        [{"codigo": p1["codigo"], "cantidad": -3}],
        [{"codigo": p1["codigo"], "cantidad": 1.5}],
        [{"codigo": p1["codigo"], "cantidad": True}],
    ]:
        r_err = calc.invoke({"items": invalido})
        assert r_err["ok"] is False


def test_registrar_pedido_pendiente_validaciones_y_aislamiento(bd_prueba):
    tools = {t.name: t for t in crear_herramientas_pedidos(bd_prueba)}
    registrar = tools["registrar_pedido_pendiente"]
    mis_pedidos = tools["consultar_mis_pedidos"]

    # Domicilio sin dirección -> rechazado
    err_dir = registrar.invoke({
        "cliente_nombre": "Ana López",
        "tipo_entrega": "domicilio",
        "direccion": "",
        "items": [{"codigo": "PIZ-PEP-G", "cantidad": 1}],
        "thread_id": "hilo-ana",
        "cliente_id": "cli-ana",
    })
    assert err_dir["ok"] is False

    # Domicilio con dirección muy corta -> rechazado
    err_corta = registrar.invoke({
        "cliente_nombre": "Ana López",
        "tipo_entrega": "domicilio",
        "direccion": "Abc",
        "items": [{"codigo": "PIZ-PEP-G", "cantidad": 1}],
        "thread_id": "hilo-ana",
        "cliente_id": "cli-ana",
    })
    assert err_corta["ok"] is False

    # Nombre vacío -> rechazado
    err_nombre = registrar.invoke({
        "cliente_nombre": "   ",
        "tipo_entrega": "sucursal",
        "direccion": "",
        "items": [{"codigo": "PIZ-PEP-G", "cantidad": 1}],
        "thread_id": "hilo-ana",
        "cliente_id": "cli-ana",
    })
    assert err_nombre["ok"] is False

    # Sucursal sin dirección -> aceptado en estado PENDIENTE
    ok_sucursal = registrar.invoke({
        "cliente_nombre": "Ana López",
        "tipo_entrega": "sucursal",
        "direccion": "",
        "items": [{"codigo": "PIZ-PEP-G", "cantidad": 2}],
        "notas": "Sin jalapeño",
        "thread_id": "hilo-ana",
        "cliente_id": "cli-ana",
    })
    assert ok_sucursal["ok"] is True
    assert ok_sucursal["estado"] == "PENDIENTE"
    precio_pep_g = next(p["precio"] for p in bd_prueba.listar_productos() if p["codigo"] == "PIZ-PEP-G")
    assert ok_sucursal["total"] == round(precio_pep_g * 2, 2)

    # Segundo cliente en otro hilo
    ok_luis = registrar.invoke({
        "cliente_nombre": "Luis Pérez",
        "tipo_entrega": "domicilio",
        "direccion": "Calle Morelos 45, Centro",
        "items": [{"codigo": "PIZ-MAR-M", "cantidad": 1}],
        "thread_id": "hilo-luis",
        "cliente_id": "cli-luis",
    })
    assert ok_luis["ok"] is True

    # Aislamiento por sesión
    res_ana = mis_pedidos.invoke({"thread_id": "hilo-ana", "cliente_id": "cli-ana"})
    assert len(res_ana["pedidos"]) == 1
    assert res_ana["pedidos"][0]["cliente_nombre"] == "Ana López"


def test_aislamiento_por_thread_id_con_mismo_cliente_por_defecto(bd_prueba):
    bd_prueba.crear_pedido_pendiente(
        thread_id="conv-1",
        cliente_id="cliente-frecuente",
        cliente_nombre="Cliente Uno",
        tipo_entrega="sucursal",
        direccion="Sucursal",
        items_detalle=[{"codigo": "PIZ-MAR-M", "cantidad": 1, "precio_unitario": 165.0, "subtotal": 165.0}],
        total=165.0,
    )
    bd_prueba.crear_pedido_pendiente(
        thread_id="conv-2",
        cliente_id="cliente-frecuente",
        cliente_nombre="Cliente Dos",
        tipo_entrega="sucursal",
        direccion="Sucursal",
        items_detalle=[{"codigo": "PIZ-PEP-G", "cantidad": 1, "precio_unitario": 250.0, "subtotal": 250.0}],
        total=250.0,
    )

    ped_1 = bd_prueba.listar_pedidos_sesion("conv-1", "cliente-frecuente")
    ped_2 = bd_prueba.listar_pedidos_sesion("conv-2", "cliente-frecuente")
    assert [p["cliente_nombre"] for p in ped_1] == ["Cliente Uno"]
    assert [p["cliente_nombre"] for p in ped_2] == ["Cliente Dos"]


def test_limites_maximos_en_registrar_pedido_pendiente(bd_prueba):
    tools = {t.name: t for t in crear_herramientas_pedidos(bd_prueba)}
    registrar = tools["registrar_pedido_pendiente"]

    err_nombre = registrar.invoke({
        "cliente_nombre": "A" * 81,
        "tipo_entrega": "sucursal",
        "direccion": "",
        "items": [{"codigo": "PIZ-MAR-M", "cantidad": 1}],
    })
    assert err_nombre["ok"] is False

    err_dir = registrar.invoke({
        "cliente_nombre": "Ana López",
        "tipo_entrega": "domicilio",
        "direccion": "Calle " + ("X" * 196),
        "items": [{"codigo": "PIZ-MAR-M", "cantidad": 1}],
    })
    assert err_dir["ok"] is False

    err_notas = registrar.invoke({
        "cliente_nombre": "Ana López",
        "tipo_entrega": "sucursal",
        "direccion": "",
        "items": [{"codigo": "PIZ-MAR-M", "cantidad": 1}],
        "notas": "N" * 301,
    })
    assert err_notas["ok"] is False


def test_error_codigo_invalido_o_faltante_incluye_guia_y_opciones(bd_prueba):
    tools = {t.name: t for t in crear_herramientas_pedidos(bd_prueba)}
    for nombre, args in (
        ("calcular_total_pedido", {"items": [{"codigo": "pepperoni grande", "cantidad": 1}]}),
        ("estimar_tiempo_entrega", {"items": [{"codigo": "pepperoni grande", "cantidad": 1}], "tipo_entrega": "domicilio"}),
        (
            "registrar_pedido_pendiente",
            {
                "cliente_nombre": "Ana López",
                "tipo_entrega": "domicilio",
                "direccion": "Calle Hidalgo 120, Centro",
                "items": [{"codigo": "pepperoni grande", "cantidad": 1}],
            },
        ),
        ("estimar_tiempo_entrega", {"items": [{"codigo": "", "cantidad": 1}], "tipo_entrega": "domicilio"}),
    ):
        res = tools[nombre].invoke(args)
        assert res["ok"] is False
        assert "no pidas códigos al cliente" in res["guia"].lower()
        codigos = {o["codigo"] for o in res["opciones_validas"]}
        assert "PIZ-PEP-G" in codigos
        assert all({"codigo", "nombre", "tamano"}.issubset(o.keys()) for o in res["opciones_validas"])

    # Cantidad inválida sigue fallando sin listar opciones de código ni crear pedido
    res_cant = tools["calcular_total_pedido"].invoke({"items": [{"codigo": "PIZ-PEP-G", "cantidad": 25}]})
    assert res_cant["ok"] is False
    assert "opciones_validas" not in res_cant
    assert bd_prueba.listar_pedidos() == []
