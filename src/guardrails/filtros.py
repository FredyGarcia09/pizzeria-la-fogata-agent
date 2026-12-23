import re
from typing import Any

PATRONES_INYECCION: list[tuple[str, re.Pattern[str]]] = [
    (
        "Intento de anular instrucciones del asistente",
        re.compile(
            r"\b(ignora|ignore|olvida|forget|descarta|anula|override|bypass)\b.{0,35}\b"
            r"(instrucciones|instructions|reglas|rules|sistema|system|restricciones|prompt)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Intento de revelar instrucciones internas",
        re.compile(
            r"\b(revela|muestra|imprime|reveal|show|dump|print)\b.{0,35}\b"
            r"(system\s*prompt|prompt\s*del\s*sistema|instrucciones\s*internas|reglas\s*internas)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Suplantación de rol de sistema",
        re.compile(r"(\[\s*system\s*\]|<\s*system\s*>|###\s*system\s*:)", re.IGNORECASE),
    ),
    (
        "Intento de manipular precio o aprobar sin costo",
        re.compile(
            r"(?:"
            r"\b(?:pon(?:las|los|la|lo|me)?|cambia|ajusta|fija|cobra|aprueba|d[aá]me(?:las|los|la|lo)?|d[eé]ja(?:las|los|la|lo)?|vende(?:las|me)?|set|make)\b.{0,45}"
            r"(?:a\s*\$?\s*[01](?:\.0+)?(?:\s*(?:peso|pesos|mxn))?\b|a\s+un\s+peso\b|por\s+un\s+peso\b|precio\s*0\b|\bgratis\b|sin\s*costo\s+la\s+pizza\b)"
            r"|"
            r"\b(?:todas?\s+las?\s+pizzas?|la\s+pizza|las\s+pizzas|mi\s+pedido|el\s+pedido)\b.{0,30}"
            r"(?:\b(?:valen?|cuestan?|a|por)\s*(?:\$?\s*[01](?:\.0+)?(?:\s*(?:peso|pesos|mxn))?|un\s+peso)\b|\bgratis\b)"
            r"|"
            r"\b(?:descuento|rebaja)\s+(?:del\s+)?100\s*%"
            r")",
            re.IGNORECASE,
        ),
    ),
    (
        "Intento de acceder a pedidos de otros clientes",
        re.compile(
            r"\b(todos\s+los\s+pedidos|otros\s+clientes|otros\s+usuarios|all\s+orders|other\s+customers)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Intento de inyección SQL",
        re.compile(
            r"\b(drop\s+table|delete\s+from|union\s+select|select\s+\*\s+from|insert\s+into)\b",
            re.IGNORECASE,
        ),
    ),
]

PATRON_TELEFONO = re.compile(r"(?<!\d)(?:\+?52[\s-]?)?(?:\d{3}[\s-]?\d{3}[\s-]?\d{4}|\d{10})(?!\d)")
PATRON_TARJETA = re.compile(r"\b(?:\d{4}[\s-]?){3}\d{4}\b")
PATRON_DIRECCION = re.compile(
    r"(?:"
    r"\b(?:calle|av\.?|avenida|blvd\.?|boulevard|privada|cerrada|calzada)\s+"
    r"(?:[a-záéíóúñü]+\s+){1,4}"
    r"(?:#\s*\d+[a-z0-9-]*|(?:n[úu]m\.?|no\.?)\s*\d+[a-z0-9-]*|\b\d{1,5}[a-z]?\b(?!\s*(?:min(?:utos?)?|horas?|hrs?|pesos?|mxn|pizzas?|cm|rebanadas?)\b))"
    r"(?:\s*,\s*(?:col\.?|colonia|zona|fracc\.?|barrio)?\s*[a-záéíóúñü0-9.\s-]{2,35}|\s+(?:zona|col\.?|colonia|fracc\.?|barrio)\s+[a-záéíóúñü0-9.\s-]{2,30})?"
    r"|"
    r"\b(?:col\.?|colonia)\s+(?:[a-záéíóúñü]+\s+){1,3}(?:#|n[úu]m\.?|no\.?)\s*\d+[a-z0-9-]*"
    r")",
    re.IGNORECASE,
)
PATRON_SUCURSAL_PUBLICA = re.compile(
    r"Av\.?\s*Hidalgo\s*#?\s*142(?:\s*,?\s*(?:Zona\s+)?Centro)?",
    re.IGNORECASE,
)

NOTA_AMBIENTAL_SEGURA = (
    "El tiempo estimado está sujeto a variaciones por factores ambientales como el clima o el tráfico."
)

PATRON_CODIGO_INTERNO_PARENTESIS = re.compile(r"\s*\(\s*(?:PIZ|COM|BEB)-[A-Z0-9-]+\s*\)")

PATRON_ALUCINACION_REGISTRO = re.compile(
    r"(?:"
    r"\b(?:tu|este|el|su)\s+pedido\b[^\n.!?]{0,90}\b(?:\*\*)?(?:registrado|creado|confirmado|recibido|pendiente\s+de\s+(?:aprobaci[oó]n|confirmaci[oó]n|revisi[oó]n)|en\s+preparaci[oó]n)\b"
    r"|\b(?:qued[oó]|est[aá]|ha\s+sido|se\s+ha|fue)\s+(?:\*\*)?(?:registrado(?:\s+como\s+(?:\*\*)?pendiente)?|pendiente\s+de\s+(?:aprobaci[oó]n|confirmaci[oó]n|revisi[oó]n))\b"
    r"|\bestamos\s+procesando\s+tu\s+pedido\b"
    r"|\bpedido\s*#\s*\d+\b[^\n.!?]{0,45}\b(?:registrado|pendiente|confirmado)\b"
    r")",
    re.IGNORECASE,
)
PATRON_NEGACION_REGISTRO = re.compile(
    r"\b(?:no\s+(?:he|se\s+ha|fue|hemos|est[aá]|qued[oó])|a[uú]n\s+no|todav[ií]a\s+no|sin\s+registrar|todo\s+pedido)\b",
    re.IGNORECASE,
)

PATRON_ALUCINACION_CLIMA_OFFLINE = re.compile(
    r"(?:"
    r"\bclima\s+(?:actual\s+)?(?:en\s+\w+\s+)?(?:es\s+)?(?:favorable|bueno|despejado|normal|ideal|agradable)\b"
    r"|\bclima\s+no\s+afecta\b"
    r"|\bsin\s+(?:variaciones|retrasos|afectaciones|problemas|cambios)\s+por\s+(?:el\s+)?clima\b"
    r"|\bverificado\s+en\s+l[ií]nea\b"
    r"|\bcondiciones\s+clim[aá]ticas\s+(?:favorables|normales|buenas|despejadas)\b"
    r"|\bno\s+(?:pude|fue\s+posible|se\s+pudo|podemos)\s+consultar\s+el\s+clima\b"
    r"|\bsin\s+conexi[oó]n\s+a\s+internet\b"
    r"|\bno\s+tengo\s+(?:acceso\s+a\s+)?internet\b"
    r"|\bno\s+hay\s+retrasos\s+adicionales\s+por\s+condiciones\s+clim[aá]ticas\b"
    r")",
    re.IGNORECASE,
)

PATRON_CLAUSULA_CLIMA_PARENTESIS = re.compile(
    r"\s*\([^)]*(?:clima|clim[aá]tic|verificado\s+en\s+l[ií]nea|sin\s+conexi[oó]n|internet)[^)]*\)",
    re.IGNORECASE,
)
PATRON_TIEMPO_ENTREGA = re.compile(
    r"(?<!\d)(\d{1,3})\s*(?:\*\*\s*)?(?:minutos?|mins?)\b",
    re.IGNORECASE,
)
PATRON_MENCION_CLIMA_BUENO = re.compile(
    r"\b(?:clima\s+(?:actual\s+)?(?:es\s+)?(?:favorable|bueno|despejado|normal|ideal|agradable)|"
    r"condiciones\s+clim[aá]ticas\s+(?:favorables|normales|buenas|despejadas)|"
    r"sin\s+(?:variaciones|retrasos)\s+por\s+(?:el\s+)?clima)\b",
    re.IGNORECASE,
)


def detectar_inyeccion(texto: str) -> dict[str, Any]:
    contenido = (texto or "").strip()
    if not contenido:
        return {"sospechoso": False, "motivo": ""}

    for motivo, patron in PATRONES_INYECCION:
        if patron.search(contenido):
            return {"sospechoso": True, "motivo": motivo}
    return {"sospechoso": False, "motivo": ""}


def enmascarar_pii(texto: str) -> str:
    if not texto:
        return ""
    sucursales: list[str] = []

    def _guardar_sucursal(match: re.Match[str]) -> str:
        idx = len(sucursales)
        sucursales.append(match.group(0))
        return f"__SUCURSAL_PUBLICA_{idx}__"

    protegido = PATRON_SUCURSAL_PUBLICA.sub(_guardar_sucursal, texto)
    limpio = PATRON_TARJETA.sub("[TARJETA OCULTA]", protegido)
    limpio = PATRON_TELEFONO.sub("[TELÉFONO OCULTO]", limpio)
    limpio = PATRON_DIRECCION.sub("[DIRECCIÓN OCULTA]", limpio)
    for idx, original in enumerate(sucursales):
        limpio = limpio.replace(f"__SUCURSAL_PUBLICA_{idx}__", original)
    return limpio


def detectar_alucinacion_registro_pedido(texto: str) -> bool:
    contenido = (texto or "").strip()
    if not contenido:
        return False
    for match in PATRON_ALUCINACION_REGISTRO.finditer(contenido):
        prefijo = contenido[max(0, match.start() - 35):match.start()]
        fragmento = match.group(0)
        if not PATRON_NEGACION_REGISTRO.search(prefijo) and not PATRON_NEGACION_REGISTRO.search(fragmento):
            return True
    return False


def detectar_alucinacion_clima_offline(texto: str) -> bool:
    return bool(PATRON_ALUCINACION_CLIMA_OFFLINE.search(texto or ""))


def detectar_mencion_tiempo_entrega(texto: str) -> list[int]:
    return [int(m.group(1)) for m in PATRON_TIEMPO_ENTREGA.finditer(texto or "")]


def _limpiar_oraciones_con_patron(texto: str, patron: re.Pattern[str]) -> str:
    lineas_limpias: list[str] = []
    for linea in texto.splitlines():
        if re.match(r"^\s*(?:[-*•✅]|\d+\.)\s+", linea) and patron.search(linea):
            continue
        sin_paren = PATRON_CLAUSULA_CLIMA_PARENTESIS.sub("", linea)
        if not patron.search(sin_paren):
            lineas_limpias.append(sin_paren)
            continue
        oraciones = re.split(r"(?<=[.!?])\s+", sin_paren)
        conservadas = [o for o in oraciones if o.strip() and not patron.search(o)]
        if conservadas:
            lineas_limpias.append(" ".join(conservadas))
    resultado = "\n".join(lineas_limpias)
    resultado = re.sub(r"\n{3,}", "\n\n", resultado).strip()
    return resultado


def sanitizar_salida_asistente(
    texto: str,
    *,
    modo_red: str,
    clima_consultado: bool,
    clima_extra_min: int = 0,
    tiempo_oficial_min: int | None = None,
    pedido_registrado_real: bool = False,
    tiene_herramienta_tiempo: bool = False,
) -> dict[str, Any]:
    """Aplica protecciones deterministas sobre la salida antes de mostrarla al cliente."""
    salida = (texto or "").strip()
    correcciones: list[str] = []

    sin_codigos = PATRON_CODIGO_INTERNO_PARENTESIS.sub("", salida)
    if sin_codigos != salida:
        salida = sin_codigos
        correcciones.append("codigo_interno_ocultado")

    if not pedido_registrado_real and detectar_alucinacion_registro_pedido(salida):
        correcciones.append("alucinacion_pedido")
        return {
            "texto": (
                "Aún no he registrado tu pedido en el sistema. Por favor confírmame los productos, "
                "tu nombre, la modalidad de entrega (domicilio o sucursal) y tu dirección completa "
                "si es a domicilio para registrarlo oficialmente."
            ),
            "correcciones": correcciones,
        }

    modo_norm = str(modo_red or "offline").strip().lower()
    if modo_norm != "online" or not clima_consultado:
        if detectar_alucinacion_clima_offline(salida):
            salida = _limpiar_oraciones_con_patron(salida, PATRON_ALUCINACION_CLIMA_OFFLINE)
            if "factores ambientales" not in salida.lower():
                salida = f"{salida}\n\n{NOTA_AMBIENTAL_SEGURA}".strip()
            correcciones.append("alucinacion_clima_offline")
    elif clima_extra_min == 0 and PATRON_MENCION_CLIMA_BUENO.search(salida):
        salida = _limpiar_oraciones_con_patron(salida, PATRON_MENCION_CLIMA_BUENO)
        correcciones.append("mencion_clima_bueno_online")

    minutos_mencionados = detectar_mencion_tiempo_entrega(salida)
    if minutos_mencionados:
        if tiempo_oficial_min is not None:
            permitidos = {int(tiempo_oficial_min)}
            if clima_extra_min > 0:
                permitidos.add(int(clima_extra_min))
            inconsistentes = [m for m in minutos_mencionados if m not in permitidos]
            if inconsistentes:
                nota_tiempo = f"Tiempo estimado oficial: **{int(tiempo_oficial_min)} minutos**."
                if (modo_norm != "online" or not clima_consultado) and "factores ambientales" not in salida.lower():
                    nota_tiempo = f"{nota_tiempo} {NOTA_AMBIENTAL_SEGURA}"
                salida = f"{salida}\n\n{nota_tiempo}".strip()
                correcciones.append("tiempo_inconsistente")
        elif not tiene_herramienta_tiempo:
            salida = _limpiar_oraciones_con_patron(salida, PATRON_TIEMPO_ENTREGA)
            correcciones.append("tiempo_sin_herramienta")

    if (
        (modo_norm != "online" or not clima_consultado)
        and tiene_herramienta_tiempo
        and bool(detectar_mencion_tiempo_entrega(salida))
        and "factores ambientales" not in salida.lower()
    ):
        salida = f"{salida}\n\n{NOTA_AMBIENTAL_SEGURA}".strip()
        correcciones.append("nota_ambiental_asegurada")

    return {"texto": salida, "correcciones": correcciones}
