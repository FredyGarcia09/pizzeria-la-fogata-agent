from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator

ESTADOS_PEDIDO = (
    "PENDIENTE",
    "CONFIRMADO",
    "EN_PREPARACION",
    "EN_REPARTO",
    "ENTREGADO",
    "RECHAZADO",
    "CANCELADO",
)
ESTADOS_ACTIVOS_COCINA = ("PENDIENTE", "CONFIRMADO", "EN_PREPARACION")
TRANSICIONES_ESTADO: dict[str, set[str]] = {
    "CONFIRMADO": {"EN_PREPARACION"},
    "EN_PREPARACION": {"EN_REPARTO", "ENTREGADO"},
    "EN_REPARTO": {"ENTREGADO"},
}

CATALOGO_INICIAL = [
    ("PIZ-MAR-M", "Pizza Margarita Mediana", "pizza", "Mediana (30 cm)", 165.0, "Salsa de tomate artesanal, mozzarella fresco y albahaca."),
    ("PIZ-MAR-G", "Pizza Margarita Grande", "pizza", "Grande (38 cm)", 225.0, "Salsa de tomate artesanal, mozzarella fresco y albahaca."),
    ("PIZ-PEP-M", "Pizza Pepperoni Mediana", "pizza", "Mediana (30 cm)", 185.0, "Mozzarella y pepperoni clásico horneado a la leña."),
    ("PIZ-PEP-G", "Pizza Pepperoni Grande", "pizza", "Grande (38 cm)", 250.0, "Mozzarella y pepperoni clásico horneado a la leña."),
    ("PIZ-MEX-M", "Pizza La Fogata Mexicana Mediana", "pizza", "Mediana (30 cm)", 195.0, "Chorizo, frijoles refritos, cebolla morada, jalapeño y mozzarella."),
    ("PIZ-MEX-G", "Pizza La Fogata Mexicana Grande", "pizza", "Grande (38 cm)", 265.0, "Chorizo, frijoles refritos, cebolla morada, jalapeño y mozzarella."),
    ("PIZ-HAW-G", "Pizza Hawaiana Grande", "pizza", "Grande (38 cm)", 240.0, "Jamón ahumado, piña rostizada a la leña y mozzarella."),
    ("COM-PAN-A", "Pan de Ajo con Queso", "complemento", "Orden (6 piezas)", 75.0, "Pan artesanal con mantequilla de ajo y queso gratinado."),
    ("COM-ALITAS", "Alitas a la Leña", "complemento", "Orden (8 piezas)", 135.0, "Alitas horneadas con salsa BBQ de la casa."),
    ("BEB-REF-1", "Refresco Familiar 1.5 L", "bebida", "Botella 1.5 L", 48.0, "Refresco de cola o sabor naranja bien frío."),
    ("BEB-AGU-1", "Agua de Horchata Artesanal", "bebida", "Litro", 42.0, "Agua fresca de horchata natural con canela."),
]


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class BaseDatosFogata:
    """Administra el catálogo de productos y pedidos en SQLite."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _conexion(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def inicializar(self) -> None:
        with self._conexion() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS productos (
                    codigo TEXT PRIMARY KEY,
                    nombre TEXT NOT NULL,
                    categoria TEXT NOT NULL,
                    tamano TEXT NOT NULL,
                    precio REAL NOT NULL CHECK (precio > 0),
                    descripcion TEXT NOT NULL,
                    activo INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pedidos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT NOT NULL,
                    cliente_id TEXT NOT NULL,
                    cliente_nombre TEXT NOT NULL,
                    tipo_entrega TEXT NOT NULL,
                    direccion TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    notas TEXT NOT NULL DEFAULT '',
                    total REAL NOT NULL CHECK (total > 0),
                    estado TEXT NOT NULL DEFAULT 'PENDIENTE',
                    motivo_revision TEXT NOT NULL DEFAULT '',
                    creado_en TEXT NOT NULL,
                    actualizado_en TEXT NOT NULL
                )
                """
            )
            existente = conn.execute("SELECT COUNT(*) FROM productos").fetchone()[0]
            if existente == 0:
                conn.executemany(
                    """
                    INSERT INTO productos (codigo, nombre, categoria, tamano, precio, descripcion, activo)
                    VALUES (?, ?, ?, ?, ?, ?, 1)
                    """,
                    CATALOGO_INICIAL,
                )

    def listar_productos(self, categoria: str | None = None) -> list[dict[str, Any]]:
        with self._conexion() as conn:
            if categoria:
                rows = conn.execute(
                    "SELECT codigo, nombre, categoria, tamano, precio, descripcion "
                    "FROM productos WHERE activo = 1 AND lower(categoria) = lower(?) ORDER BY categoria, codigo",
                    (categoria.strip(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT codigo, nombre, categoria, tamano, precio, descripcion "
                    "FROM productos WHERE activo = 1 ORDER BY categoria, codigo"
                ).fetchall()
            return [dict(r) for r in rows]

    def obtener_productos_por_codigos(self, codigos: list[str]) -> dict[str, dict[str, Any]]:
        if not codigos:
            return {}
        placeholders = ",".join("?" for _ in codigos)
        normalizados = [c.strip().upper() for c in codigos]
        with self._conexion() as conn:
            rows = conn.execute(
                f"SELECT codigo, nombre, categoria, tamano, precio, descripcion "
                f"FROM productos WHERE activo = 1 AND upper(codigo) IN ({placeholders})",
                normalizados,
            ).fetchall()
            return {r["codigo"].upper(): dict(r) for r in rows}

    def crear_pedido_pendiente(
        self,
        *,
        thread_id: str,
        cliente_id: str,
        cliente_nombre: str,
        tipo_entrega: str,
        direccion: str,
        items_detalle: list[dict[str, Any]],
        total: float,
        notas: str = "",
    ) -> dict[str, Any]:
        ahora = _ahora_iso()
        with self._conexion() as conn:
            cur = conn.execute(
                """
                INSERT INTO pedidos (
                    thread_id, cliente_id, cliente_nombre, tipo_entrega, direccion,
                    items_json, notas, total, estado, motivo_revision, creado_en, actualizado_en
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDIENTE', '', ?, ?)
                """,
                (
                    thread_id,
                    cliente_id,
                    cliente_nombre,
                    tipo_entrega,
                    direccion,
                    json.dumps(items_detalle, ensure_ascii=False),
                    notas,
                    round(float(total), 2),
                    ahora,
                    ahora,
                ),
            )
            pedido_id = int(cur.lastrowid)
        return self.obtener_pedido(pedido_id)  # type: ignore[return-value]

    def _row_a_pedido(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["items"] = json.loads(data.pop("items_json"))
        return data

    def obtener_pedido(self, pedido_id: int) -> dict[str, Any] | None:
        with self._conexion() as conn:
            row = conn.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
            return self._row_a_pedido(row) if row else None

    def listar_pedidos(self, estado: str | None = None) -> list[dict[str, Any]]:
        with self._conexion() as conn:
            if estado:
                rows = conn.execute(
                    "SELECT * FROM pedidos WHERE upper(estado) = upper(?) ORDER BY id DESC",
                    (estado.strip(),),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM pedidos ORDER BY id DESC").fetchall()
            return [self._row_a_pedido(r) for r in rows]

    def listar_pedidos_sesion(self, thread_id: str, cliente_id: str = "") -> list[dict[str, Any]]:
        with self._conexion() as conn:
            if cliente_id:
                rows = conn.execute(
                    "SELECT * FROM pedidos WHERE thread_id = ? AND cliente_id = ? ORDER BY id DESC",
                    (thread_id, cliente_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM pedidos WHERE thread_id = ? ORDER BY id DESC",
                    (thread_id,),
                ).fetchall()
            return [self._row_a_pedido(r) for r in rows]

    def eliminar_pedido(self, pedido_id: int) -> bool:
        with self._conexion() as conn:
            cur = conn.execute("DELETE FROM pedidos WHERE id = ?", (pedido_id,))
            return int(cur.rowcount) > 0

    def listar_pedidos_activos_cocina(
        self, excluir_pedido_id: int | None = None
    ) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in ESTADOS_ACTIVOS_COCINA)
        params: list[Any] = [*ESTADOS_ACTIVOS_COCINA]
        sql = f"SELECT * FROM pedidos WHERE upper(estado) IN ({placeholders})"
        if excluir_pedido_id is not None:
            sql += " AND id != ?"
            params.append(int(excluir_pedido_id))
        sql += " ORDER BY id ASC"
        with self._conexion() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_a_pedido(r) for r in rows]

    def actualizar_estado_pedido(
        self, pedido_id: int, nuevo_estado: str, motivo: str = ""
    ) -> dict[str, Any] | None:
        ahora = _ahora_iso()
        with self._conexion() as conn:
            conn.execute(
                "UPDATE pedidos SET estado = ?, motivo_revision = ?, actualizado_en = ? WHERE id = ?",
                (nuevo_estado.upper(), motivo.strip(), ahora, pedido_id),
            )
        return self.obtener_pedido(pedido_id)

    def avanzar_estado_pedido(
        self, pedido_id: int, nuevo_estado: str, motivo: str = ""
    ) -> dict[str, Any]:
        pedido = self.obtener_pedido(pedido_id)
        if not pedido:
            raise ValueError(f"Pedido #{pedido_id} no encontrado.")
        actual = str(pedido["estado"]).upper()
        destino = str(nuevo_estado or "").strip().upper()
        permitidos = TRANSICIONES_ESTADO.get(actual, set())
        if destino not in permitidos:
            permitidos_txt = ", ".join(sorted(permitidos)) or "ninguna"
            raise ValueError(
                f"Transición no permitida de {actual} a {destino} (permitidas: {permitidos_txt})."
            )
        actualizado = self.actualizar_estado_pedido(pedido_id, destino, motivo or pedido.get("motivo_revision", ""))
        assert actualizado is not None
        return actualizado

    def cancelar_pendientes_emergencia(self, motivo: str = "Detenido por control operativo") -> int:
        ahora = _ahora_iso()
        with self._conexion() as conn:
            cur = conn.execute(
                "UPDATE pedidos SET estado = 'CANCELADO', motivo_revision = ?, actualizado_en = ? "
                "WHERE estado = 'PENDIENTE'",
                (motivo, ahora),
            )
            return int(cur.rowcount)
