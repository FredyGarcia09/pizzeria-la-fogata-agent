# Pizzería La Fogata — Plataforma Híbrida y Offline-Capable (Unidad 5)

Sistema en Python para atender clientes de **Pizzería La Fogata** (Uriangato, Guanajuato; datos sintéticos). Evoluciona la solución de la Unidad 4 (LangGraph + SQLite + guardrails + interfaz web sin Node.js) hacia una plataforma **híbrida y offline-capable** con **OpenVINO GenAI en CPU (INT4)**, conservando **Gemini online** como opción configurable.

## 1. Qué hace el sistema

### Dos switches independientes (solo en **Control y auditoría**)
- **Modo de red** (`offline` / `online`): por defecto `offline`. En `offline`, `src/seguridad/guardia_red.py` bloquea toda salida externa (MCP de clima, Slack, embeddings remotos y LangSmith).
- **Motor de inferencia** (`local` / `gemini`): por defecto `local` (OpenVINO GenAI en proceso sobre `CPU`).
- **Regla dura**: cambiar a `offline` fuerza automáticamente `motor_inferencia = "local"` y apaga `LANGSMITH_TRACING`. Intentar activar `gemini` en `offline` devuelve **HTTP `409 Conflict`** y un aviso en la interfaz.
- El cliente en **Atención al cliente** NO ve ni puede modificar ninguno de estos controles.

### Tareas principales
1. **Menú, políticas y RAG local**: responde dudas con catálogo SQLite (`src/base_datos.py`) y 3 archivos de conocimiento (`docs/conocimiento/*.txt`). En `offline` o con motor `local`, usa búsqueda léxica directa sin llamar a `gemini-embedding-001`.
2. **Cola real de cocina y regla de clima**:
   - Estados de pedido: `PENDIENTE`, `CONFIRMADO`, `EN_PREPARACION`, `EN_REPARTO`, `ENTREGADO`, `RECHAZADO`, `CANCELADO`.
   - `estimar_tiempo_pedido(...)` calcula siempre `prep_actual = 20 + 5*M + 7*G + 2*C` (bebidas +0), `espera_cola = ceil(sum(8 + 5*m + 7*g + 2*c) / capacidad_horno)` sobre pedidos en `PENDIENTE`, `CONFIRMADO`, `EN_PREPARACION`, y `traslado = 15` (domicilio) o `0` (sucursal).
   - **Online + domicilio**: buen clima `+0` sin mencionar clima; lluvia `+15`, tormenta `+20`, frío `<=10 °C` o viento `>=35 km/h` `+10` (toma el mayor ajuste y avisa).
   - **Offline**: no consulta Open-Meteo y añade de forma natural: *"El tiempo estimado está sujeto a variaciones por factores ambientales."*
3. **Aprobación humana, auditoría y soberanía**:
   - Flujo `interrupt()` / `Command(resume=...)` antes de confirmar cualquier pedido.
   - `politica.yaml` + `politica.lock` (SHA-256 de la sección `bloqueado`, verificado al arrancar).
   - Auditoría dual en `datos/auditoria.jsonl` (estructurada) y `datos/auditoria.csv` (compatibilidad), con PII enmascarado.
   - Assets web 100% locales en `src/web/static/vendor/` (Bootstrap 5.3.9, Bootstrap Icons 1.13.2, DataTables 3.1.8 sin jQuery + Buttons 4.1.4).
   - Documentos de evidencia: [HARDWARE_PLAN.md](HARDWARE_PLAN.md), [SOVEREIGNTY.md](SOVEREIGNTY.md) y [sbom.json](sbom.json).

### Qué NO hace
- No procesa pagos en línea, tarjetas, transferencias ni depósitos.
- No modifica precios fuera de SQLite ni confirma pedidos sin aprobación humana.
- No incluye pesos de modelos, `.env`, `.venv` ni logs en Git.
- No cuenta aún con inicio de sesión ni control de acceso por roles (documentado en `SOVEREIGNTY.md`).

## 2. Requisitos previos

- **Python 3.11 o superior** (OpenVINO 2026.5.1 requiere `>=3.11`; probado en **Python 3.13.7** en Windows 11).
- **Sin Node.js, sin Docker y sin OVMS**: todo corre en proceso y ligado exclusivamente a `127.0.0.1`.
- **Servicios externos OPCIONALES** (el sistema funciona sin ninguno en modo `offline + local`):
  - **Google AI Studio (`GOOGLE_API_KEY`)**: solo si activas `MODO_RED=online` y `MOTOR_INFERENCIA=gemini`.
  - **Open-Meteo MCP**: solo en `MODO_RED=online` para entregas a domicilio.
  - **Slack**: solo en `MODO_RED=online`; si faltan credenciales o estás en `offline`, guarda en `datos/slack_simulado.log`.
  - **LangSmith**: opcional y apagado por defecto (`LANGSMITH_TRACING=false`).

## 3. Instalación desde cero

### Windows (PowerShell)
```powershell
git clone https://github.com/FredyGarcia09/pizzeria-la-fogata-agent.git
cd pizzeria-la-fogata-agent
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env_example .env
```

Si vas a descargar/cuantizar el modelo local o regenerar `sbom.json`, instala también las herramientas de exportación:
```powershell
pip install -r requirements-export.txt
```

### macOS / Linux
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp .env_example .env
```

## 4. Descargar y convertir el modelo local (INT4, NO se sube a Git)

Los pesos se almacenan en `modelos/` (excluido por `.gitignore`).

```powershell
# Modelo principal (~4B, Apache-2.0): Qwen/Qwen3-4B-Instruct-2507 -> modelos/qwen3-4b-int4-ov
.\.venv\Scripts\python.exe scripts/descargar_y_convertir_modelo.py

# Solo imprimir el comando exacto de optimum-cli sin ejecutar:
.\.venv\Scripts\python.exe scripts/descargar_y_convertir_modelo.py --solo-comando

# Opción de respaldo (~1.7B, Apache-2.0): Qwen/Qwen3-1.7B -> modelos/qwen3-1.7b-int4-ov
.\.venv\Scripts\python.exe scripts/descargar_y_convertir_modelo.py --respaldo
```

El script ejecuta `optimum-cli export openvino --task text-generation-with-past --weight-format int4 --sym --ratio 1.0 --group-size 128`, muestra el tamaño antes/después, inspecciona la distribución real de bits NNCF en `openvino_model.xml` y guarda el benchmark en `datos/benchmark_modelo_local.json`.

## 5. Variables de entorno (`.env_example`)

| Variable | Obligatoria | Valor por defecto | Descripción |
| --- | --- | --- | --- |
| `MODO_RED` | No | `offline` | Modo inicial de red (`offline` \| `online`). |
| `MOTOR_INFERENCIA` | No | `local` | Motor inicial (`local` \| `gemini`). |
| `MODELO_LOCAL_RUTA` | No | `modelos/qwen3-4b-int4-ov` | Carpeta del modelo OpenVINO IR INT4. |
| `DISPOSITIVO_LOCAL` | No | `CPU` | Dispositivo OpenVINO (`CPU`). |
| `GOOGLE_API_KEY` | No (opcional) | *(vacía)* | Solo requerida para `online + gemini`. |
| `GEMINI_MODEL` | No | `gemini-3.1-flash-lite` | Modelo remoto opcional en Google AI Studio. |
| `GEMINI_EMBEDDING_MODEL` | No | `gemini-embedding-001` | Embeddings remotos (solo en `online + gemini`). |
| `MCP_WEATHER_URL` | No | `https://open-meteo.caseyjhand.com/mcp` | Servidor MCP primario (solo en `online`). |
| `MCP_WEATHER_BACKUP_URL` | No | `https://mcp.mcpbundles.com/bundle/open-meteo` | Servidor MCP de respaldo (solo en `online`). |
| `MCP_TIMEOUT_SECONDS` | No | `12` | Timeout de consulta MCP (segundos). |
| `SLACK_WEBHOOK_URL` | No (opcional) | *(vacía)* | Incoming Webhook de Slack (solo en `online`). |
| `SLACK_BOT_TOKEN` | No (opcional) | *(vacía)* | Token bot alternativo para `chat.postMessage`. |
| `SLACK_CHANNEL_ID` | No (opcional) | *(vacía)* | Canal destino para `SLACK_BOT_TOKEN`. |
| `LANGSMITH_ENDPOINT` | No | `https://api.smith.langchain.com` | Endpoint regional de LangSmith. |
| `LANGSMITH_TRACING` | No | `false` | Apagado por defecto; solo opera en `online`. |
| `LANGSMITH_API_KEY` | No (opcional) | *(vacía)* | Llave de API de LangSmith. |
| `LANGSMITH_PROJECT` | No | `la-fogata-unidad5` | Proyecto de LangSmith. |
| `GUARDRAILS_ACTIVOS` | No | `true` | Estado inicial de protecciones en código. |
| `MAX_PASOS_GRAFO` | No | `8` | Límite máximo de pasos por turno en el grafo. |
| `HOST` | No | `127.0.0.1` | Bind obligatorio según `politica.yaml`. |
| `PORT` | No | `8000` | Puerto local de Uvicorn. |

## 6. Ejecución y verificación

### Arrancar el servidor web local
```powershell
.\.venv\Scripts\uvicorn.exe src.web.app:app --host 127.0.0.1 --port 8000
```
Abre <http://127.0.0.1:8000>.

### Comandos de verificación (Unidad 5)
```powershell
# 1. Suite completa de pruebas offline con mocks (sin cuota ni internet)
.\.venv\Scripts\pytest.exe -v

# 2. Perfil real de hardware, dispositivos OpenVINO y presupuesto 75% de RAM
.\.venv\Scripts\python.exe scripts/perfil_equipo.py

# 3. Integridad de politica.yaml/politica.lock, SHA-256 y verificación de Git
.\.venv\Scripts\python.exe scripts/verificar_paquete.py

# 4. Confirmar que el servidor solo escucha en 127.0.0.1 (Windows)
netstat -ano | findstr :8000

# 5. Regenerar el SBOM CycloneDX (opcional)
.\.venv\Scripts\cyclonedx-py.exe environment --of JSON -o sbom.json
```

### Otros scripts útiles
```powershell
.\.venv\Scripts\python.exe scripts/exportar_diagrama.py
.\.venv\Scripts\python.exe evaluacion/evaluar.py --modo ambos --local-only
```
