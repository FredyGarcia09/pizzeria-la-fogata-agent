# Soberanía, Gobernanza y Decisión de Liberación — Pizzería La Fogata

## 1. Mapa de flujo de datos por modo de operación

| # | Componente | `offline + local` *(default)* | `online + local` | `online + gemini` *(LangSmith off)* | `online + gemini` *(LangSmith on)* |
| --- | --- | --- | --- | --- | --- |
| 1 | Inferencia LLM (razonamiento y *tool calling*) | **Local** (OpenVINO CPU) | **Local** (OpenVINO CPU) | Externo (`generativelanguage.googleapis.com`) | Externo (`generativelanguage.googleapis.com`) |
| 2 | Embeddings / RAG sobre `docs/conocimiento/` | **Local** (búsqueda léxica) | **Local** (búsqueda léxica) | Externo (`gemini-embedding-001`) | Externo (`gemini-embedding-001`) |
| 3 | Catálogo y pedidos (SQLite `datos/la_fogata.db`) | **Local** | **Local** | **Local** | **Local** |
| 4 | Memoria corto plazo (`datos/checkpoints.db`) | **Local** | **Local** | **Local** | **Local** |
| 5 | Preferencias largo plazo (`datos/store.db`) | **Local** | **Local** | **Local** | **Local** |
| 6 | Interfaz web y assets (`vendor/` Bootstrap/Icons/DataTables) | **Local** (`127.0.0.1`) | **Local** (`127.0.0.1`) | **Local** (`127.0.0.1`) | **Local** (`127.0.0.1`) |
| 7 | Estimación de entrega / clima | **Local** (cola real + nota ambiental) | Externo (`open-meteo` MCP en domicilio) | Externo (`open-meteo` MCP en domicilio) | Externo (`open-meteo` MCP en domicilio) |
| 8 | Notificaciones de confirmación y alertas | **Local** (`datos/slack_simulado.log`) | Externo (Slack si hay credenciales) | Externo (Slack si hay credenciales) | Externo (Slack si hay credenciales) |
| 9 | Auditoría estructurada y trazas | **Local** (`auditoria.jsonl` + `.csv`) | **Local** (`auditoria.jsonl` + `.csv`) | **Local** (`auditoria.jsonl` + `.csv`) | Externo (`*.smith.langchain.com`) |
| | **Conteo exacto de componentes locales** | **9 de 9 (100%)** | **7 de 9 (77.8%)** | **4 de 9 (44.4%)** | **3 de 9 (33.3%)** |

> En modo `offline + local` (configuración por defecto en `politica.yaml` y `.env_example`), **9 de 9** componentes operan íntegramente en la máquina local sin tráfico saliente.

## 2. Controles de soberanía implementados

1. **Política como configuración con integridad verificada (`politica.yaml` + `politica.lock`)**:
   - Sección `bloqueado` protegida por SHA-256 (`politica.lock`, verificado al arrancar con `hmac.compare_digest`). Si se altera `bloqueado`, el arranque falla con `ErrorIntegridadPolitica`.
   - Bind obligatorio en `127.0.0.1` (`HOST` distinto lanza `ConflictoPoliticaError`).
   - Prohibición dura de escribir fuera de `datos/` (`validar_ruta_en_datos`).
   - Prohibición dura de `offline + gemini` (HTTP `409 Conflict` en `POST /api/gobernanza/motor-inferencia`).
2. **Guardia central de red (`src/seguridad/guardia_red.py`)**:
   - Intercepta toda salida hacia MCP clima, Slack, embeddings/LLM Gemini y LangSmith.
   - En `offline` bloquea toda conexión externa, registra `RED_BLOQUEADA` en `auditoria.jsonl` y devuelve respuesta degradada limpia.
   - En `online` exige HTTPS, solo permite dominios declarados en `politica.yaml` (`dominios_permitidos_online`) y bloquea cualquier subdominio `*.smith.langchain.com` cuando LangSmith está apagado.
   - **Alcance de `GuardiaRed`**: opera estrictamente a nivel de aplicación (no sustituye el firewall del sistema operativo ni apagar físicamente el Wi-Fi).
3. **Separación de switches y vista cliente limpia**:
   - Los switches `modo_red` y `motor_inferencia` viven únicamente en **Control y auditoría**; la pestaña **Atención al cliente** no los muestra ni permite modificarlos.
4. **Auditoría estructurada sin PII**:
   - `datos/auditoria.jsonl` (y compatibilidad `datos/auditoria.csv`) registran `timestamp`, `evento`, `thread_id`, `modo_red`, `motor_inferencia`, `dispositivo`, `modelo`, `herramienta`, `destino_red`, `accion_red` (`permitido` | `bloqueado` | `local`), `latencia_ms`, `tokens` y `detalle_sin_pii`.
   - Teléfonos, tarjetas y direcciones particulares se enmascaran antes de persistirse.
5. **Cadena de suministro y Git limpio**:
   - `sbom.json` generado en formato CycloneDX 1.6 (`140` componentes, `0` llaves, `0` rutas personales) desde el `.venv` combinado, por lo que incluye también paquetes de exportación y pruebas (`torch`, `transformers`, `optimum-intel`, `nncf`, `pytest` y `cyclonedx-bom`).
   - **Telemetría de dependencias (`openvino-telemetry==2026.5.1`)**: instalado como dependencia transitiva de OpenVINO/NNCF; está documentado transparentemente en `sbom.json` y es desactivable (por ejemplo mediante configuración/opt-out de OpenVINO Telemetry; además, en pruebas soberanas se recomienda firewall del SO o Wi-Fi apagado).
   - Assets frontend servidos desde `src/web/static/vendor/` sin CDN.
   - `.gitignore` y `scripts/verificar_paquete.py` impiden rastrear `.env`, llaves, pesos (`modelos/`, `*.bin`, `*.safetensors`) y `datos/*` (excepto `.gitkeep`).

## 3. Decisión de liberación basada en evidencia

**Decisión actual: `LIBERACIÓN APROBADA PARA DEMO / ENTORNO LOCAL CONTROLADO`** — todas las verificaciones locales, en línea e instalación desde cero en carpeta limpia desde `README.md` quedaron completadas; para producción real multiusuario siguen pendientes los controles de la sección 6 (como login/RBAC). No es apta para exposición pública ni producción multiusuario sin autenticación.

| Evidencia | Resultado real verificado |
| --- | --- |
| Estado de liberación | **`LIBERACIÓN APROBADA PARA DEMO / ENTORNO LOCAL CONTROLADO`** (verificaciones locales, en línea e instalación limpia completadas) |
| `netstat -ano` en vivo | Escucha exclusiva en `127.0.0.1:8000` (sin puertos extra) |
| `politica.yaml` / `politica.lock` | `OK` (hash SHA-256 validado al arrancar; manipulación detectada en test) |
| `scripts/verificar_paquete.py` | `Estado general: OK`, `0` archivos prohibidos rastreados por Git |
| `sbom.json` | CycloneDX 1.6 válido (`140` componentes desde `.venv` combinado, `0` llaves, `0` rutas personales; incluye `torch`, `transformers`, `optimum-intel`, `nncf`, `pytest`, `cyclonedx-bom` y `openvino-telemetry==2026.5.1` transitivo) |
| `scripts/perfil_equipo.py` | AMD Ryzen 7 7435HS (8C/16T), 23.69 GB RAM (`GiB`), presupuesto 75% = 17.77 GB (`GiB`), NPU: No, OV `2026.5.1`: `CPU` + `('GPU', 'NVIDIA GeForce RTX 4050 Laptop GPU (dGPU)')` |
| Benchmark `Qwen3-4B-Instruct-2507` INT4 | 7.49 GB → 2.13 GB (`−71.6%`), `89.69%` `i4`, `11.7–11.8 tok/s` en CPU, *tool calling* exacto al primer intento, `~4.62 GB` RSS (`GiB`) |
| Prueba en vivo `offline + local` (Wi-Fi apagado) | **Verificada**: Pedido #1 (Ana López, `$250.00 MXN`, `42 min`, `53.21 s` con 3 herramientas), aprobación y paso a `EN_PREPARACION` |
| Bloqueos en vivo (`GuardiaRed` y regla dura) | **Verificados**: `RED_BLOQUEADA` hacia `hooks.slack.com` y `CONFLICTO_OFFLINE_GEMINI` (HTTP `409 Conflict`) |
| Prueba en vivo `online + gemini` (Wi-Fi encendido) | **Verificada**: pedido sintético atendido con `gemini-3.1-flash-lite` + aviso real entregado en Slack |
| `datos/auditoria.jsonl` en vivo | **Verificado sin PII** (enmascarado activo; timestamps registrados en UTC `+00:00`) |
| Prueba de mitigación antes/después | **Antes (`online` + allowlist):** Slack envía vía webhook y `gemini` se permite en `online`. **Después (`offline`):** `guardia_red.py` bloquea MCP/Slack/LangSmith (`bloqueado_offline`, a nivel de aplicación), fuerza `motor_inferencia="local"`, apaga `LANGSMITH_TRACING`, y rechaza `offline + gemini` con HTTP `409 Conflict`. |
| Assets web sin internet | `0` referencias `https://cdn.` en `index.html` y `app.js`; 13 archivos servidos localmente desde `/static/vendor/` |
| Suite automatizada `pytest -v` | **`112 passed`** en offline con mocks (comportamiento, localidad, hardware/runtime, reproducibilidad y regresión) |
| Instalación en carpeta limpia desde `README.md` | **Verificada** (clonado desde cero, `.venv`, dependencias y arranque guiado por `README.md`; `docs/evidencias/15_instalacion_carpeta_limpia.png`) |

## 4. Dos aprendizajes clave

1. **Separar la política inmutable (`bloqueado` + `politica.lock`) de los ajustes operativos (`ajustable`)** evita errores silenciosos al operar en campo: cambiar parámetros del horno o alternar `modo_red` no rompe el hash, mientras que alterar el bind `127.0.0.1` o la lista blanca de dominios detiene el arranque con error explícito.
2. **Validar salidas reales de herramientas de diagnóstico evita falsos hallazgos**: en Windows, el filtro inicial para detectar NPU coincidió erróneamente con la subcadena `npu` dentro de `Input` (`i-npu-t`), y la primera llamada a `LLMPipeline.generate(prompt, config)` devolvió `str` sin `perf_metrics` reales; usar límites de palabra `\b...\b` y `generate([prompt], config)` permitió obtener datos precisos (`NPU: No`, `TTFT 2.5–7.3 s`, `11.8 tok/s`).

## 5. Una limitación importante

- **Latencia y concurrencia en CPU**: El modelo `Qwen3-4B-Instruct-2507 INT4` consume ~4.62 GB (`GiB`) de RAM y, en pruebas reales de extremo a extremo en CPU, tardó **`13.70–19.83 s`** sin herramientas y **`53.21 s`** para un pedido completo con 3 herramientas (además de `4.4–11.0 s` por generación aislada), por lo que no escala bien a múltiples clientes simultáneos sin cola de peticiones ni aceleración por GPU/OVMS.

## 6. Qué falta para producción real

- **Autenticación y autorización (login + RBAC)**: actualmente **no existe login**; cualquiera con acceso local a `http://127.0.0.1:8000` puede abrir las pestañas **Pedidos y aprobaciones** y **Control y auditoría** y cambiar switches o aprobar pedidos. Para producción real se requiere login con sesiones seguras y roles separados (`cliente` vs `operador` vs `administrador`).
- **HTTPS / TLS y proxy inverso** con encabezados de seguridad (`CSP`, `HSTS`, CSRF) si se expusiera fuera de `127.0.0.1`.
- **Respaldos cifrados** y retención controlada para `datos/la_fogata.db`, `checkpoints.db`, `store.db` y `auditoria.jsonl`.
- **Monitoreo centralizado y alertas** (métricas de latencia p95, fallos de JSON de *tool calling*, disco y RAM) y servidor de inferencia dedicado (p. ej. OVMS/GPU) si la demanda crece.
