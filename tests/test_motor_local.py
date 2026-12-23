from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool

from src.grafo.agente import ServicioAgenteFogata
from src.llm.motor_local import (
    MotorLocalOpenVINO,
    formatear_catalogo_herramientas,
    parsear_tool_call_estricto,
)


class _FakeMetric:
    def __init__(self, mean: float) -> None:
        self.mean = mean


class _FakePerfMetrics:
    def __init__(self, ttft: float = 120.5, tps: float = 14.2, tokens: int = 24) -> None:
        self._ttft = ttft
        self._tps = tps
        self._tokens = tokens

    def get_ttft(self):
        return _FakeMetric(self._ttft)

    def get_throughput(self):
        return _FakeMetric(self._tps)

    def get_num_generated_tokens(self):
        return self._tokens


class _FakePipeline:
    def __init__(self, respuestas: list[str]) -> None:
        self._respuestas = list(respuestas)
        self.prompts: list[str] = []

    def generate(self, prompt: str, config=None):
        del config
        self.prompts.append(prompt)
        texto = self._respuestas.pop(0) if self._respuestas else "Listo."
        return SimpleNamespace(texts=[texto], perf_metrics=_FakePerfMetrics())


def _herramientas_prueba():
    @tool
    def consultar_menu(categoria: str = "") -> dict:
        """Consulta el menú oficial de pizzas."""
        return {"ok": True, "categoria": categoria}

    @tool
    def registrar_pedido_pendiente(
        cliente_nombre: str,
        tipo_entrega: str,
        direccion: str,
        items: list[dict],
    ) -> dict:
        """Registra un pedido pendiente."""
        return {"ok": True}

    return [consultar_menu, registrar_pedido_pendiente]


def test_formatear_catalogo_herramientas_compacto():
    tools = _herramientas_prueba()

    @tool
    def estimar_tiempo_entrega(items: list[dict], tipo_entrega: str = "domicilio") -> dict:
        """Calcula el tiempo estimado de entrega o recolección usando la cola real de cocina y las reglas de clima del negocio. Args: items debe incluir el codigo oficial exacto del catálogo obtenido con consultar_menu y cantidad entera entre 1 y 20; tipo_entrega puede ser domicilio o sucursal."""
        return {"ok": True}

    txt = formatear_catalogo_herramientas([*tools, estimar_tiempo_entrega])
    assert "consultar_menu" in txt
    assert "registrar_pedido_pendiente" in txt
    assert "tool_call" in txt
    assert "Nunca pidas códigos internos al cliente" in txt
    assert "llama primero a consultar_menu" in txt
    # Sin recorte [:110]: conserva Args y final de la descripción
    assert "Args: items debe incluir el codigo oficial exacto" in txt
    assert "tipo_entrega puede ser domicilio o sucursal." in txt


def test_parsear_tool_call_estricto_formatos_y_errores():
    mapa = {t.name: t for t in _herramientas_prueba()}

    # Formato JSON directo
    tc, err = parsear_tool_call_estricto(
        '{"tool_call": {"name": "consultar_menu", "args": {"categoria": "pizza"}}}',
        mapa,
    )
    assert err is None
    assert tc is not None and tc["name"] == "consultar_menu"
    assert tc["args"] == {"categoria": "pizza"}

    # Formato <tool_call> Qwen nativo con coma final recuperable
    tc_q, err_q = parsear_tool_call_estricto(
        '<tool_call>{"name": "consultar_menu", "arguments": {"categoria": "bebida",}}</tool_call>',
        mapa,
    )
    assert err_q is None
    assert tc_q is not None and tc_q["args"] == {"categoria": "bebida"}

    # Respuesta de texto normal
    tc_txt, err_txt = parsear_tool_call_estricto("Hola, ¿en qué puedo ayudarte hoy?", mapa)
    assert tc_txt is None and err_txt is None

    # Herramienta no permitida -> error recuperable
    tc_inv, err_inv = parsear_tool_call_estricto(
        '{"tool_call": {"name": "borrar_bd", "args": {}}}',
        mapa,
    )
    assert tc_inv is None and err_inv is not None

    # Prosa normal que menciona 'tool_call' NO debe disparar reparación JSON
    for prosa in (
        "En este sistema usamos el formato tool_call para consultar datos oficiales.",
        "No hace falta emitir un 'tool_call' porque ya tengo la respuesta.",
        'La palabra "tool_call" aparece aquí solo como ejemplo de texto.',
    ):
        tc_p, err_p = parsear_tool_call_estricto(prosa, mapa)
        assert tc_p is None and err_p is None, f"Falso positivo de JSON en prosa: {prosa}"

    # Argumentos requeridos faltantes -> error recuperable
    tc_falt, err_falt = parsear_tool_call_estricto(
        '{"tool_call": {"name": "registrar_pedido_pendiente", "args": {"cliente_nombre": "Ana"}}}',
        mapa,
    )
    assert tc_falt is None and err_falt is not None


def test_motor_local_invoke_recuperacion_json_y_metricas():
    tools = _herramientas_prueba()
    pipe = _FakePipeline([
        '{"tool_call": {"name": "consultar_menu", "args": INVALIDO}}',
        '{"tool_call": {"name": "consultar_menu", "args": {"categoria": "pizza"}}}',
    ])
    motor = MotorLocalOpenVINO(
        "modelos/qwen3-4b-int4-ov",
        dispositivo="CPU",
        pipeline_factory=lambda ruta, dev: pipe,
    ).bind_tools(tools)

    msg = motor.invoke([
        SystemMessage(content="Asistente La Fogata"),
        HumanMessage(content="Muéstrame las pizzas"),
    ])
    assert isinstance(msg, AIMessage)
    assert len(msg.tool_calls) == 1
    assert msg.tool_calls[0]["name"] == "consultar_menu"
    assert len(pipe.prompts) == 2
    assert motor.ultimas_metricas["recuperacion_json"] is True
    assert motor.ultimas_metricas["ttft_ms"] == 120.5
    assert motor.ultimas_metricas["tokens_por_seg"] == 14.2
    assert motor.ultimas_metricas["ram_mb_tras_inferencia"] > 0


def test_grafo_usa_motor_local_dinamico_con_guardrails(settings_prueba, monkeypatch):
    pipe = _FakePipeline([
        '{"tool_call": {"name": "consultar_menu", "args": {"categoria": "pizza"}}}',
        "Tenemos Pizza Margarita Mediana a $165 MXN y Pepperoni Grande a $250 MXN.",
    ])

    def fake_init_motor(self, modelo_ruta, dispositivo="CPU", **kwargs):
        self.modelo_ruta = __import__("pathlib").Path(modelo_ruta)
        self.dispositivo = dispositivo
        self.max_new_tokens = 384
        self.temperature = 0.2
        self._pipeline_factory = lambda ruta, dev: pipe
        self._pipeline = None
        self._tools = []
        self._mapa_tools = {}
        self.ultimas_metricas = {}

    monkeypatch.setattr(MotorLocalOpenVINO, "__init__", fake_init_motor)

    servicio = ServicioAgenteFogata(settings_prueba, llm=None)
    try:
        res = servicio.procesar_mensaje(
            "¿Qué pizzas tienen en el menú?",
            thread_id="hilo-ov-1",
            cliente_id="cli-ov",
        )
        assert res["ok"] is True
        assert "consultar_menu" in res["herramientas_usadas"]
        assert "$165" in res["respuesta"]
        mon = servicio.obtener_monitoreo()
        assert mon["motor_inferencia"] == "local"
        assert mon["dispositivo"] == "CPU"
        assert mon["ultimo_ttft_ms"] == 120.5
        assert mon["ultimo_tokens_por_seg"] == 14.2
    finally:
        servicio.cerrar()


def test_prompt_offline_sin_elefante_rosa_y_oculta_clima_mcp(settings_prueba, monkeypatch):
    from src.grafo.prompts import construir_prompt_sistema

    prompt_off = construir_prompt_sistema(
        modo_red="offline",
        thread_id="t1",
        cliente_id="c1",
        preferencias="Ninguna",
    ).lower()
    assert "clima favorable" not in prompt_off
    assert "buen clima" not in prompt_off
    assert "verificado en línea" not in prompt_off
    assert "registrar_pedido_pendiente" in prompt_off

    pipe = _FakePipeline(["¡Hola! ¿En qué puedo ayudarte?"])

    def fake_init_motor(self, modelo_ruta, dispositivo="CPU", **kwargs):
        self.modelo_ruta = __import__("pathlib").Path(modelo_ruta)
        self.dispositivo = dispositivo
        self.max_new_tokens = 384
        self.temperature = 0.0
        self._pipeline_factory = lambda ruta, dev: pipe
        self._pipeline = None
        self._tools = []
        self._mapa_tools = {}
        self.herramientas_excluidas = set()
        self.ultimas_metricas = {}

    monkeypatch.setattr(MotorLocalOpenVINO, "__init__", fake_init_motor)
    servicio = ServicioAgenteFogata(settings_prueba, llm=None)
    try:
        servicio.procesar_mensaje("Hola", thread_id="hilo-hide-clima", cliente_id="cli-hc")
        assert "consultar_clima_entrega" not in pipe.prompts[0]
        assert "estimar_tiempo_entrega" in pipe.prompts[0]
        assert "registrar_pedido_pendiente" in pipe.prompts[0]
    finally:
        servicio.cerrar()


def test_motor_local_reintento_correctivo_cuando_alucina_pedido(settings_prueba, monkeypatch):
    pipe = _FakePipeline([
        "Tu pedido se ha registrado como PENDIENTE. Llegará en 25 minutos.",
        '{"tool_call": {"name": "registrar_pedido_pendiente", "args": {"cliente_nombre": "Ana López", "tipo_entrega": "domicilio", "direccion": "Calle Hidalgo 120, Centro", "items": [{"codigo": "PIZ-PEP-G", "cantidad": 1}]}}}',
    ])

    def fake_init_motor(self, modelo_ruta, dispositivo="CPU", **kwargs):
        self.modelo_ruta = __import__("pathlib").Path(modelo_ruta)
        self.dispositivo = dispositivo
        self.max_new_tokens = 384
        self.temperature = 0.0
        self._pipeline_factory = lambda ruta, dev: pipe
        self._pipeline = None
        self._tools = []
        self._mapa_tools = {}
        self.herramientas_excluidas = set()
        self.ultimas_metricas = {}

    monkeypatch.setattr(MotorLocalOpenVINO, "__init__", fake_init_motor)
    servicio = ServicioAgenteFogata(settings_prueba, llm=None)
    try:
        res = servicio.procesar_mensaje(
            "Quiero 1 pepperoni grande a domicilio en Calle Hidalgo 120, Centro, a nombre de Ana López.",
            thread_id="hilo-retry-ord",
            cliente_id="cli-ro",
        )
        assert res["ok"] is True
        assert res["esperando_aprobacion"] is True
        assert len(servicio.bd.listar_pedidos()) == 1
        assert "$250.00" in res["respuesta"]
        assert "42 minutos" in res["respuesta"]
        assert "factores ambientales" in res["respuesta"].lower()
    finally:
        servicio.cerrar()
