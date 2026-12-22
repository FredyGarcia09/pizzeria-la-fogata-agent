import json
from dataclasses import dataclass

from src.herramientas.clima_mcp import consultar_clima_uriangato, calcular_estimacion_entrega


@dataclass
class HerramientaMCPFalsa:
    name: str
    payload: dict

    async def ainvoke(self, args):
        return json.dumps(self.payload)


class ClienteMCPFalso:
    def __init__(self, payload_ubicacion=None, payload_clima=None, error=None):
        self.payload_ubicacion = payload_ubicacion or {
            "results": [{"name": "Uriangato", "latitude": 20.1419, "longitude": -101.1794}]
        }
        self.payload_clima = payload_clima or {
            "current": {"temperature_2m": 22.5, "precipitation": 0.0, "weather_code": 0, "wind_speed_10m": 8.0}
        }
        self.error = error

    async def get_tools(self):
        if self.error:
            raise self.error
        return [
            HerramientaMCPFalsa("openmeteo_search_locations", self.payload_ubicacion),
            HerramientaMCPFalsa("openmeteo_get_forecast", self.payload_clima),
        ]


def test_calculo_estimacion_despejado_vs_lluvia():
    extra_desp, cond_desp = calcular_estimacion_entrega(weather_code=0, precipitation=0.0, wind_speed=10.0, temperature_c=22.0)
    assert extra_desp == 0
    assert "buen clima" in cond_desp.lower() or "sin ajuste" in cond_desp.lower()

    extra_lluvia, cond_lluvia = calcular_estimacion_entrega(weather_code=63, precipitation=3.2, wind_speed=15.0, temperature_c=18.0)
    assert extra_lluvia == 15
    assert "lluvia" in cond_lluvia.lower() or "adversa" in cond_lluvia.lower()

    extra_tormenta, cond_tormenta = calcular_estimacion_entrega(weather_code=95, precipitation=8.0, wind_speed=40.0, temperature_c=14.0)
    assert extra_tormenta == 20
    assert "tormenta" in cond_tormenta.lower()

    extra_frio, _ = calcular_estimacion_entrega(weather_code=0, precipitation=0.0, wind_speed=5.0, temperature_c=9.0)
    assert extra_frio == 10

    extra_viento, _ = calcular_estimacion_entrega(weather_code=0, precipitation=0.0, wind_speed=35.0, temperature_c=20.0)
    assert extra_viento == 10


def test_clima_mcp_primario_despejado(settings_prueba):
    settings_prueba.modo_red = "online"
    def factory(urls):
        return ClienteMCPFalso()

    res = consultar_clima_uriangato(settings_prueba, client_factory=factory)
    assert res["ok"] is True
    assert res["degradado"] is False
    assert res["clima_extra_min"] == 0
    assert "minutos_estimados" not in res
    assert res["fuente"] == "primario"


def test_clima_mcp_fallback_a_respaldo_con_lluvia(settings_prueba):
    settings_prueba.modo_red = "online"
    llamadas = []

    def factory(url):
        llamadas.append(url)
        if url == settings_prueba.mcp_weather_url:
            return ClienteMCPFalso(error=TimeoutError("Timeout primario"))
        return ClienteMCPFalso(
            payload_clima={
                "current": {"temperature_2m": 17.0, "precipitation": 4.5, "weather_code": 65, "wind_speed_10m": 20.0}
            }
        )

    res = consultar_clima_uriangato(settings_prueba, client_factory=factory)
    assert len(llamadas) == 2
    assert res["ok"] is True
    assert res["degradado"] is False
    assert res["clima_extra_min"] == 15
    assert "minutos_estimados" not in res
    assert res["fuente"] == "respaldo"


def test_clima_mcp_ambos_caidos_degradado(settings_prueba):
    settings_prueba.modo_red = "online"
    def factory(url):
        return ClienteMCPFalso(error=RuntimeError("Servicio caído"))

    res = consultar_clima_uriangato(settings_prueba, client_factory=factory)
    assert res["ok"] is False
    assert res["degradado"] is True
    assert res["clima_extra_min"] == 0
    assert "minutos_estimados" not in res
    assert "rango_estimado_minutos" not in res
    assert "factores ambientales" in res["nota_ambiental"].lower()
    assert any("RuntimeError" in err and "Servicio caído" in err for err in res["errores"])


def test_clima_mcp_respaldo_usa_args_schema(settings_prueba):
    settings_prueba.modo_red = "online"
    llamadas_args = []

    class ToolRespaldoEsquema:
        def __init__(self, name, args_schema, payload):
            self.name = name
            self.args_schema = args_schema
            self.payload = payload

        async def ainvoke(self, args):
            llamadas_args.append((self.name, args))
            return json.dumps(self.payload)

    class ClienteRespaldo:
        def __init__(self, schema):
            self.schema = schema

        async def get_tools(self):
            return [
                ToolRespaldoEsquema(
                    "weather_forecast",
                    self.schema,
                    {"current": {"temperature_2m": 21.0, "precipitation": 0.0, "weather_code": 1, "wind_speed_10m": 5.0}},
                )
            ]

    # Esquema con lat/lon/current (string)
    esquema_lat_lon = {
        "type": "object",
        "properties": {
            "lat": {"type": "number"},
            "lon": {"type": "number"},
            "current": {"type": "string"},
        },
        "required": ["lat", "lon"],
    }

    def factory_lat_lon(url):
        if url == settings_prueba.mcp_weather_url:
            return ClienteMCPFalso(error=TimeoutError("Timeout primario"))
        return ClienteRespaldo(esquema_lat_lon)

    res1 = consultar_clima_uriangato(settings_prueba, client_factory=factory_lat_lon)
    assert res1["ok"] is True
    assert res1["fuente"] == "respaldo"
    assert llamadas_args[-1][1]["lat"] == 20.1419
    assert llamadas_args[-1][1]["lon"] == -101.1794
    assert isinstance(llamadas_args[-1][1]["current"], str)

    # Esquema con city
    esquema_city = {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    }
    res2 = consultar_clima_uriangato(
        settings_prueba,
        client_factory=lambda u: ClienteMCPFalso(error=TimeoutError("x")) if u == settings_prueba.mcp_weather_url else ClienteRespaldo(esquema_city),
    )
    assert res2["ok"] is True
    assert llamadas_args[-1][1] == {"city": "Uriangato"}

    # Esquema con campo requerido desconocido -> falla limpiamente y cae en degradado
    esquema_invalido = {
        "type": "object",
        "properties": {"api_secret": {"type": "string"}},
        "required": ["api_secret"],
    }
    res3 = consultar_clima_uriangato(
        settings_prueba,
        client_factory=lambda u: ClienteMCPFalso(error=TimeoutError("x")) if u == settings_prueba.mcp_weather_url else ClienteRespaldo(esquema_invalido),
    )
    assert res3["ok"] is False
    assert res3["degradado"] is True
    assert any("api_secret" in e for e in res3["errores"])


def test_clima_mcp_formato_markdown_real(settings_prueba):
    settings_prueba.modo_red = "online"
    class ToolMd:
        def __init__(self, name, texto):
            self.name = name
            self.texto = texto

        async def ainvoke(self, args):
            return [{"type": "text", "text": self.texto}]

    class ClienteMd:
        async def get_tools(self):
            return [
                ToolMd("openmeteo_search_locations", "**Uriangato** (MX) — 20.14162, -101.17875"),
                ToolMd(
                    "openmeteo_get_forecast",
                    "temperature_2m: 13.4 | precipitation: 0 | weather_code: 3 | wind_speed_10m: 4.3",
                ),
            ]

    res = consultar_clima_uriangato(settings_prueba, client_factory=lambda _: ClienteMd())
    assert res["ok"] is True
    assert res["latitud"] == 20.14162
    assert res["temperatura_c"] == 13.4
    assert res["weather_code"] == 3
    assert res["clima_extra_min"] == 0
