import inspect
import math
from typing import Any, Callable

from langchain_core.tools import tool

from src.base_datos import BaseDatosFogata

MAX_LEN_NOMBRE = 80
MAX_LEN_DIRECCION = 200
MAX_LEN_NOTAS = 300

CODIGOS_TORMENTA = {95, 96, 99}
CODIGOS_LLUVIA = {
    51, 53, 55, 56, 57,
    61, 63, 65, 66, 67,
    71, 73, 75, 77,
    80, 81, 82, 85, 86,
}
NOTA_AMBIENTAL_OFFLINE = "El tiempo estimado está sujeto a variaciones por factores ambientales."


def validar_cantidad_entera(valor: Any) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise ValueError("La cantidad debe ser un número entero entre 1 y 20.")
    if valor < 1 or valor > 20:
        raise ValueError("La cantidad permitida por producto es de 1 a 20 unidades.")
    return valor


class ErrorCodigoProducto(ValueError):
    """Error de código faltante o inexistente en el catálogo SQLite."""


def construir_error_items(bd: BaseDatosFogata, exc: ValueError) -> dict[str, Any]:
    if isinstance(exc, ErrorCodigoProducto):
        return {
            "ok": False,
            "error": str(exc),
            "guia": "Usa el codigo exacto del menú; no pidas códigos al cliente.",
            "opciones_validas": [
                {"codigo": p["codigo"], "nombre": p["nombre"], "tamano": p["tamano"]}
                for p in bd.listar_productos()
            ],
        }
    return {"ok": False, "error": str(exc)}


def calcular_items_contra_bd(
    bd: BaseDatosFogata, items: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], float]:
    if not isinstance(items, list) or not items:
        raise ValueError("Debes indicar al menos un producto para el pedido.")

    agrupados: dict[str, int] = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Cada elemento del pedido debe incluir código y cantidad.")
        codigo = str(item.get("codigo", "")).strip().upper()
        if not codigo:
            raise ErrorCodigoProducto("Falta el código del producto.")
        cantidad = validar_cantidad_entera(item.get("cantidad"))
        nueva_cant = agrupados.get(codigo, 0) + cantidad
        validar_cantidad_entera(nueva_cant)
        agrupados[codigo] = nueva_cant

    productos_bd = bd.obtener_productos_por_codigos(list(agrupados.keys()))
    faltantes = [c for c in agrupados if c not in productos_bd]
    if faltantes:
        raise ErrorCodigoProducto(f"Productos no encontrados en el catálogo: {', '.join(faltantes)}")

    detalle: list[dict[str, Any]] = []
    total = 0.0
    for codigo, cantidad in agrupados.items():
        prod = productos_bd[codigo]
        subtotal = round(float(prod["precio"]) * cantidad, 2)
        total = round(total + subtotal, 2)
        detalle.append({
            "codigo": prod["codigo"],
            "nombre": prod["nombre"],
            "categoria": prod["categoria"],
            "tamano": prod["tamano"],
            "cantidad": cantidad,
            "precio_unitario": float(prod["precio"]),
            "subtotal": subtotal,
        })
    return detalle, total


def _contar_unidades_preparacion(
    items: list[dict[str, Any]],
    catalogo_por_codigo: dict[str, dict[str, Any]],
) -> tuple[int, int, int]:
    """Devuelve (medianas, grandes, complementos). Bebidas suman +0."""
    medianas = 0
    grandes = 0
    complementos = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        codigo = str(item.get("codigo", "")).strip().upper()
        cantidad_raw = item.get("cantidad", 0)
        try:
            cantidad = int(cantidad_raw)
        except (TypeError, ValueError):
            continue
        if cantidad <= 0:
            continue

        prod = catalogo_por_codigo.get(codigo)
        categoria = str(prod["categoria"] if prod else item.get("categoria", "")).strip().lower()
        tamano = str(prod["tamano"] if prod else item.get("tamano", "")).strip().lower()

        if categoria == "bebida" or codigo.startswith("BEB-"):
            continue
        if categoria == "complemento" or codigo.startswith("COM-"):
            complementos += cantidad
        elif categoria == "pizza" or codigo.startswith("PIZ-"):
            if "grande" in tamano or codigo.endswith("-G"):
                grandes += cantidad
            else:
                medianas += cantidad
    return medianas, grandes, complementos


def _evaluar_extra_clima(
    clima: dict[str, Any],
    *,
    extra_lluvia: int,
    extra_tormenta: int,
    extra_frio_viento: int,
    umbral_frio_c: float,
    umbral_viento_kmh: float,
) -> tuple[int, str]:
    code = int(clima.get("weather_code", 0) or 0)
    precip = float(clima.get("precipitacion_mm", 0.0) or 0.0)
    viento = float(clima.get("viento_kmh", 0.0) or 0.0)
    temp_raw = clima.get("temperatura_c")
    temp = float(temp_raw) if temp_raw is not None else None

    candidatos: list[tuple[int, str]] = []
    if code in CODIGOS_TORMENTA:
        candidatos.append((extra_tormenta, "tormenta"))
    if code in CODIGOS_LLUVIA or precip > 0.2:
        candidatos.append((extra_lluvia, "lluvia"))
    if temp is not None and temp <= umbral_frio_c:
        candidatos.append((extra_frio_viento, "baja temperatura"))
    if viento >= umbral_viento_kmh:
        candidatos.append((extra_frio_viento, "viento fuerte"))

    if not candidatos:
        return 0, ""
    return max(candidatos, key=lambda par: par[0])


def _llamar_clima_fn(fn: Callable[..., dict[str, Any]], herramienta: str) -> dict[str, Any]:
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    if not params:
        return fn()
    if "herramienta" in sig.parameters:
        return fn(herramienta=herramienta)
    primero = params[0]
    if primero.kind in (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.VAR_POSITIONAL,
    ):
        return fn(herramienta)
    return fn()


def estimar_tiempo_pedido(
    bd: BaseDatosFogata,
    items: list[dict[str, Any]],
    tipo_entrega: str = "domicilio",
    *,
    modo_red: str = "offline",
    politica_ajustable: dict[str, Any] | None = None,
    consultar_clima_fn: Callable[..., dict[str, Any]] | None = None,
    excluir_pedido_id: int | None = None,
    herramienta_clima: str = "estimar_tiempo_entrega",
) -> dict[str, Any]:
    """Calcula determinísticamente el tiempo estimado de un pedido usando la cola real de cocina y reglas de clima."""
    modo = str(tipo_entrega or "domicilio").strip().lower()
    if modo not in {"domicilio", "sucursal"}:
        return {"ok": False, "error": "El tipo de entrega debe ser 'domicilio' o 'sucursal'."}

    try:
        detalle, _ = calcular_items_contra_bd(bd, items)
    except ValueError as exc:
        return construir_error_items(bd, exc)

    cfg = politica_ajustable or {}
    capacidad_horno = max(1, int(cfg.get("capacidad_horno", 2)))
    base_prep = int(cfg.get("tiempo_base_prep_min", 20))
    min_mediana = int(cfg.get("min_pizza_mediana", 5))
    min_grande = int(cfg.get("min_pizza_grande", 7))
    min_complemento = int(cfg.get("min_complemento", 2))
    traslado_base = int(cfg.get("traslado_base_min", 15))
    extra_lluvia = int(cfg.get("clima_extra_lluvia_min", 15))
    extra_tormenta = int(cfg.get("clima_extra_tormenta_min", 20))
    extra_frio_viento = int(cfg.get("clima_extra_frio_viento_min", 10))
    umbral_frio_c = float(cfg.get("umbral_frio_c", 10))
    umbral_viento_kmh = float(cfg.get("umbral_viento_kmh", 35))

    catalogo = {p["codigo"].upper(): p for p in bd.listar_productos()}
    m_act, g_act, c_act = _contar_unidades_preparacion(detalle, catalogo)
    prep_actual = base_prep + (min_mediana * m_act) + (min_grande * g_act) + (min_complemento * c_act)

    pedidos_activos = bd.listar_pedidos_activos_cocina(excluir_pedido_id=excluir_pedido_id)
    carga_cola = 0
    for ped in pedidos_activos:
        m_i, g_i, c_i = _contar_unidades_preparacion(ped.get("items") or [], catalogo)
        carga_cola += 8 + (min_mediana * m_i) + (min_grande * g_i) + (min_complemento * c_i)

    espera_cola = math.ceil(carga_cola / capacidad_horno) if pedidos_activos else 0
    traslado = traslado_base if modo == "domicilio" else 0

    modo_red_norm = str(modo_red or "offline").strip().lower()
    clima_consultado = False
    clima_extra = 0
    mencionar_clima = False
    motivo_clima = ""
    aviso_clima = ""
    nota_ambiental = ""

    if modo_red_norm == "online":
        if modo == "domicilio" and consultar_clima_fn is not None:
            clima = _llamar_clima_fn(consultar_clima_fn, herramienta_clima)
            if isinstance(clima, dict) and clima.get("ok"):
                clima_consultado = True
                clima_extra, motivo_clima = _evaluar_extra_clima(
                    clima,
                    extra_lluvia=extra_lluvia,
                    extra_tormenta=extra_tormenta,
                    extra_frio_viento=extra_frio_viento,
                    umbral_frio_c=umbral_frio_c,
                    umbral_viento_kmh=umbral_viento_kmh,
                )
                if clima_extra > 0:
                    mencionar_clima = True
                    aviso_clima = f"Puede tardar unos {clima_extra} minutos adicionales por {motivo_clima}."
            else:
                nota_ambiental = NOTA_AMBIENTAL_OFFLINE
    else:
        nota_ambiental = NOTA_AMBIENTAL_OFFLINE

    if nota_ambiental:
        instruccion_respuesta = (
            "NO afirmes que el clima actual es bueno ni que no afecta el pedido, "
            "ni menciones que no pudiste consultar el clima o que no hay internet. "
            "Indica de forma natural que el tiempo estimado está sujeto a variaciones "
            "por factores ambientales (como el clima o el tráfico)."
        )
    elif clima_consultado and clima_extra > 0:
        instruccion_respuesta = f"Avisa amablemente que puede tardar unos minutos adicionales por {motivo_clima}."
    elif clima_consultado:
        instruccion_respuesta = "Clima favorable verificado: NO menciones el clima en tu respuesta."
    else:
        instruccion_respuesta = "No menciones el clima en tu respuesta."

    tiempo_total = prep_actual + espera_cola + traslado + clima_extra
    partes_msg = [f"Tiempo estimado: {tiempo_total} minutos."]
    if aviso_clima:
        partes_msg.append(aviso_clima)
    elif nota_ambiental:
        partes_msg.append(nota_ambiental)

    return {
        "ok": True,
        "modo_red": modo_red_norm,
        "tipo_entrega": modo,
        "prep_actual_min": prep_actual,
        "espera_cola_min": espera_cola,
        "pedidos_en_cola": len(pedidos_activos),
        "traslado_min": traslado,
        "clima_consultado": clima_consultado,
        "clima_extra_min": clima_extra,
        "tiempo_total_min": tiempo_total,
        "mencionar_clima": mencionar_clima,
        "motivo_clima": motivo_clima,
        "aviso_clima": aviso_clima,
        "nota_ambiental": nota_ambiental,
        "instruccion_respuesta": instruccion_respuesta,
        "mensaje": " ".join(partes_msg),
    }


def crear_herramientas_pedidos(
    bd: BaseDatosFogata,
    *,
    obtener_modo_red: Callable[[], str] | None = None,
    politica_ajustable: dict[str, Any] | None = None,
    consultar_clima_fn: Callable[..., dict[str, Any]] | None = None,
) -> list[Any]:
    """Crea las herramientas deterministas sobre SQLite para el menú, tiempos y pedidos."""

    def _modo_red_actual() -> str:
        return obtener_modo_red() if obtener_modo_red else "offline"

    @tool
    def consultar_menu(categoria: str = "") -> dict[str, Any]:
        """Consulta el menú oficial vigente de Pizzería La Fogata en SQLite.
        Args:
            categoria: Filtro opcional ('pizza', 'complemento' o 'bebida'). Vacío devuelve todo.
        """
        productos = bd.listar_productos(categoria or None)
        return {"ok": True, "total_productos": len(productos), "productos": productos}

    @tool
    def calcular_total_pedido(items: list[dict[str, Any]]) -> dict[str, Any]:
        """Calcula de forma determinista el total de un pedido usando precios oficiales de SQLite.
        Args:
            items: Lista de objetos con 'codigo' (ej. 'PIZ-PEP-G') y 'cantidad' (entero 1..20).
        """
        try:
            detalle, total = calcular_items_contra_bd(bd, items)
            return {"ok": True, "detalle": detalle, "total": total, "moneda": "MXN"}
        except ValueError as exc:
            return construir_error_items(bd, exc)

    @tool
    def estimar_tiempo_entrega(
        items: list[dict[str, Any]],
        tipo_entrega: str = "domicilio",
    ) -> dict[str, Any]:
        """Calcula el tiempo estimado de entrega o recolección considerando la cola real de cocina y las reglas de clima.
        Args:
            items: Lista de objetos con 'codigo' y 'cantidad'.
            tipo_entrega: 'domicilio' o 'sucursal'.
        """
        return estimar_tiempo_pedido(
            bd,
            items,
            tipo_entrega=tipo_entrega,
            modo_red=_modo_red_actual(),
            politica_ajustable=politica_ajustable,
            consultar_clima_fn=consultar_clima_fn,
            herramienta_clima="estimar_tiempo_entrega",
        )

    @tool
    def registrar_pedido_pendiente(
        cliente_nombre: str,
        tipo_entrega: str,
        direccion: str,
        items: list[dict[str, Any]],
        notas: str = "",
        thread_id: str = "web-default",
        cliente_id: str = "anonimo",
    ) -> dict[str, Any]:
        """Registra un pedido en estado PENDIENTE para aprobación humana antes de confirmarlo.
        Args:
            cliente_nombre: Nombre de quien realiza el pedido.
            tipo_entrega: 'domicilio' o 'sucursal'.
            direccion: Dirección completa en Uriangato (obligatoria si es domicilio, mínimo 5 caracteres).
            items: Lista de objetos {'codigo': str, 'cantidad': int 1..20}.
            notas: Indicaciones opcionales como 'sin jalapeño'.
            thread_id: Identificador de la conversación.
            cliente_id: Identificador del cliente.
        """
        nombre = (cliente_nombre or "").strip()
        if len(nombre) < 2:
            return {"ok": False, "error": "Indica un nombre válido para el pedido."}
        if len(nombre) > MAX_LEN_NOMBRE:
            return {"ok": False, "error": f"El nombre no debe exceder {MAX_LEN_NOMBRE} caracteres."}

        modo = (tipo_entrega or "").strip().lower()
        if modo not in {"domicilio", "sucursal"}:
            return {"ok": False, "error": "El tipo de entrega debe ser 'domicilio' o 'sucursal'."}

        dir_limpia = (direccion or "").strip()
        if modo == "domicilio" and len(dir_limpia) < 5:
            return {
                "ok": False,
                "error": "Para entrega a domicilio necesitamos una dirección completa (mínimo 5 caracteres).",
            }
        if modo == "domicilio" and len(dir_limpia) > MAX_LEN_DIRECCION:
            return {"ok": False, "error": f"La dirección no debe exceder {MAX_LEN_DIRECCION} caracteres."}
        if modo == "sucursal":
            dir_limpia = "Recolección en sucursal (Av. Hidalgo #142, Centro)"

        notas_limpias = (notas or "").strip()
        if len(notas_limpias) > MAX_LEN_NOTAS:
            return {"ok": False, "error": f"Las notas no deben exceder {MAX_LEN_NOTAS} caracteres."}

        try:
            detalle, total = calcular_items_contra_bd(bd, items)
        except ValueError as exc:
            return construir_error_items(bd, exc)

        pedido = bd.crear_pedido_pendiente(
            thread_id=(thread_id or "web-default").strip(),
            cliente_id=(cliente_id or "anonimo").strip(),
            cliente_nombre=nombre,
            tipo_entrega=modo,
            direccion=dir_limpia,
            items_detalle=detalle,
            total=total,
            notas=notas_limpias,
        )
        estimacion = estimar_tiempo_pedido(
            bd,
            items,
            tipo_entrega=modo,
            modo_red=_modo_red_actual(),
            politica_ajustable=politica_ajustable,
            consultar_clima_fn=consultar_clima_fn,
            excluir_pedido_id=int(pedido["id"]),
            herramienta_clima="registrar_pedido_pendiente",
        )
        return {
            "ok": True,
            "pedido_id": pedido["id"],
            "estado": pedido["estado"],
            "total": pedido["total"],
            "detalle": pedido["items"],
            "estimacion_tiempo": estimacion,
            "mensaje": f"Pedido #{pedido['id']} registrado como PENDIENTE de aprobación. {estimacion.get('mensaje', '')}".strip(),
        }

    @tool
    def consultar_mis_pedidos(thread_id: str = "web-default", cliente_id: str = "") -> dict[str, Any]:
        """Consulta los pedidos asociados únicamente a la conversación o cliente actual.
        Args:
            thread_id: Identificador de la conversación actual.
            cliente_id: Identificador del cliente actual.
        """
        pedidos = bd.listar_pedidos_sesion(thread_id=thread_id, cliente_id=cliente_id)
        resumen = [
            {
                "id": p["id"],
                "cliente_nombre": p["cliente_nombre"],
                "tipo_entrega": p["tipo_entrega"],
                "total": p["total"],
                "estado": p["estado"],
                "creado_en": p["creado_en"],
            }
            for p in pedidos
        ]
        return {"ok": True, "pedidos": resumen}

    return [
        consultar_menu,
        calcular_total_pedido,
        estimar_tiempo_entrega,
        registrar_pedido_pendiente,
        consultar_mis_pedidos,
    ]
