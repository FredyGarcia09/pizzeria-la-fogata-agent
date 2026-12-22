import argparse
import json
import platform
import subprocess
import sys
from typing import Any

import psutil


def calcular_memoria_gb(parametros_b: float, bits: int, overhead: float = 1.2) -> float:
    """Fórmula de referencia: P(B) * Q(bits) / 8 * 1.2 (GB aproximados)."""
    return round((float(parametros_b) * float(bits) / 8.0) * float(overhead), 2)


def _info_cpu_win() -> str:
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"],
            text=True,
            timeout=8,
        ).strip()
        return out or platform.processor()
    except Exception:
        return platform.processor()


def _info_gpus_win() -> list[str]:
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }",
            ],
            text=True,
            timeout=8,
        )
        return [l.strip() for l in out.splitlines() if l.strip()]
    except Exception:
        return []


def _dispositivos_openvino() -> list[dict[str, str]]:
    try:
        import openvino as ov

        core = ov.Core()
        devs = []
        for dev in core.available_devices:
            try:
                nombre = str(core.get_property(dev, "FULL_DEVICE_NAME"))
            except Exception:
                nombre = dev
            devs.append({"id": dev, "nombre": nombre})
        return devs
    except Exception as exc:
        return [{"id": "ERROR", "nombre": str(exc)}]


def _detectar_npu(ov_devs: list[dict[str, str]]) -> bool:
    if any("NPU" in d["id"].upper() for d in ov_devs):
        return True
    if sys.platform == "win32":
        try:
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-CimInstance Win32_PnPEntity | Where-Object { $_.Name -match '\\b(NPU|Neural|AI Boost)\\b' }).Name",
                ],
                text=True,
                timeout=8,
            ).strip()
            return bool(out)
        except Exception:
            return False
    return False


def obtener_perfil_equipo() -> dict[str, Any]:
    vm = psutil.virtual_memory()
    ram_total_gb = round(vm.total / (1024**3), 2)
    ram_disp_gb = round(vm.available / (1024**3), 2)
    presupuesto_75_gb = round(ram_total_gb * 0.75, 2)

    cpu_nombre = _info_cpu_win() if sys.platform == "win32" else platform.processor()
    gpus = _info_gpus_win() if sys.platform == "win32" else []
    ov_devs = _dispositivos_openvino()
    tiene_npu = _detectar_npu(ov_devs)

    estimaciones = []
    for nombre, params_b, bits in (
        ("Qwen3-1.7B INT4", 1.7, 4),
        ("Qwen3-4B INT4", 4.0, 4),
        ("Qwen3-4B INT8", 4.0, 8),
        ("Qwen3-4B FP16", 4.0, 16),
        ("Modelo 7B INT4", 7.0, 4),
    ):
        mem_gb = calcular_memoria_gb(params_b, bits, overhead=1.2)
        estimaciones.append({
            "modelo": nombre,
            "parametros_b": params_b,
            "bits": bits,
            "memoria_estimada_gb": mem_gb,
            "cabe_en_75_ram": mem_gb <= presupuesto_75_gb,
        })

    return {
        "sistema": platform.platform(),
        "python": platform.python_version(),
        "cpu": cpu_nombre,
        "nucleos_fisicos": psutil.cpu_count(logical=False),
        "nucleos_logicos": psutil.cpu_count(logical=True),
        "ram_total_gb": ram_total_gb,
        "ram_disponible_gb": ram_disp_gb,
        "presupuesto_75_ram_gb": presupuesto_75_gb,
        "gpus": gpus,
        "npu_detectada": tiene_npu,
        "dispositivos_openvino": ov_devs,
        "estimaciones_memoria": estimaciones,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Perfil de hardware y presupuesto de memoria OpenVINO")
    parser.add_argument("--json", action="store_true", help="Imprime el perfil en JSON")
    args = parser.parse_args()

    perfil = obtener_perfil_equipo()
    if args.json:
        print(json.dumps(perfil, ensure_ascii=False, indent=2))
        return

    print("=== Perfil de equipo — Pizzería La Fogata (U5) ===")
    print(f"Sistema:        {perfil['sistema']}")
    print(f"Python:         {perfil['python']}")
    print(f"CPU:            {perfil['cpu']} ({perfil['nucleos_fisicos']} físicos / {perfil['nucleos_logicos']} lógicos)")
    print(f"RAM total:      {perfil['ram_total_gb']} GB (disponible: {perfil['ram_disponible_gb']} GB)")
    print(f"Presupuesto 75%: {perfil['presupuesto_75_ram_gb']} GB")
    print(f"GPU(s):         {', '.join(perfil['gpus']) or 'No detectada'}")
    print(f"NPU detectada:  {'Sí' if perfil['npu_detectada'] else 'No'}")
    print("Dispositivos OpenVINO:")
    for d in perfil["dispositivos_openvino"]:
        print(f"  - {d['id']}: {d['nombre']}")
    print("\nFórmula de memoria: P * Q / 8 * 1.2 (GB)")
    for e in perfil["estimaciones_memoria"]:
        marca = "CABE" if e["cabe_en_75_ram"] else "EXCEDE"
        print(f"  - {e['modelo']:16s}: {e['memoria_estimada_gb']:5.2f} GB  [{marca}]")


if __name__ == "__main__":
    main()
