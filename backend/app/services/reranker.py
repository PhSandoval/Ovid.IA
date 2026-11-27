import logging
import re
import threading
import unicodedata
from typing import Any, Dict, List

from app.config import settings

logger = logging.getLogger(__name__)

_reranker_lock = threading.Lock()
_cross_encoder = None

REGEX_ANCORAS_LEGAIS = re.compile(
    r"\b(?:art\.?\s*\d+|s[úu]mula\s*\d+|lei\s*n?º?\s*[\d\.]+/\d+|cpc|cdc|clt|lgpd|stj|stf|tjsp)\b",
    re.IGNORECASE,
)


def _normalizar(texto: str) -> str:
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(c)
    )
    return re.sub(r"\s+", " ", sem_acento.lower()).strip()


def _obter_cross_encoder():
    global _cross_encoder
    if _cross_encoder is None:
        with _reranker_lock:
            if _cross_encoder is None:
                from sentence_transformers import CrossEncoder

                _cross_encoder = CrossEncoder(settings.RERANKER_MODEL)
    return _cross_encoder


def _score_hybrid_lexical(query: str, doc: Dict[str, Any]) -> float:
    q_norm = _normalizar(query)
    d_norm = _normalizar(doc.get("texto_recuperado", ""))

    # Score base vindo da distância cosseno (menor distância = melhor) e RRF
    dist = float(doc.get("score", 1.0))
    sim_base = max(0.0, 1.0 - min(dist, 2.0) / 2.0)
    rrf_base = float(doc.get("score_rrf", 0.0)) * 10.0

    # Cobertura de tokens significativos
    tokens_q = [t for t in re.findall(r"[a-z0-9]{3,}", q_norm)]
    if tokens_q:
        tokens_d = set(re.findall(r"[a-z0-9]{3,}", d_norm))
        cobertura = sum(1 for t in tokens_q if t in tokens_d) / len(tokens_q)
    else:
        cobertura = 0.0

    # Bônus forte para âncoras jurídicas exatas (Súmula 385, Art. 224, etc.)
    ancoras_q = [_normalizar(a) for a in REGEX_ANCORAS_LEGAIS.findall(query)]
    bonus_ancora = 0.0
    if ancoras_q:
        matches_ancora = sum(1 for a in ancoras_q if a in d_norm)
        bonus_ancora = 0.45 * (matches_ancora / len(ancoras_q))

    bonus_frase = 0.25 if (len(q_norm) >= 8 and q_norm in d_norm) else 0.0
    return sim_base + rrf_base + (0.35 * cobertura) + bonus_ancora + bonus_frase


def reranquear_resultados(
    query: str,
    candidatos: List[Dict[str, Any]],
    limite: int = 3,
) -> List[Dict[str, Any]]:
    """
    Reordena candidatos recuperados do pgvector para maximizar precisão jurídica no topo (Precision@K).
    Suporta modo 'hybrid_lexical' (zero latência/offline) e 'cross_encoder' (com fallback automático).
    """
    if not candidatos:
        return []
    if not settings.RERANKER_ENABLED:
        return candidatos[:limite]

    if settings.RERANKER_MODE == "cross_encoder":
        try:
            model = _obter_cross_encoder()
            pares = [(query, c.get("texto_recuperado", "")) for c in candidatos]
            scores = model.predict(pares)
            enriquecidos = []
            for item, sc in zip(candidatos, scores):
                copia = dict(item)
                copia["score_rerank"] = float(sc)
                enriquecidos.append(copia)
            enriquecidos.sort(key=lambda x: x["score_rerank"], reverse=True)
            return enriquecidos[:limite]
        except Exception as exc:
            logger.warning("CrossEncoder indisponível (%s); usando fallback hybrid_lexical.", exc)

    enriquecidos = []
    for item in candidatos:
        copia = dict(item)
        copia["score_rerank"] = round(_score_hybrid_lexical(query, item), 6)
        enriquecidos.append(copia)

    enriquecidos.sort(key=lambda x: x["score_rerank"], reverse=True)
    return enriquecidos[:limite]
