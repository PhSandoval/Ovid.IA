import logging
from typing import List
import requests
from app.config import settings

logger = logging.getLogger(__name__)


def _validar_dimensao(vetor: List[float]) -> List[float]:
    if not vetor:
        raise ValueError("O servidor Ollama retornou um embedding vazio.")
    if len(vetor) != settings.EMBEDDING_DIM:
        logger.warning(
            "Dimensão de embedding recebida (%s) difere de EMBEDDING_DIM (%s) para o modelo %s.",
            len(vetor),
            settings.EMBEDDING_DIM,
            settings.OLLAMA_EMBEDDING_MODEL,
        )
    return [float(x) for x in vetor]


def _gerar_embedding_legado(texto: str) -> List[float]:
    url = f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/embeddings"
    payload = {"model": settings.OLLAMA_EMBEDDING_MODEL, "prompt": texto}
    resp = requests.post(url, json=payload, timeout=settings.OLLAMA_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    return _validar_dimensao(data.get("embedding", []))


def gerar_embedding(texto: str) -> List[float]:
    """Gera embedding localmente via Ollama (/api/embed com fallback para /api/embeddings)."""
    if not texto or not texto.strip():
        raise ValueError("Texto vazio não pode ser vetorizado.")

    base_url = settings.OLLAMA_BASE_URL.rstrip("/")
    embed_url = f"{base_url}/api/embed"
    payload = {"model": settings.OLLAMA_EMBEDDING_MODEL, "input": texto}

    resp = requests.post(embed_url, json=payload, timeout=settings.OLLAMA_TIMEOUT)
    if resp.status_code == 404:
        return _gerar_embedding_legado(texto)

    resp.raise_for_status()
    data = resp.json()
    embeddings = data.get("embeddings") or []
    if not embeddings:
        raise ValueError("Resposta de /api/embed não contém 'embeddings'.")
    return _validar_dimensao(embeddings[0])


def gerar_embeddings_em_lote(textos: List[str], batch_size: int = 32) -> List[List[float]]:
    """Processa uma lista de textos em lotes usando a API local do Ollama."""
    if not textos:
        return []

    base_url = settings.OLLAMA_BASE_URL.rstrip("/")
    embed_url = f"{base_url}/api/embed"
    todos_vetores: List[List[float]] = []

    for i in range(0, len(textos), batch_size):
        lote = textos[i : i + batch_size]
        payload = {"model": settings.OLLAMA_EMBEDDING_MODEL, "input": lote}
        resp = requests.post(embed_url, json=payload, timeout=settings.OLLAMA_TIMEOUT)
        if resp.status_code == 404:
            for item in lote:
                todos_vetores.append(_gerar_embedding_legado(item))
            continue

        resp.raise_for_status()
        data = resp.json()
        embeddings = data.get("embeddings") or []
        if len(embeddings) != len(lote):
            raise ValueError(
                f"Quantidade de embeddings ({len(embeddings)}) difere do lote enviado ({len(lote)})."
            )
        for vec in embeddings:
            todos_vetores.append(_validar_dimensao(vec))

    return todos_vetores
