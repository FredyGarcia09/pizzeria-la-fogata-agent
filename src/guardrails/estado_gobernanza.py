import csv
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from src.guardrails.filtros import enmascarar_pii
from src.seguridad.politica import ConflictoPoliticaError

COLUMNAS_AUDITORIA = [
    "fecha",
    "evento",
    "thread_id",
    "guardrails_activos",
    "detalle",
]


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class GestorGobernanza:
    """Persiste guardrails, kill-switch y los dos switches (modo_red, motor_inferencia)."""

    def __init__(
        self,
        ruta_json: Path | str,
        guardrails_inicial: bool = True,
        modo_red_inicial: str = "offline",
        motor_inferencia_inicial: str = "local",
    ) -> None:
        self.ruta = Path(ruta_json)
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        modo_init = "online" if str(modo_red_inicial).strip().lower() == "online" else "offline"
        motor_init = "gemini" if str(motor_inferencia_inicial).strip().lower() == "gemini" else "local"
        if modo_init == "offline" and motor_init == "gemini":
            motor_init = "local"
        self._defaults = {
            "guardrails_activos": bool(guardrails_inicial),
            "kill_switch_activo": False,
            "modo_red": modo_init,
            "motor_inferencia": motor_init,
        }
        if not self.ruta.exists():
            self._guardar(dict(self._defaults))

    def _normalizar(self, data: dict[str, Any]) -> dict[str, Any]:
        modo_red = str(data.get("modo_red", self._defaults["modo_red"])).strip().lower()
        if modo_red not in {"online", "offline"}:
            modo_red = "offline"
        motor = str(data.get("motor_inferencia", self._defaults["motor_inferencia"])).strip().lower()
        if motor not in {"local", "gemini"}:
            motor = "local"
        if modo_red == "offline" and motor == "gemini":
            motor = "local"
        return {
            "guardrails_activos": bool(data.get("guardrails_activos", True)),
            "kill_switch_activo": bool(data.get("kill_switch_activo", False)),
            "modo_red": modo_red,
            "motor_inferencia": motor,
        }

    def _leer(self) -> dict[str, Any]:
        try:
            data = json.loads(self.ruta.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return dict(self._defaults)
            return self._normalizar(data)
        except Exception:
            return dict(self._defaults)

    def _guardar(self, estado: dict[str, Any]) -> None:
        tmp = self.ruta.with_suffix(".tmp")
        tmp.write_text(json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.ruta)

    def obtener_estado(self) -> dict[str, Any]:
        return self._leer()

    def set_guardrails(self, activos: bool) -> dict[str, Any]:
        estado = self._leer()
        estado["guardrails_activos"] = bool(activos)
        self._guardar(estado)
        return estado

    def set_kill_switch(self, activo: bool) -> dict[str, Any]:
        estado = self._leer()
        estado["kill_switch_activo"] = bool(activo)
        self._guardar(estado)
        return estado

    def set_modo_red(self, modo_red: str) -> dict[str, Any]:
        modo = str(modo_red or "").strip().lower()
        if modo not in {"online", "offline"}:
            raise ConflictoPoliticaError("El modo de red debe ser 'online' u 'offline'.")
        estado = self._leer()
        estado["modo_red"] = modo
        forzado_local = False
        if modo == "offline" and estado["motor_inferencia"] == "gemini":
            estado["motor_inferencia"] = "local"
            forzado_local = True
        self._guardar(estado)
        return {**estado, "motor_forzado_local": forzado_local}

    def set_motor_inferencia(self, motor: str) -> dict[str, Any]:
        valor = str(motor or "").strip().lower()
        if valor not in {"local", "gemini"}:
            raise ConflictoPoliticaError("El motor de inferencia debe ser 'local' o 'gemini'.")
        estado = self._leer()
        if valor == "gemini" and estado["modo_red"] == "offline":
            raise ConflictoPoliticaError(
                "No se puede usar Gemini (API externa) mientras el modo de red esté en offline."
            )
        estado["motor_inferencia"] = valor
        self._guardar(estado)
        return estado


class BitacoraAuditoria:
    """Registra eventos de seguridad y operación en CSV con PII enmascarado."""

    def __init__(self, ruta_csv: Path | str) -> None:
        self.ruta = Path(ruta_csv)
        self._asegurar_archivo()

    def _asegurar_archivo(self) -> None:
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        encabezado_esperado = ",".join(COLUMNAS_AUDITORIA)
        if not self.ruta.exists() or self.ruta.stat().st_size == 0:
            with self.ruta.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=COLUMNAS_AUDITORIA)
                writer.writeheader()
            return
        with self.ruta.open("r", encoding="utf-8", newline="") as fh:
            primera_linea = fh.readline().strip()
        if primera_linea != encabezado_esperado:
            contenido_previo = self.ruta.read_text(encoding="utf-8")
            with self.ruta.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=COLUMNAS_AUDITORIA)
                writer.writeheader()
                if contenido_previo.strip():
                    fh.write(contenido_previo)

    def registrar(
        self,
        *,
        evento: str,
        detalle: str,
        thread_id: str = "-",
        estado_guardrails: bool = True,
        modo_red: str = "offline",
        motor_inferencia: str = "local",
        dispositivo: str = "CPU",
        modelo: str = "",
        herramienta: str = "",
        destino_red: str = "",
        accion_red: str = "local",
        latencia_ms: float | None = None,
        tokens: int | None = None,
    ) -> dict[str, Any]:
        del modo_red, motor_inferencia, dispositivo, modelo, herramienta, destino_red, accion_red, latencia_ms, tokens
        self._asegurar_archivo()
        fila = {
            "fecha": _ahora_iso(),
            "evento": evento.strip().upper(),
            "thread_id": (thread_id or "-").strip(),
            "guardrails_activos": "SI" if estado_guardrails else "NO",
            "detalle": enmascarar_pii(detalle.strip())[:400],
        }
        with self.ruta.open("a", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLUMNAS_AUDITORIA)
            writer.writerow(fila)
        return fila

    def listar(self, limite: int = 200) -> list[dict[str, str]]:
        if not self.ruta.exists():
            return []
        with self.ruta.open("r", encoding="utf-8", newline="") as fh:
            filas = list(csv.DictReader(fh))
        filas.reverse()
        return filas[:limite]
