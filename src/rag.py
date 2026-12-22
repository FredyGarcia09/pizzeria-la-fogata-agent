import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Protocol


class EmbedderProtocol(Protocol):
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


def similitud_coseno(v1: list[float], v2: list[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    punto = sum(a * b for a, b in zip(v1, v2))
    norma_1 = math.sqrt(sum(a * a for a in v1))
    norma_2 = math.sqrt(sum(b * b for b in v2))
    if norma_1 == 0.0 or norma_2 == 0.0:
        return 0.0
    return punto / (norma_1 * norma_2)


def _tokenizar(texto: str) -> set[str]:
    limpio = re.sub(r"[^a-záéíóúñü0-9\s]", " ", texto.lower())
    stopwords = {"el", "la", "los", "las", "de", "del", "y", "o", "en", "a", "que", "con", "por", "para", "si", "su", "es", "un", "una"}
    return {t for t in limpio.split() if len(t) > 1 and t not in stopwords}


def fragmentar_texto(texto: str, fuente: str, max_chars: int = 420) -> list[dict[str, str]]:
    bloques = [b.strip() for b in re.split(r"\n\s*\n", texto.strip()) if b.strip()]
    chunks: list[dict[str, str]] = []
    buffer = ""
    for bloque in bloques:
        if len(buffer) + len(bloque) + 2 <= max_chars:
            buffer = f"{buffer}\n\n{bloque}".strip()
        else:
            if buffer:
                chunks.append({"fuente": fuente, "texto": buffer})
            buffer = bloque
    if buffer:
        chunks.append({"fuente": fuente, "texto": buffer})
    return chunks


class IndiceConocimiento:
    """RAG ligero sobre archivos .txt con caché en JSON y respaldo léxico."""

    def __init__(
        self,
        conocimiento_dir: Path | str,
        indice_path: Path | str,
        embedder: EmbedderProtocol | None = None,
        permitir_embeddings_remotos: Callable[[], bool] | bool = True,
        guardia_red: Any | None = None,
    ) -> None:
        self.conocimiento_dir = Path(conocimiento_dir)
        self.indice_path = Path(indice_path)
        self.embedder = embedder
        self._permitir_embeddings_remotos = permitir_embeddings_remotos
        self.guardia_red = guardia_red
        self._chunks: list[dict[str, Any]] = []

    def _puede_usar_embeddings_remotos(self) -> bool:
        if self.embedder is None:
            return False
        permitido = (
            self._permitir_embeddings_remotos()
            if callable(self._permitir_embeddings_remotos)
            else bool(self._permitir_embeddings_remotos)
        )
        if not permitido:
            return False
        if self.guardia_red is not None:
            verif = self.guardia_red.verificar_url(
                "https://generativelanguage.googleapis.com",
                servicio="gemini_embeddings",
                herramienta="consultar_politicas_faq",
            )
            return bool(verif.get("permitido"))
        return True

    def _leer_documentos(self) -> tuple[str, list[dict[str, str]]]:
        archivos = sorted(self.conocimiento_dir.glob("*.txt"))
        hasher = hashlib.sha256()
        chunks: list[dict[str, str]] = []
        for archivo in archivos:
            contenido = archivo.read_text(encoding="utf-8")
            hasher.update(archivo.name.encode("utf-8"))
            hasher.update(contenido.encode("utf-8"))
            chunks.extend(fragmentar_texto(contenido, archivo.name))
        return hasher.hexdigest(), chunks

    def construir_o_cargar(self) -> list[dict[str, Any]]:
        hash_actual, chunks_base = self._leer_documentos()

        if self.indice_path.exists():
            try:
                cache = json.loads(self.indice_path.read_text(encoding="utf-8"))
                if cache.get("hash") == hash_actual and cache.get("chunks"):
                    tiene_vectores = all("vector" in c for c in cache["chunks"])
                    if tiene_vectores or self.embedder is None:
                        self._chunks = cache["chunks"]
                        return self._chunks
            except Exception:
                pass

        chunks_finales: list[dict[str, Any]] = [dict(c) for c in chunks_base]
        if self._puede_usar_embeddings_remotos() and chunks_finales:
            try:
                vectores = self.embedder.embed_documents([c["texto"] for c in chunks_finales])  # type: ignore[union-attr]
                for c, vec in zip(chunks_finales, vectores):
                    c["vector"] = list(vec)
            except Exception:
                pass

        self.indice_path.parent.mkdir(parents=True, exist_ok=True)
        self.indice_path.write_text(
            json.dumps({"hash": hash_actual, "chunks": chunks_finales}, ensure_ascii=False),
            encoding="utf-8",
        )
        self._chunks = chunks_finales
        return self._chunks

    def buscar(self, consulta: str, top_k: int = 3) -> list[dict[str, Any]]:
        if not self._chunks:
            self.construir_o_cargar()
        if not self._chunks:
            return []

        if self._puede_usar_embeddings_remotos() and all("vector" in c for c in self._chunks):
            try:
                q_vec = self.embedder.embed_query(consulta)  # type: ignore[union-attr]
                puntuados = [
                    {
                        "fuente": c["fuente"],
                        "texto": c["texto"],
                        "score": round(similitud_coseno(q_vec, c["vector"]), 4),
                        "modo": "embeddings",
                    }
                    for c in self._chunks
                ]
                puntuados.sort(key=lambda x: x["score"], reverse=True)
                return puntuados[:top_k]
            except Exception:
                pass

        # Respaldo léxico determinista cuando no hay embeddings disponibles
        tokens_q = _tokenizar(consulta)
        puntuados_lex: list[dict[str, Any]] = []
        for c in self._chunks:
            tokens_c = _tokenizar(c["texto"])
            inter = len(tokens_q & tokens_c)
            score = inter / max(1, len(tokens_q))
            puntuados_lex.append({
                "fuente": c["fuente"],
                "texto": c["texto"],
                "score": round(score, 4),
                "modo": "lexico",
            })
        puntuados_lex.sort(key=lambda x: x["score"], reverse=True)
        return puntuados_lex[:top_k]
