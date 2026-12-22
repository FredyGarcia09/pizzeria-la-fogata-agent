import argparse
from collections import Counter
import json
import math
from pathlib import Path
import subprocess
import sys
import urllib.request
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

MODELO_PRINCIPAL = "Qwen/Qwen3-4B-Instruct-2507"
SALIDA_PRINCIPAL = "modelos/qwen3-4b-int4-ov"
MODELO_RESPALDO = "Qwen/Qwen3-1.7B"
SALIDA_RESPALDO = "modelos/qwen3-1.7b-int4-ov"


def construir_comando_export(modelo: str, salida: str) -> list[str]:
    cli = Path(sys.executable).parent / ("optimum-cli.exe" if sys.platform == "win32" else "optimum-cli")
    exe = str(cli) if cli.exists() else "optimum-cli"
    return [
        exe,
        "export",
        "openvino",
        "--model",
        modelo,
        "--task",
        "text-generation-with-past",
        "--weight-format",
        "int4",
        "--sym",
        "--ratio",
        "1.0",
        "--group-size",
        "128",
        salida,
    ]


def obtener_tamano_hf_gb(modelo: str) -> float | None:
    try:
        url = f"https://huggingface.co/api/models/{modelo}?blobs=true"
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        total = sum(
            int(s.get("size") or 0)
            for s in data.get("siblings", [])
            if str(s.get("rfilename", "")).endswith((".safetensors", ".bin"))
        )
        return round(total / (1024**3), 2) if total > 0 else None
    except Exception:
        return None


def calcular_tamano_dir_gb(ruta: Path) -> float:
    total = sum(f.stat().st_size for f in ruta.rglob("*") if f.is_file())
    return round(total / (1024**3), 2)


def inspeccionar_distribucion_bits(modelo_xml: Path) -> dict[str, Any]:
    import openvino as ov

    core = ov.Core()
    model = core.read_model(str(modelo_xml))
    conteo_elementos: Counter[str] = Counter()
    conteo_nodos: Counter[str] = Counter()
    for op in model.get_ops():
        if op.get_type_name() == "Constant":
            dtype = str(op.get_output_element_type(0).get_type_name())
            forma = list(op.get_output_shape(0))
            n_elem = int(math.prod(forma)) if forma else 1
            conteo_nodos[dtype] += 1
            conteo_elementos[dtype] += n_elem
    total_elem = max(1, sum(conteo_elementos.values()))
    distribucion = {
        k: {
            "tensores": conteo_nodos[k],
            "elementos": conteo_elementos[k],
            "porcentaje": round((conteo_elementos[k] / total_elem) * 100, 2),
        }
        for k, _ in conteo_elementos.most_common()
    }
    return {"total_elementos": total_elem, "por_tipo": distribucion}


def probar_modelo_local(salida: Path) -> dict[str, Any]:
    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_core.tools import tool

    from src.llm.motor_local import MotorLocalOpenVINO

    @tool
    def consultar_menu(categoria: str = "") -> dict[str, Any]:
        """Consulta el menú oficial de Pizzería La Fogata (pizza, complemento o bebida)."""
        return {"ok": True}

    motor = MotorLocalOpenVINO(salida, dispositivo="CPU", max_new_tokens=160, temperature=0.1)
    motor.bind_tools([consultar_menu])

    r_chat = motor.invoke([
        SystemMessage(content="Eres el asistente de Pizzería La Fogata en Uriangato. Responde breve en español."),
        HumanMessage(content="Hola, ¿qué haces?"),
    ])
    m_chat = dict(motor.ultimas_metricas)

    r_tool = motor.invoke([
        SystemMessage(content="Eres el asistente de Pizzería La Fogata. Si piden ver pizzas, usa consultar_menu."),
        HumanMessage(content="Muéstrame el menú de pizzas por favor."),
    ])
    m_tool = dict(motor.ultimas_metricas)

    return {
        "prueba_chat": {
            "respuesta": str(r_chat.content)[:300],
            "metricas": m_chat,
        },
        "prueba_tool_calling": {
            "tool_calls": list(r_tool.tool_calls or []),
            "respuesta_texto": str(r_tool.content)[:300],
            "metricas": m_tool,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Descarga y convierte un modelo Qwen3 a OpenVINO IR INT4")
    parser.add_argument("--modelo", default=MODELO_PRINCIPAL)
    parser.add_argument("--salida", default=SALIDA_PRINCIPAL)
    parser.add_argument("--respaldo", action="store_true", help=f"Usa el modelo de respaldo {MODELO_RESPALDO}")
    parser.add_argument("--solo-comando", action="store_true", help="Solo imprime el comando exacto sin ejecutar")
    parser.add_argument("--sin-prueba", action="store_true", help="Omite la inferencia de prueba posterior")
    parser.add_argument("--solo-inspeccion", action="store_true", help="Inspecciona y prueba un modelo ya exportado")
    args = parser.parse_args()

    modelo = MODELO_RESPALDO if args.respaldo else args.modelo
    salida_str = SALIDA_RESPALDO if args.respaldo and args.salida == SALIDA_PRINCIPAL else args.salida
    salida = Path(salida_str)
    if not salida.is_absolute():
        salida = RAIZ / salida

    cmd = construir_comando_export(modelo, str(salida))
    print("Comando exacto de exportación INT4:")
    print(" ", " ".join(cmd))

    if args.solo_comando:
        return

    tam_antes_gb = obtener_tamano_hf_gb(modelo)
    print(f"Tamaño origen estimado en Hugging Face ({modelo}): {tam_antes_gb} GB")

    if not args.solo_inspeccion:
        salida.parent.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(cmd, check=False)
        if res.returncode != 0:
            raise SystemExit(res.returncode)

    xml_path = salida / "openvino_model.xml"
    if not xml_path.exists():
        raise FileNotFoundError(f"No se encontró {xml_path} tras la exportación.")

    tam_despues_gb = calcular_tamano_dir_gb(salida)
    reduccion_pct = (
        round((1 - (tam_despues_gb / tam_antes_gb)) * 100, 1) if tam_antes_gb else None
    )
    distribucion = inspeccionar_distribucion_bits(xml_path)

    print(f"\nTamaño después (OpenVINO IR INT4): {tam_despues_gb} GB (reducción: {reduccion_pct}%)")
    print("Distribución de bits/tipos de constantes (NNCF):")
    for dtype, info in distribucion["por_tipo"].items():
        print(f"  - {dtype}: {info['porcentaje']}% ({info['tensores']} tensores)")

    reporte: dict[str, Any] = {
        "modelo_origen": modelo,
        "ruta_exportada": str(salida_str),
        "comando": " ".join(cmd),
        "tamano_antes_gb": tam_antes_gb,
        "tamano_despues_gb": tam_despues_gb,
        "reduccion_porcentaje": reduccion_pct,
        "distribucion_bits": distribucion,
    }

    if not args.sin_prueba:
        print("\nEjecutando prueba real de inferencia y tool calling en CPU...")
        reporte["benchmark"] = probar_modelo_local(salida)
        print("Chat:", reporte["benchmark"]["prueba_chat"]["respuesta"])
        print("Métricas chat:", reporte["benchmark"]["prueba_chat"]["metricas"])
        print("Tool calls:", reporte["benchmark"]["prueba_tool_calling"]["tool_calls"])
        print("Métricas tool:", reporte["benchmark"]["prueba_tool_calling"]["metricas"])

    datos_dir = RAIZ / "datos"
    datos_dir.mkdir(parents=True, exist_ok=True)
    nombre_json = "benchmark_modelo_respaldo.json" if args.respaldo else "benchmark_modelo_local.json"
    out_json = datos_dir / nombre_json
    out_json.write_text(json.dumps(reporte, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nReporte guardado en {out_json}")


if __name__ == "__main__":
    main()
