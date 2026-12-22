from pathlib import Path

from src.rag import IndiceConocimiento, similitud_coseno


class EmbeddingsMock:
    def __init__(self):
        self.llamadas_docs = 0
        self.llamadas_query = 0

    def embed_documents(self, textos):
        self.llamadas_docs += 1
        vectores = []
        for t in textos:
            tl = t.lower()
            vectores.append([
                1.0 if "lluvia" in tl else 0.1,
                1.0 if ("mitad" in tl or "masa" in tl) else 0.1,
                1.0 if ("jalapeño" in tl or "factura" in tl or "cancelar" in tl) else 0.1,
            ])
        return vectores

    def embed_query(self, texto):
        self.llamadas_query += 1
        tl = texto.lower()
        return [
            1.0 if "lluvia" in tl else 0.1,
            1.0 if ("mitad" in tl or "masa" in tl) else 0.1,
            1.0 if ("jalapeño" in tl or "factura" in tl) else 0.1,
        ]


def test_similitud_coseno_basica():
    assert round(similitud_coseno([1.0, 0.0], [1.0, 0.0]), 4) == 1.0
    assert round(similitud_coseno([1.0, 0.0], [0.0, 1.0]), 4) == 0.0
    assert similitud_coseno([0.0, 0.0], [1.0, 0.0]) == 0.0


def test_rag_cache_en_disco_y_consulta_semantica(settings_prueba):
    emb = EmbeddingsMock()
    rag1 = IndiceConocimiento(
        conocimiento_dir=settings_prueba.conocimiento_dir,
        indice_path=settings_prueba.indice_rag_path,
        embedder=emb,
    )
    rag1.construir_o_cargar()
    assert settings_prueba.indice_rag_path.exists()
    assert emb.llamadas_docs == 1

    # Segunda instancia reutiliza datos/indice.json sin recalcular embed_documents
    rag2 = IndiceConocimiento(
        conocimiento_dir=settings_prueba.conocimiento_dir,
        indice_path=settings_prueba.indice_rag_path,
        embedder=emb,
    )
    rag2.construir_o_cargar()
    assert emb.llamadas_docs == 1

    resultados = rag2.buscar("¿Cuánto tarda la entrega si hay lluvia?", top_k=2)
    assert len(resultados) >= 1
    assert any("lluvia" in r["texto"].lower() and "+15 min" in r["texto"].lower() for r in resultados)


def test_rag_degradacion_controlada_sin_api_key(settings_prueba):
    rag = IndiceConocimiento(
        conocimiento_dir=settings_prueba.conocimiento_dir,
        indice_path=settings_prueba.indice_rag_path,
        embedder=None,
    )
    resultados = rag.buscar("¿Puedo pedir pizza mitad y mitad?", top_k=2)
    assert len(resultados) >= 1
    assert any("mitad" in r["texto"].lower() for r in resultados)
