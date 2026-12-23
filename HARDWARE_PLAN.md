# Plan de Hardware y Cuantización — Pizzería La Fogata (Unidad 5)

## 1. Perfil real del equipo de prueba

Obtenido ejecutando `.\.venv\Scripts\python.exe scripts/perfil_equipo.py`:

| Componente | Valor medido |
| --- | --- |
| Sistema operativo | Windows 11 (`Windows-11-10.0.26300-SP0`) |
| Python (`.venv`) | `3.13.7` (wheels nativos `cp313-win_amd64` para OpenVINO 2026.5.1) |
| CPU | `AMD Ryzen 7 7435HS` (8 núcleos físicos / 16 hilos lógicos) |
| RAM total | **23.69 GB** (disponible en reposo al perfilar: ~11.94 GB) |
| Presupuesto seguro (75% RAM) | **17.77 GB** |
| GPU detectada | `NVIDIA GeForce RTX 4050 Laptop GPU` |
| NPU detectada | **No** |
| Dispositivos visibles de OpenVINO (`2026.5.1`) | `CPU` (`AMD Ryzen 7 7435HS`), `('GPU', 'NVIDIA GeForce RTX 4050 Laptop GPU (dGPU)')` |
| Dispositivo configurado por política | `CPU` (`politica.yaml` → `ajustable.dispositivo_local: "CPU"`, permanece fijado en `"CPU"`) |

> **Nota sobre unidades:** los valores `23.69`, `2.13`, `4.62` y `17.77` provienen de base 1024 (`GiB`), aunque se etiqueten como `GB` en tablas y salidas de consola.

## 2. Fórmula de presupuesto de memoria

Se usa la fórmula de estimación rápida `P × Q / 8 × 1.2` (donde `P` = parámetros en miles de millones, `Q` = bits de cuantización y `1.2` = margen para KV-cache, activaciones y overhead del runtime):

| Modelo | Parámetros (`P`) | Bits (`Q`) | Memoria estimada (GB) | Cabe en 75% RAM (17.77 GB) |
| --- | --- | --- | --- | --- |
| `Qwen3-1.7B` INT4 (respaldo) | 1.7 B | 4 | **1.02 GB** | Sí (`CABE`) |
| **`Qwen3-4B-Instruct-2507` INT4 (elegido)** | **4.0 B** | **4** | **2.40 GB** | **Sí (`CABE`)** |
| `Qwen3-4B` INT8 | 4.0 B | 8 | 4.80 GB | Sí (`CABE`) |
| `Qwen3-4B` FP16 | 4.0 B | 16 | 9.60 GB | Sí (`CABE`) |
| Modelo 7B INT4 | 7.0 B | 4 | 4.20 GB | Sí (`CABE`) |

> **Observación real**: Aunque el modelo INT4 pesa `2.13 GB` en disco (muy cerca de la estimación `2.40 GB`), el proceso Python completo con `LLMPipeline` cargado + KV-cache + FastAPI/SQLite/LangGraph consumió **~4.62 GB de RSS** (`4,727.1 MB`) tras inferencia — aún muy por debajo del presupuesto de `17.77 GB` (y cabe holgadamente en la RAM disponible de `11.94 GB`).

## 3. Model card seleccionada y opción de respaldo

| Rol | Model card en Hugging Face | Licencia | Motivo de selección |
| --- | --- | --- | --- |
| **Principal** | [`Qwen/Qwen3-4B-Instruct-2507`](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507) | `Apache-2.0` | ~4B parámetros, arquitectura `Qwen3ForCausalLM`, instruct no-thinking (respuestas directas sin bloque `<think>` largo), excelente soporte de español y *tool calling* JSON estructurado. No requiere token ni aceptación de licencia (*gated: False*). |
| **Respaldo** | [`Qwen/Qwen3-1.7B`](https://huggingface.co/Qwen/Qwen3-1.7B) | `Apache-2.0` | Disponible vía `scripts/descargar_y_convertir_modelo.py --respaldo` para equipos con 8 GB de RAM o presupuestos de CPU más ajustados. |

## 4. Comparación real antes vs. después de cuantización INT4

Comando exacto ejecutado por `scripts/descargar_y_convertir_modelo.py`:

```text
optimum-cli export openvino --model Qwen/Qwen3-4B-Instruct-2507 --task text-generation-with-past --weight-format int4 --sym --ratio 1.0 --group-size 128 modelos/qwen3-4b-int4-ov
```

### Tamaño en disco y compresión NNCF (`nncf==3.5.0`, `optimum-intel==2.4.1`)

| Métrica | Antes (HF BF16 safetensors) | Después (OpenVINO IR INT4) | Diferencia |
| --- | --- | --- | --- |
| Tamaño total | **7.49 GB** | **2.13 GB** | **−71.6%** |
| Tiempo de compresión NNCF | — | 41 s | — |

### Distribución real de tipos/bits en `modelos/qwen3-4b-int4-ov/openvino_model.xml`

- **Resumen reportado por NNCF** (254 capas):
  - `int4_sym, group size 128`: **90%** de parámetros totales (252 / 254 capas; **100%** de capas *ratio-defining*).
  - `int8_asym, per-channel`: **10%** (1 / 254 capas).
  - `float`: **0%** (1 / 254 capas).
- **Resumen real de constantes en el grafo IR** (`4,051,160,850` elementos):
  - `i4`: **89.69%** (252 tensores)
  - `u8`: **9.60%** (2 tensores)
  - `f16`: **0.70%** (253 tensores)
  - `f32` / `i64` / `i32` / `boolean`: **< 0.01%**

### Métricas reales medidas en CPU (`openvino_genai.LLMPipeline`, `DecodedResults.perf_metrics`)

| Prueba | TTFT (ms) | Latencia total (ms) | Tokens generados | Throughput (tok/s) | RAM RSS proceso | CPU | Precisión |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Chat breve en español (*"Hola, ¿qué haces?"*) | **7,288.29 ms** | **11,001.52 ms** | 45 | **11.85 tok/s** | 4,712.7 MB | 42.5% | Español natural y coherente |
| *Tool calling* estricto (*"Muéstrame el menú de pizzas por favor."*) | **2,508.00 ms** | **4,386.47 ms** | 23 | **11.72 tok/s** | 4,727.1 MB | 54.8% | Exacto: `consultar_menu(categoria="pizza")` al primer intento |

> Debido a que el modelo 4B INT4 logró *tool calling* exacto al primer intento y ~11.7–11.8 tok/s sostenidos en CPU con ~4.62 GB de RSS, se mantiene **`Qwen/Qwen3-4B-Instruct-2507 INT4`** como motor local principal; `Qwen/Qwen3-1.7B INT4` queda documentado y listo vía `--respaldo` sin requerir cambio.

### Latencias reales medidas de extremo a extremo (`offline + local`, CPU)

Pruebas manuales completas ejecutadas sobre la aplicación web con `qwen3-4b-int4-ov` en CPU:

| Escenario | Herramientas ejecutadas | Latencia real medida |
| --- | --- | --- |
| Consulta sin herramientas (pasada 1) | 0 | **13.70 s** (`13696.86 ms`) |
| Consulta sin herramientas (pasada 2) | 0 | **19.83 s** (`19830.27 ms`) |
| Pedido completo (Pedido #1 Ana López, `$250.00 MXN`, `42 min`) | 3 (`consultar_menu`, `estimar_tiempo_entrega`, `registrar_pedido_pendiente`) | **53.21 s** (`53209.75 ms`; `53.06 s` en cronómetro) |

> **Nota sobre el campo `tokens` en `datos/auditoria.jsonl`:** en eventos `TURNO_ATENDIDO`, `tokens` registra únicamente los tokens generados en la **última** llamada local de generación del turno (no la suma acumulada de todas las pasadas con herramientas), mientras que `latencia_ms` mide la duración total del turno de extremo a extremo.

### ¿Qué se perdió al comprimir a INT4 y cómo se comprobó?

No se ejecutó una comparación directa de salidas BF16 vs. INT4 por costo de RAM y tiempo en CPU. En su lugar, sí se midió la compresión real en disco (`7.49 → 2.13 GB`, `−71.6%`, `i4` `89.69%`) y se comprobó el comportamiento real en CPU sobre casos de atención y *tool calling* (incluido el caso fallido inicial `04a`, donde el recorte `[:110]` del catálogo de herramientas impedía leer los `codigo` oficiales, corregido en el prompt/herramienta sin reexportar los pesos).

### Hipótesis verificable

> *"Si elimino el recorte `[:110]` en `formatear_catalogo_herramientas` y añado guía de recuperación con códigos válidos en `pedidos.py` (sin cambiar los pesos INT4), `Qwen3-4B-Instruct-2507 INT4` dejará de pedir códigos internos y encadenará `consultar_menu` → `estimar_tiempo_entrega` → `registrar_pedido_pendiente`."*

- **Resultado:** **Cumplida** (`docs/evidencias/04a_caso_fallido_codigo_local.png` vs. `docs/evidencias/04b_pedido_offline_local.png`).

## 5. Decisión de runtime: OpenVINO GenAI en proceso vs. OVMS

| Criterio | **OpenVINO GenAI en proceso (elegido)** | OpenVINO Model Server (OVMS) |
| --- | --- | --- |
| Instalación en laptop Windows | Un `pip install` dentro de `.venv` | Requiere Docker o binario servidor separado |
| Puertos de red abiertos | **0 puertos extra** (solo `127.0.0.1:8000` de FastAPI) | Abre puerto adicional REST/gRPC |
| Superficie de ataque / soberanía | Mínima; todo en el mismo proceso auditado | Mayor; proceso/contenedor externo |
| Complejidad operativa | Arranque directo con `uvicorn` | Orquestación de 2 servicios + healthchecks |
| Escalado multi-usuario | Limitado (1 proceso) | Superior (batching continuo, múltiples workers) |

Para una sucursal única / demo local soberana sin Docker, **OpenVINO GenAI en proceso** es la decisión correcta. Si el sistema creciera a múltiples sucursales concurrentes, convendría migrar la inferencia a OVMS en un servidor dedicado dentro de la LAN.

## 6. Opción de nube si el hardware no alcanzara

Si la aplicación se desplegara en un equipo sin RAM suficiente (p. ej. < 8 GB) o con latencia CPU inaceptable, el diseño híbrido permite activar los dos switches en **Control y auditoría**:

1. `modo_red = "online"`
2. `motor_inferencia = "gemini"` (con `GOOGLE_API_KEY` configurada en `.env`, usando `gemini-3.1-flash-lite`)

En `offline`, la regla dura de `politica.yaml` impide usar Gemini (`HTTP 409 Conflict`).

## 7. Limitación principal de hardware

- **Latencia de generación en CPU**: Aunque `11.7–11.8 tok/s` es usable para turnos cortos, en pruebas reales de extremo a extremo el sistema tardó **`13.70–19.83 s`** sin herramientas y **`53.21 s`** (`53.06 s` en cronómetro) para un pedido completo con 3 herramientas (más el **TTFT de ~2.5 s a 7.3 s** por pasada). Resulta perceptiblemente más lento que una API en la nube o una GPU dedicada; `politica.yaml` mantiene `dispositivo_local: "CPU"` aunque OpenVINO `2026.5.1` exponga `('GPU', 'NVIDIA GeForce RTX 4050 Laptop GPU (dGPU)')`. En una laptop más modesta (sin AVX2/8 núcleos) convendrá usar `--respaldo` (`Qwen3-1.7B INT4`).
