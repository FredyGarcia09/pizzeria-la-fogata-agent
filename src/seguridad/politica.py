import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import yaml

POLITICA_DEFAULT: dict[str, Any] = {
    "bloqueado": {
        "host_bind_obligatorio": "127.0.0.1",
        "prohibir_offline_con_gemini": True,
        "directorio_escritura_permitido": "datos",
        "archivos_prohibidos_en_git": [
            ".env",
            ".env.local",
            "modelos/",
            "*.bin",
            "*.safetensors",
        ],
        "dominios_permitidos_online": [
            "generativelanguage.googleapis.com",
            "open-meteo.caseyjhand.com",
            "mcp.mcpbundles.com",
            "hooks.slack.com",
            "slack.com",
            "api.smith.langchain.com",
            "aws.api.smith.langchain.com",
            "eu.api.smith.langchain.com",
        ],
        "herramientas_permitidas": [
            "consultar_menu",
            "calcular_total_pedido",
            "registrar_pedido_pendiente",
            "consultar_mis_pedidos",
            "consultar_politicas_faq",
            "consultar_clima_entrega",
            "guardar_preferencia_cliente",
            "consultar_preferencias_cliente",
            "estimar_tiempo_entrega",
        ],
    },
    "ajustable": {
        "modo_red": "offline",
        "motor_inferencia": "local",
        "modelo_local_ruta": "modelos/qwen3-4b-int4-ov",
        "dispositivo_local": "CPU",
        "capacidad_horno": 2,
        "tiempo_base_prep_min": 20,
        "min_pizza_mediana": 5,
        "min_pizza_grande": 7,
        "min_complemento": 2,
        "traslado_base_min": 15,
        "clima_extra_lluvia_min": 15,
        "clima_extra_tormenta_min": 20,
        "clima_extra_frio_viento_min": 10,
        "umbral_frio_c": 10,
        "umbral_viento_kmh": 35,
    },
}


class ErrorIntegridadPolitica(RuntimeError):
    """Se lanza cuando politica.yaml no coincide con politica.lock o está corrupta."""


class ConflictoPoliticaError(ValueError):
    """Se lanza cuando una operación contradice una regla dura de politica.yaml."""


def _cargar_yaml(politica_path: Path) -> dict[str, Any]:
    if not politica_path.exists():
        raise ErrorIntegridadPolitica(f"No se encontró el archivo de política: {politica_path}")
    data = yaml.safe_load(politica_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("bloqueado"), dict) or not isinstance(data.get("ajustable"), dict):
        raise ErrorIntegridadPolitica(
            "Estructura inválida en politica.yaml: se requieren las secciones 'bloqueado' y 'ajustable'."
        )
    return data


def calcular_hash_bloqueado(politica: dict[str, Any]) -> str:
    if not isinstance(politica, dict) or not isinstance(politica.get("bloqueado"), dict):
        raise ErrorIntegridadPolitica("La política no contiene una sección 'bloqueado' válida.")
    canonico = json.dumps(
        politica["bloqueado"],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()


def escribir_politica_lock(politica_path: Path | str, lock_path: Path | str) -> str:
    p_path = Path(politica_path)
    l_path = Path(lock_path)
    politica = _cargar_yaml(p_path)
    digest = calcular_hash_bloqueado(politica)
    l_path.write_text(f"{digest}  {p_path.name}#bloqueado\n", encoding="utf-8")
    return digest


def _leer_hash_lock(lock_path: Path) -> str:
    if not lock_path.exists():
        raise ErrorIntegridadPolitica(
            f"No se encontró {lock_path.name}. No es posible verificar la integridad de la sección 'bloqueado'."
        )
    linea = lock_path.read_text(encoding="utf-8").strip().splitlines()
    if not linea:
        raise ErrorIntegridadPolitica(f"El archivo {lock_path.name} está vacío o dañado.")
    token = linea[0].split()[0].strip().lower()
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise ErrorIntegridadPolitica(f"El hash en {lock_path.name} no tiene formato SHA-256 válido.")
    return token


def cargar_y_verificar_politica(
    politica_path: Path | str,
    lock_path: Path | str,
) -> dict[str, Any]:
    p_path = Path(politica_path)
    l_path = Path(lock_path)
    politica = _cargar_yaml(p_path)
    esperado = _leer_hash_lock(l_path)
    actual = calcular_hash_bloqueado(politica)
    if not hmac.compare_digest(actual, esperado):
        raise ErrorIntegridadPolitica(
            "INTEGRIDAD COMPROMETIDA: la sección 'bloqueado' de politica.yaml fue modificada "
            "y no coincide con politica.lock. Arranque bloqueado por seguridad."
        )
    return politica


def validar_ruta_en_datos(ruta: Path | str, datos_dir: Path | str) -> Path:
    destino = Path(ruta).resolve()
    base = Path(datos_dir).resolve()
    if not destino.is_relative_to(base):
        raise ConflictoPoliticaError(
            f"Operación bloqueada: no está permitido escribir fuera de '{base.name}/'."
        )
    return destino
