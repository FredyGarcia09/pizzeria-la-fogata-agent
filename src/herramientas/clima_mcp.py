import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import re
from typing import Any, Callable

from langchain_core.tools import tool
from langchain_mcp_adapters.client import MultiServerMCPClient

from src.config import Settings
from src.seguridad.guardia_red import GuardiaRed

CODIGOS_TORMENTA = {95, 96, 99}
CODIGOS_LLUVIA = {
    51, 53, 55, 56, 57,
    61, 63, 65, 66, 67,
    71, 73, 75, 77,
    80, 81, 82, 85, 86,
}
CODIGOS_LLUVIA_ADVERSO = CODIGOS_LLUVIA | CODIGOS_TORMENTA
NOTA_AMBIENTAL = "El tiempo estimado está sujeto a variaciones por factores ambientales."


def calcular_estimacion_entrega(
    weather_code: int | float | None,
    precipitation: float | None,
    wind_speed: float | None = None,
    temperature_c: float | None = None,
    politica_ajustable: dict[str, Any] | None = None,
) -> tuple[int, str]:
    """Calcula el ajuste climático U5 (+0/+10/+15/+20 min) tomando el mayor factor adverso."""
    cfg = politica_ajustable or {}
    extra_tormenta = int(cfg.get("clima_extra_tormenta_min", 20))
    extra_lluvia = int(cfg.get("clima_extra_lluvia_min", 15))
    extra_frio_viento = int(cfg.get("clima_extra_frio_viento_min", 10))
    umbral_frio_c = float(cfg.get("umbral_frio_c", 10))
    umbral_viento_kmh = float(cfg.get("umbral_viento_kmh", 35))

    code = int(weather_code) if weather_code is not None else 0
    precip = float(precipitation or 0.0)
    viento = float(wind_speed or 0.0)
    temp = float(temperature_c) if temperature_c is not None else None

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
        return 0, "Buen clima (sin ajuste adicional)"
    extra_min, motivo = max(candidatos, key=lambda par: par[0])
    return extra_min, f"Clima adverso por {motivo} (+{extra_min} min)"


def _decodificar_respuesta_mcp(crudo: Any) -> dict[str, Any]:
    if isinstance(crudo, dict):
        return crudo
    if isinstance(crudo, list):
        textos = []
        for bloque in crudo:
            if isinstance(bloque, dict) and "text" in bloque:
                textos.append(str(bloque["text"]))
            else:
                textos.append(str(bloque))
        crudo = "\n".join(textos)
    if isinstance(crudo, str):
        texto = crudo.strip()
        try:
            data = json.loads(texto)
            if isinstance(data, dict):
                return data
            if isinstance(data, list):
                return {"results": data}
        except json.JSONDecodeError:
            return {"raw_text": texto}
    return {}


def _extraer_coordenadas(datos: dict[str, Any]) -> tuple[float, float]:
    resultados = datos.get("results") or datos.get("locations") or []
    if isinstance(resultados, list) and resultados:
        primero = resultados[0]
        lat = primero.get("latitude")
        lon = primero.get("longitude")
        if lat is not None and lon is not None:
            return float(lat), float(lon)
    raw = str(datos.get("raw_text", ""))
    match = re.search(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", raw)
    if match:
        return float(match.group(1)), float(match.group(2))
    # Coordenadas de respaldo para Uriangato, Guanajuato
    return 20.1419, -101.1794


def _extraer_variables_clima(datos: dict[str, Any]) -> tuple[int, float, float, float | None]:
    raw = str(datos.get("raw_text", ""))
    if raw:
        m_temp = re.search(r"temperature_2m:\s*(-?\d+(?:\.\d+)?)", raw)
        m_prec = re.search(r"precipitation:\s*(-?\d+(?:\.\d+)?)", raw)
        m_code = re.search(r"weather_code:\s*(\d+)", raw)
        m_wind = re.search(r"wind_speed_10m:\s*(-?\d+(?:\.\d+)?)", raw)
        if m_temp or m_code or m_prec:
            return (
                int(m_code.group(1)) if m_code else 0,
                float(m_prec.group(1)) if m_prec else 0.0,
                float(m_wind.group(1)) if m_wind else 0.0,
                float(m_temp.group(1)) if m_temp else None,
            )
    actual = datos.get("current") or datos.get("current_weather") or datos
    code = actual.get("weather_code", actual.get("weathercode", 0))
    precip = actual.get("precipitation", 0.0)
    viento = actual.get("wind_speed_10m", actual.get("windspeed", 0.0))
    temp = actual.get("temperature_2m", actual.get("temperature"))
    return int(code or 0), float(precip or 0.0), float(viento or 0.0), (float(temp) if temp is not None else None)


def _client_factory_por_defecto(url: str, timeout: float) -> MultiServerMCPClient:
    return MultiServerMCPClient(
        {
            "open_meteo": {
                "transport": "streamable_http",
                "url": url,
                "timeout": timeout,
            }
        }
    )


def _extraer_esquema_herramienta(herramienta: Any) -> tuple[dict[str, Any], set[str]]:
    esquema = getattr(herramienta, "args_schema", None)
    if esquema is None:
        return {}, set()
    if isinstance(esquema, dict):
        props = dict(esquema.get("properties") or {})
        req = set(esquema.get("required") or [])
        return props, req
    if hasattr(esquema, "model_json_schema"):
        data = esquema.model_json_schema()
        return dict(data.get("properties") or {}), set(data.get("required") or [])
    return {}, set()


def _valor_para_campo_clima(
    campo: str,
    info: dict[str, Any],
    lat: float,
    lon: float,
    ciudad: str,
    pais: str,
) -> Any:
    clave = campo.lower()
    variables = ["temperature_2m", "precipitation", "weather_code", "wind_speed_10m"]
    tipo = info.get("type")
    valores = {
        "latitude": lat,
        "lat": lat,
        "longitude": lon,
        "lon": lon,
        "lng": lon,
        "current_variables": ",".join(variables) if tipo == "string" else variables,
        "current": ",".join(variables) if tipo == "string" else variables,
        "variables": ",".join(variables) if tipo == "string" else variables,
        "forecast_days": 1,
        "days": 1,
        "timezone": "America/Mexico_City",
        "city": ciudad,
        "ciudad": ciudad,
        "location": f"{ciudad}, {pais}",
        "name": ciudad,
        "query": f"{ciudad}, {pais}",
        "q": f"{ciudad}, {pais}",
        "country": pais,
    }
    return valores.get(clave)


def _construir_args_ubicacion(
    herramienta: Any,
    ciudad: str,
    pais: str,
) -> dict[str, Any]:
    base = {
        "name": ciudad,
        "country": pais,
        "count": 1,
        "language": "es",
    }
    props, req = _extraer_esquema_herramienta(herramienta)
    if not props:
        return base
    args: dict[str, Any] = {}
    for k, info in props.items():
        val = _valor_para_campo_clima(k, info if isinstance(info, dict) else {}, 20.1419, -101.1794, ciudad, pais)
        if k == "count":
            val = 1
        elif k == "language":
            val = "es"
        if val is not None:
            args[k] = val
    faltantes = [r for r in req if r not in args]
    if faltantes:
        raise ValueError(f"Esquema de ubicación requiere parámetros no soportados: {', '.join(faltantes)}")
    return args


def _construir_args_clima(
    herramienta: Any,
    lat: float,
    lon: float,
    ciudad: str,
    pais: str,
) -> dict[str, Any]:
    props, req = _extraer_esquema_herramienta(herramienta)
    if not props:
        if getattr(herramienta, "name", "") == "openmeteo_get_forecast":
            return {
                "latitude": lat,
                "longitude": lon,
                "current_variables": ["temperature_2m", "precipitation", "weather_code", "wind_speed_10m"],
                "forecast_days": 1,
                "timezone": "America/Mexico_City",
            }
        return {"latitude": lat, "longitude": lon}

    args: dict[str, Any] = {}
    for k, info in props.items():
        val = _valor_para_campo_clima(k, info if isinstance(info, dict) else {}, lat, lon, ciudad, pais)
        if val is not None:
            args[k] = val

    faltantes = [r for r in req if r not in args]
    if faltantes:
        raise ValueError(f"Esquema MCP requiere parámetros no soportados: {', '.join(faltantes)}")
    return args


def _resumen_error_seguro(exc: Exception, max_len: int = 120) -> str:
    texto = " ".join(str(exc).split())
    texto = re.sub(r"https?://\S+", "[url]", texto)
    if len(texto) > max_len:
        texto = texto[:max_len] + "..."
    return texto


async def _consultar_en_endpoint(
    url: str,
    ciudad: str,
    pais: str,
    timeout: float,
    client_factory: Callable[[str], Any] | None = None,
    politica_ajustable: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cliente = client_factory(url) if client_factory else _client_factory_por_defecto(url, timeout)
    herramientas = await asyncio.wait_for(cliente.get_tools(), timeout=timeout)
    mapa = {t.name: t for t in herramientas}

    lat, lon = 20.1419, -101.1794
    if "openmeteo_search_locations" in mapa:
        tool_loc = mapa["openmeteo_search_locations"]
        loc_raw = await asyncio.wait_for(
            tool_loc.ainvoke(_construir_args_ubicacion(tool_loc, ciudad, pais)),
            timeout=timeout,
        )
        loc_data = _decodificar_respuesta_mcp(loc_raw)
        lat, lon = _extraer_coordenadas(loc_data)

    herramienta_clima = mapa.get("openmeteo_get_forecast") or next(
        (t for n, t in mapa.items() if "forecast" in n or "weather" in n), None
    )
    if herramienta_clima is None:
        raise RuntimeError("El servidor MCP no expone una herramienta de pronóstico de clima.")

    args_clima = _construir_args_clima(herramienta_clima, lat, lon, ciudad, pais)
    clima_raw = await asyncio.wait_for(
        herramienta_clima.ainvoke(args_clima),
        timeout=timeout,
    )

    clima_data = _decodificar_respuesta_mcp(clima_raw)
    code, precip, viento, temp = _extraer_variables_clima(clima_data)
    clima_extra_min, condicion = calcular_estimacion_entrega(
        code,
        precip,
        viento,
        temp,
        politica_ajustable=politica_ajustable,
    )
    mensaje = (
        f"Clima actual en {ciudad}: {condicion}. Ajuste adicional estimado por clima: +{clima_extra_min} minutos."
        if clima_extra_min > 0
        else f"Clima actual en {ciudad}: {condicion}. Sin ajuste adicional por clima."
    )
    return {
        "ok": True,
        "degradado": False,
        "ciudad": f"{ciudad}, {pais}",
        "latitud": lat,
        "longitud": lon,
        "temperatura_c": temp,
        "precipitacion_mm": precip,
        "viento_kmh": viento,
        "weather_code": code,
        "clima_extra_min": clima_extra_min,
        "condicion": condicion,
        "mensaje": mensaje,
    }


def _correr_corutina(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def consultar_clima_uriangato(
    settings: Settings,
    ciudad: str = "Uriangato",
    pais: str = "MX",
    client_factory: Callable[[str], Any] | None = None,
    guardia_red: GuardiaRed | None = None,
    herramienta: str = "consultar_clima_entrega",
) -> dict[str, Any]:
    guardia = guardia_red or GuardiaRed(
        obtener_modo_red=lambda: settings.modo_red,
        dominios_permitidos=settings.dominios_permitidos_online,
    )
    endpoints = [("primario", settings.mcp_weather_url)]
    if settings.mcp_weather_backup_url:
        endpoints.append(("respaldo", settings.mcp_weather_backup_url))

    errores: list[str] = []
    bloqueado_alguno = False
    offline_bloqueado = False
    for nombre_fuente, url in endpoints:
        if not url:
            continue
        verificacion = guardia.verificar_url(
            url,
            servicio="mcp_clima",
            herramienta=herramienta,
        )
        if not verificacion["permitido"]:
            bloqueado_alguno = True
            if verificacion.get("modo_red") == "offline":
                offline_bloqueado = True
                errores.append(f"{nombre_fuente}: bloqueado en modo offline")
                break
            errores.append(f"{nombre_fuente}: {verificacion['motivo']}")
            continue
        try:
            res = _correr_corutina(
                _consultar_en_endpoint(
                    url=url,
                    ciudad=ciudad,
                    pais=pais,
                    timeout=settings.mcp_timeout_seconds,
                    client_factory=client_factory,
                    politica_ajustable=settings.politica_ajustable,
                )
            )
            res["fuente"] = nombre_fuente
            return res
        except Exception as exc:
            resumen = _resumen_error_seguro(exc)
            detalle_err = f"{nombre_fuente}: {type(exc).__name__}" + (f" ({resumen})" if resumen else "")
            errores.append(detalle_err)

    resultado: dict[str, Any] = {
        "ok": False,
        "degradado": True,
        "bloqueado_por_red": bloqueado_alguno,
        "modo_offline": offline_bloqueado,
        "ciudad": f"{ciudad}, {pais}",
        "clima_extra_min": 0,
        "nota_ambiental": NOTA_AMBIENTAL,
        "condicion": "Modo offline" if offline_bloqueado else "No disponible temporalmente",
        "errores": errores,
        "mensaje": (
            NOTA_AMBIENTAL
            if offline_bloqueado
            else (
                "Sin datos de clima en tiempo real; se aplica el cálculo de cocina y traslado "
                f"sin ajuste extra. {NOTA_AMBIENTAL}"
            )
        ),
    }
    return resultado


def crear_herramienta_clima(
    settings: Settings,
    guardia_red: GuardiaRed | None = None,
) -> Any:
    """Crea la herramienta para obtener el ajuste climático de entrega."""

    @tool
    def consultar_clima_entrega(ciudad: str = "Uriangato") -> dict[str, Any]:
        """Consulta el clima actual en Uriangato mediante el servicio meteorológico remoto
        para obtener el ajuste climático U5 (+0, +10, +15 o +20 min) en modo en línea;
        el tiempo total se calcula con estimar_tiempo_entrega.
        Args:
            ciudad: Ciudad de entrega (por defecto 'Uriangato').
        """
        return consultar_clima_uriangato(
            settings,
            ciudad=ciudad or "Uriangato",
            pais="MX",
            guardia_red=guardia_red,
        )

    return consultar_clima_entrega
