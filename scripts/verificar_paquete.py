import argparse
import fnmatch
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from src.seguridad.politica import ErrorIntegridadPolitica, cargar_y_verificar_politica

ARCHIVOS_CLAVE = [
    "politica.yaml",
    "politica.lock",
    "sbom.json",
    "requirements.txt",
    "src/seguridad/politica.py",
    "src/seguridad/guardia_red.py",
    "src/llm/motor_local.py",
    "src/grafo/agente.py",
    "src/guardrails/nodo_herramientas.py",
]

PATRONES_PROHIBIDOS_GIT = [
    ".env",
    ".env.local",
    "*.pem",
    "*.key",
    "modelos/*",
    "*.bin",
    "*.safetensors",
    "*.gguf",
    "*.onnx",
    "openvino_*.xml",
]


def _sha256_archivo(ruta: Path) -> str:
    h = hashlib.sha256()
    with ruta.open("rb") as fh:
        for bloque in iter(lambda: fh.read(65536), b""):
            h.update(bloque)
    return h.hexdigest()


def _detectar_archivos_prohibidos(rutas_git: list[str]) -> list[str]:
    infracciones: list[str] = []
    for rel in rutas_git:
        norm = rel.replace("\\", "/").strip()
        if not norm:
            continue
        if norm.startswith("datos/") and norm != "datos/.gitkeep":
            infracciones.append(norm)
            continue
        nombre = norm.rsplit("/", 1)[-1]
        for pat in PATRONES_PROHIBIDOS_GIT:
            if fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(nombre, pat):
                infracciones.append(norm)
                break
    return sorted(set(infracciones))


def verificar_paquete(raiz: Path = RAIZ) -> dict[str, Any]:
    errores: list[str] = []

    politica_ok = False
    try:
        cargar_y_verificar_politica(raiz / "politica.yaml", raiz / "politica.lock")
        politica_ok = True
    except ErrorIntegridadPolitica as exc:
        errores.append(str(exc))

    hashes: dict[str, str | None] = {}
    for rel in ARCHIVOS_CLAVE:
        p = raiz / rel
        hashes[rel] = _sha256_archivo(p) if p.exists() else None

    prohibidos: list[str] = []
    try:
        salida = subprocess.check_output(
            ["git", "ls-files"],
            cwd=str(raiz),
            text=True,
            timeout=10,
        )
        prohibidos = _detectar_archivos_prohibidos(salida.splitlines())
        if prohibidos:
            errores.append(
                "Archivos prohibidos rastreados por Git: " + ", ".join(prohibidos)
            )
    except Exception as exc:
        errores.append(f"No se pudo ejecutar git ls-files: {exc}")

    return {
        "ok": len(errores) == 0,
        "politica_valida": politica_ok,
        "archivos_prohibidos_git": prohibidos,
        "hashes_sha256": hashes,
        "errores": errores,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Verifica integridad del paquete, hashes y archivos en Git")
    parser.add_argument("--json", action="store_true", help="Muestra salida en formato JSON")
    args = parser.parse_args()

    res = verificar_paquete(RAIZ)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print("=== Verificación de paquete — Pizzería La Fogata (U5) ===")
        print(f"Política / politica.lock: {'OK' if res['politica_valida'] else 'ERROR'}")
        print(f"Archivos prohibidos en Git: {len(res['archivos_prohibidos_git'])}")
        print("\nSHA-256 de archivos clave:")
        for rel, digest in res["hashes_sha256"].items():
            print(f"  - {rel:38s}: {digest or '(no encontrado aún)'}")
        if res["errores"]:
            print("\nERRORES:")
            for err in res["errores"]:
                print(f"  ! {err}")
        else:
            print("\nEstado general: OK")

    raise SystemExit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()
