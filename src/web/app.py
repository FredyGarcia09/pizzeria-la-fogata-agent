from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.config import Settings, cargar_settings
from src.grafo.agente import ServicioAgenteFogata
from src.seguridad.politica import ConflictoPoliticaError

STATIC_DIR = Path(__file__).resolve().parent / "static"

NOMBRES_ACCIONES = {
    "consultar_menu": "Menú consultado",
    "calcular_total_pedido": "Total calculado",
    "estimar_tiempo_entrega": "Tiempo estimado",
    "registrar_pedido_pendiente": "Pedido registrado",
    "consultar_mis_pedidos": "Historial revisado",
    "consultar_politicas_faq": "Políticas consultadas",
    "consultar_clima_entrega": "Clima y entrega",
    "guardar_preferencia_cliente": "Preferencia guardada",
    "consultar_preferencias_cliente": "Preferencias revisadas",
}


def _mapear_herramientas_detalle(herramientas: list[str]) -> list[dict[str, str]]:
    unicas = list(dict.fromkeys(str(h) for h in herramientas if str(h).strip()))
    return [
        {
            "herramienta": h,
            "etiqueta": NOMBRES_ACCIONES.get(h, "Consulta realizada"),
        }
        for h in unicas
    ]


class SolicitudChat(BaseModel):
    mensaje: str = Field(..., min_length=0, max_length=2000)
    thread_id: str = Field(default="web-default", min_length=1, max_length=80)
    cliente_id: str = Field(default="cliente-web", min_length=1, max_length=80)


class SolicitudDecisionPedido(BaseModel):
    motivo: str = Field(default="", max_length=300)


class SolicitudEstadoPedido(BaseModel):
    estado: str = Field(..., min_length=2, max_length=30)
    motivo: str = Field(default="", max_length=300)


class SolicitudGuardrails(BaseModel):
    activos: bool


class SolicitudKillSwitch(BaseModel):
    activo: bool


class SolicitudModoRed(BaseModel):
    modo_red: str


class SolicitudMotorInferencia(BaseModel):
    motor_inferencia: str


def crear_app(
    settings: Settings | None = None,
    servicio: ServicioAgenteFogata | None = None,
) -> FastAPI:
    cfg = settings or cargar_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.servicio is None:
            app.state.servicio = ServicioAgenteFogata(cfg)
        try:
            yield
        finally:
            if app.state.servicio is not None:
                app.state.servicio.cerrar()

    app = FastAPI(title="Pizzería La Fogata", lifespan=lifespan)
    app.state.settings = cfg
    app.state.servicio = servicio

    def obtener_servicio() -> ServicioAgenteFogata:
        if app.state.servicio is None:
            app.state.servicio = ServicioAgenteFogata(cfg)
        return app.state.servicio

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def inicio() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/salud")
    def salud() -> dict[str, Any]:
        return {"ok": True, "negocio": "Pizzería La Fogata"}

    @app.post("/api/chat")
    def chat(body: SolicitudChat) -> dict[str, Any]:
        srv = obtener_servicio()
        res = srv.procesar_mensaje(
            body.mensaje,
            thread_id=body.thread_id,
            cliente_id=body.cliente_id,
        )
        detalle = _mapear_herramientas_detalle(res.get("herramientas_usadas", []))
        res["herramientas_detalle"] = detalle
        res["acciones_amigables"] = [d["etiqueta"] for d in detalle]
        return res

    @app.get("/api/hilos")
    def listar_hilos() -> dict[str, Any]:
        srv = obtener_servicio()
        return {"hilos": srv.listar_hilos()}

    @app.get("/api/hilos/{thread_id}/mensajes")
    def mensajes_hilo(thread_id: str) -> dict[str, Any]:
        srv = obtener_servicio()
        mensajes = srv.obtener_historial_hilo(thread_id)
        for m in mensajes:
            if m.get("rol") == "asistente":
                detalle = _mapear_herramientas_detalle(m.get("herramientas_usadas", []))
                m["herramientas_detalle"] = detalle
                m["acciones_amigables"] = [d["etiqueta"] for d in detalle]
        return {"thread_id": thread_id, "mensajes": mensajes}

    @app.get("/api/pedidos")
    def listar_pedidos(estado: str | None = None) -> dict[str, Any]:
        srv = obtener_servicio()
        return {"pedidos": srv.bd.listar_pedidos(estado=estado)}

    @app.get("/api/pedidos/{pedido_id}")
    def obtener_pedido(pedido_id: int) -> dict[str, Any]:
        srv = obtener_servicio()
        pedido = srv.bd.obtener_pedido(pedido_id)
        if not pedido:
            raise HTTPException(status_code=404, detail="Pedido no encontrado")
        return {"pedido": pedido}

    @app.post("/api/pedidos/{pedido_id}/aprobar")
    def aprobar_pedido(pedido_id: int, body: SolicitudDecisionPedido | None = None) -> dict[str, Any]:
        srv = obtener_servicio()
        motivo = body.motivo if body else ""
        res = srv.reanudar_aprobacion(pedido_id=pedido_id, aprobado=True, motivo=motivo)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "No se pudo aprobar"))
        return res

    @app.post("/api/pedidos/{pedido_id}/rechazar")
    def rechazar_pedido(pedido_id: int, body: SolicitudDecisionPedido | None = None) -> dict[str, Any]:
        srv = obtener_servicio()
        motivo = body.motivo if body else ""
        res = srv.reanudar_aprobacion(pedido_id=pedido_id, aprobado=False, motivo=motivo)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "No se pudo rechazar"))
        return res

    @app.post("/api/pedidos/{pedido_id}/estado")
    def avanzar_estado_pedido(pedido_id: int, body: SolicitudEstadoPedido) -> dict[str, Any]:
        srv = obtener_servicio()
        try:
            return srv.avanzar_estado_pedido(pedido_id=pedido_id, nuevo_estado=body.estado, motivo=body.motivo)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/gobernanza")
    def obtener_gobernanza() -> dict[str, Any]:
        srv = obtener_servicio()
        return srv.obtener_estado_gobernanza()

    @app.post("/api/gobernanza/guardrails")
    def cambiar_guardrails(body: SolicitudGuardrails) -> dict[str, Any]:
        srv = obtener_servicio()
        return srv.establecer_guardrails(body.activos, usuario="panel-web")

    @app.post("/api/gobernanza/kill-switch")
    def cambiar_kill_switch(body: SolicitudKillSwitch) -> dict[str, Any]:
        srv = obtener_servicio()
        return srv.establecer_kill_switch(body.activo, usuario="panel-web")

    @app.post("/api/gobernanza/modo-red")
    def cambiar_modo_red(body: SolicitudModoRed) -> dict[str, Any]:
        srv = obtener_servicio()
        try:
            return srv.establecer_modo_red(body.modo_red, usuario="panel-web")
        except ConflictoPoliticaError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/gobernanza/motor-inferencia")
    def cambiar_motor_inferencia(body: SolicitudMotorInferencia) -> dict[str, Any]:
        srv = obtener_servicio()
        try:
            return srv.establecer_motor_inferencia(body.motor_inferencia, usuario="panel-web")
        except ConflictoPoliticaError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/monitoreo")
    def obtener_monitoreo() -> dict[str, Any]:
        srv = obtener_servicio()
        return srv.obtener_monitoreo()

    @app.get("/api/auditoria")
    def listar_auditoria() -> dict[str, Any]:
        srv = obtener_servicio()
        return {"registros": srv.listar_auditoria()}

    @app.get("/api/auditoria/jsonl")
    def listar_auditoria_jsonl() -> dict[str, Any]:
        srv = obtener_servicio()
        return {"registros": srv.listar_auditoria_jsonl()}

    @app.get("/api/auditoria/jsonl/descargar")
    def exportar_auditoria_jsonl() -> PlainTextResponse:
        srv = obtener_servicio()
        ruta = srv.bitacora.ruta_jsonl
        contenido = ruta.read_text(encoding="utf-8") if ruta.exists() else ""
        return PlainTextResponse(
            content=contenido,
            media_type="application/x-ndjson; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="auditoria_la_fogata.jsonl"'},
        )

    @app.get("/api/auditoria/csv")
    def exportar_auditoria_csv() -> PlainTextResponse:
        srv = obtener_servicio()
        ruta = srv.bitacora.ruta
        contenido = ruta.read_text(encoding="utf-8") if ruta.exists() else "fecha,evento,thread_id,guardrails_activos,detalle\n"
        return PlainTextResponse(
            content=contenido,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="auditoria_la_fogata.csv"'},
        )

    return app


app = crear_app()
