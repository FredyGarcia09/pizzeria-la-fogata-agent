import copy
from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from src.seguridad.politica import (
    POLITICA_DEFAULT,
    ConflictoPoliticaError,
    cargar_y_verificar_politica,
    validar_ruta_en_datos,
)

RAIZ_PROYECTO = Path(__file__).resolve().parent.parent


def _a_bool(valor: str | None, defecto: bool = False) -> bool:
    if valor is None or valor == "":
        return defecto
    return valor.strip().lower() in {"1", "true", "si", "sí", "yes", "on"}


@dataclass
class Settings:
    google_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-001"
    mcp_weather_url: str = "https://open-meteo.caseyjhand.com/mcp"
    mcp_weather_backup_url: str = "https://mcp.mcpbundles.com/bundle/open-meteo"
    mcp_timeout_seconds: float = 12.0
    slack_webhook_url: str = ""
    slack_bot_token: str = ""
    slack_channel_id: str = ""
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    langsmith_tracing: bool = False
    langsmith_api_key: str = ""
    langsmith_project: str = "la-fogata-unidad5"
    guardrails_activos: bool = True
    max_pasos_grafo: int = 8
    host: str = "127.0.0.1"
    port: int = 8000
    modo_red: str = "offline"
    motor_inferencia: str = "local"
    modelo_local_ruta: str = "modelos/qwen3-4b-int4-ov"
    dispositivo_local: str = "CPU"
    politica_path: Path = field(default_factory=lambda: RAIZ_PROYECTO / "politica.yaml")
    politica_lock_path: Path = field(default_factory=lambda: RAIZ_PROYECTO / "politica.lock")
    politica: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(POLITICA_DEFAULT))
    datos_dir: Path = field(default_factory=lambda: RAIZ_PROYECTO / "datos")
    conocimiento_dir: Path = field(default_factory=lambda: RAIZ_PROYECTO / "docs" / "conocimiento")

    def __post_init__(self) -> None:
        self.datos_dir = Path(self.datos_dir)
        self.conocimiento_dir = Path(self.conocimiento_dir)
        self.politica_path = Path(self.politica_path)
        self.politica_lock_path = Path(self.politica_lock_path)
        self.datos_dir.mkdir(parents=True, exist_ok=True)
        self.modo_red = "online" if str(self.modo_red).strip().lower() == "online" else "offline"
        self.motor_inferencia = (
            "gemini" if str(self.motor_inferencia).strip().lower() == "gemini" else "local"
        )
        if self.prohibir_offline_con_gemini and self.modo_red == "offline" and self.motor_inferencia == "gemini":
            self.motor_inferencia = "local"
        for ruta in (
            self.db_path,
            self.checkpoints_db_path,
            self.store_db_path,
            self.indice_rag_path,
            self.auditoria_csv_path,
            self.auditoria_jsonl_path,
            self.gobernanza_json_path,
        ):
            validar_ruta_en_datos(ruta, self.datos_dir)

    @property
    def prohibir_offline_con_gemini(self) -> bool:
        bloqueado = self.politica.get("bloqueado", {}) if isinstance(self.politica, dict) else {}
        return bool(bloqueado.get("prohibir_offline_con_gemini", True))

    @property
    def dominios_permitidos_online(self) -> list[str]:
        bloqueado = self.politica.get("bloqueado", {}) if isinstance(self.politica, dict) else {}
        return list(bloqueado.get("dominios_permitidos_online", []))

    @property
    def herramientas_permitidas(self) -> list[str]:
        bloqueado = self.politica.get("bloqueado", {}) if isinstance(self.politica, dict) else {}
        return list(bloqueado.get("herramientas_permitidas", []))

    @property
    def politica_ajustable(self) -> dict[str, Any]:
        if isinstance(self.politica, dict) and isinstance(self.politica.get("ajustable"), dict):
            return self.politica["ajustable"]
        return dict(POLITICA_DEFAULT["ajustable"])

    @property
    def db_path(self) -> Path:
        return self.datos_dir / "la_fogata.db"

    @property
    def checkpoints_db_path(self) -> Path:
        return self.datos_dir / "checkpoints.db"

    @property
    def store_db_path(self) -> Path:
        return self.datos_dir / "store.db"

    @property
    def indice_rag_path(self) -> Path:
        return self.datos_dir / "indice.json"

    @property
    def auditoria_csv_path(self) -> Path:
        return self.datos_dir / "auditoria.csv"

    @property
    def auditoria_jsonl_path(self) -> Path:
        return self.datos_dir / "auditoria.jsonl"

    @property
    def gobernanza_json_path(self) -> Path:
        return self.datos_dir / "gobernanza.json"


def cargar_settings(
    env_path: Path | None = None,
    *,
    politica_path: Path | None = None,
    politica_lock_path: Path | None = None,
) -> Settings:
    ruta_env = env_path or (RAIZ_PROYECTO / ".env")
    if ruta_env.exists():
        load_dotenv(ruta_env, override=False)

    p_path = Path(politica_path) if politica_path else (RAIZ_PROYECTO / "politica.yaml")
    l_path = Path(politica_lock_path) if politica_lock_path else (RAIZ_PROYECTO / "politica.lock")
    politica = cargar_y_verificar_politica(p_path, l_path)

    bloqueado = politica.get("bloqueado", {})
    ajustable = politica.get("ajustable", {})

    host_obligatorio = str(bloqueado.get("host_bind_obligatorio", "127.0.0.1")).strip() or "127.0.0.1"
    host = os.getenv("HOST", host_obligatorio).strip() or host_obligatorio
    if host != host_obligatorio:
        raise ConflictoPoliticaError(
            f"HOST='{host}' no está permitido por politica.yaml (bind obligatorio: '{host_obligatorio}')."
        )

    modo_red = (os.getenv("MODO_RED") or str(ajustable.get("modo_red", "offline"))).strip().lower()
    if modo_red not in {"online", "offline"}:
        modo_red = "offline"

    motor_inferencia = (
        os.getenv("MOTOR_INFERENCIA") or str(ajustable.get("motor_inferencia", "local"))
    ).strip().lower()
    if motor_inferencia not in {"local", "gemini"}:
        motor_inferencia = "local"

    prohibir_offline_gemini = bool(bloqueado.get("prohibir_offline_con_gemini", True))
    if prohibir_offline_gemini and modo_red == "offline" and motor_inferencia == "gemini":
        motor_inferencia = "local"

    modelo_local_ruta = (
        os.getenv("MODELO_LOCAL_RUTA") or str(ajustable.get("modelo_local_ruta", "modelos/qwen3-4b-int4-ov"))
    ).strip()
    dispositivo_local = (
        os.getenv("DISPOSITIVO_LOCAL") or str(ajustable.get("dispositivo_local", "CPU"))
    ).strip() or "CPU"

    return Settings(
        google_api_key=os.getenv("GOOGLE_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite").strip() or "gemini-3.1-flash-lite",
        gemini_embedding_model=(
            os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001").strip()
            or "gemini-embedding-001"
        ),
        mcp_weather_url=(
            os.getenv("MCP_WEATHER_URL", "https://open-meteo.caseyjhand.com/mcp").strip()
            or "https://open-meteo.caseyjhand.com/mcp"
        ),
        mcp_weather_backup_url=os.getenv(
            "MCP_WEATHER_BACKUP_URL", "https://mcp.mcpbundles.com/bundle/open-meteo"
        ).strip(),
        mcp_timeout_seconds=float(os.getenv("MCP_TIMEOUT_SECONDS", "12") or 12),
        slack_webhook_url=os.getenv("SLACK_WEBHOOK_URL", "").strip(),
        slack_bot_token=os.getenv("SLACK_BOT_TOKEN", "").strip(),
        slack_channel_id=os.getenv("SLACK_CHANNEL_ID", "").strip(),
        langsmith_endpoint=(
            os.getenv("LANGSMITH_ENDPOINT", "https://api.smith.langchain.com").strip()
            or "https://api.smith.langchain.com"
        ),
        langsmith_tracing=_a_bool(os.getenv("LANGSMITH_TRACING"), False),
        langsmith_api_key=os.getenv("LANGSMITH_API_KEY", "").strip(),
        langsmith_project=os.getenv("LANGSMITH_PROJECT", "la-fogata-unidad5").strip()
        or "la-fogata-unidad5",
        guardrails_activos=_a_bool(os.getenv("GUARDRAILS_ACTIVOS"), True),
        max_pasos_grafo=max(2, int(os.getenv("MAX_PASOS_GRAFO", "8") or 8)),
        host=host,
        port=int(os.getenv("PORT", "8000") or 8000),
        modo_red=modo_red,
        motor_inferencia=motor_inferencia,
        modelo_local_ruta=modelo_local_ruta,
        dispositivo_local=dispositivo_local,
        politica_path=p_path,
        politica_lock_path=l_path,
        politica=politica,
    )
