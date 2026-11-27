from contextlib import contextmanager
import logging
import threading
from typing import Any, Dict, Generator, List, Optional
import uuid

from pgvector.psycopg2 import register_vector
import psycopg2
from psycopg2.extras import Json, execute_values
from psycopg2.pool import ThreadedConnectionPool

from app.config import settings
from app.services.embeddings import gerar_embedding
from app.services.reranker import reranquear_resultados

logger = logging.getLogger(__name__)

_pool_lock = threading.Lock()
_connection_pool: Optional[ThreadedConnectionPool] = None


def get_pool() -> ThreadedConnectionPool:
    """Retorna (ou inicializa de forma thread-safe) o pool de conexões PostgreSQL."""
    global _connection_pool
    if _connection_pool is None:
        with _pool_lock:
            if _connection_pool is None:
                _connection_pool = ThreadedConnectionPool(
                    minconn=settings.PG_POOL_MIN,
                    maxconn=settings.PG_POOL_MAX,
                    dbname=settings.POSTGRES_DB,
                    user=settings.POSTGRES_USER,
                    password=settings.POSTGRES_PASSWORD,
                    host=settings.POSTGRES_HOST,
                    port=settings.POSTGRES_PORT,
                )
    return _connection_pool


def close_pool() -> None:
    """Fecha todas as conexões do pool (chamado no shutdown da aplicação)."""
    global _connection_pool
    with _pool_lock:
        if _connection_pool is not None:
            _connection_pool.closeall()
            _connection_pool = None


def get_connection() -> psycopg2.extensions.connection:
    """Obtém uma conexão direta do PostgreSQL (útil para scripts isolados)."""
    return psycopg2.connect(
        dbname=settings.POSTGRES_DB,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
    )


@contextmanager
def get_db_connection(
    register_pgvector: bool = True,
) -> Generator[psycopg2.extensions.connection, None, None]:
    """Context manager que empresta uma conexão do pool e devolve ao final."""
    pool = get_pool()
    conn = pool.getconn()
    try:
        if register_pgvector:
            register_vector(conn)
        yield conn
    finally:
        pool.putconn(conn)


def inicializar_banco() -> None:
    """Cria a extensão pgvector, tabela jurisprudencia e índices (HNSW, GIN, FTS)."""
    dim = settings.EMBEDDING_DIM
    with get_db_connection(register_pgvector=False) as conn:
        cur = conn.cursor()
        try:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS jurisprudencia (
                    id UUID PRIMARY KEY,
                    texto TEXT NOT NULL,
                    metadados JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                    vetor VECTOR({dim}),
                    texto_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('portuguese', texto)) STORED
                );
                """
            )
            cur.execute(
                """
                ALTER TABLE jurisprudencia
                ADD COLUMN IF NOT EXISTS texto_tsv TSVECTOR
                GENERATED ALWAYS AS (to_tsvector('portuguese', texto)) STORED;
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_jurisprudencia_metadados_gin
                ON jurisprudencia USING gin (metadados);
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_jurisprudencia_onedrive_item_id
                ON jurisprudencia ((metadados->>'onedrive_item_id'));
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_jurisprudencia_tsv_gin
                ON jurisprudencia USING gin (texto_tsv);
                """
            )
            conn.commit()

            try:
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_jurisprudencia_vetor_hnsw
                    ON jurisprudencia USING hnsw (vetor vector_cosine_ops);
                    """
                )
                conn.commit()
            except Exception as idx_err:
                conn.rollback()
                logger.warning(
                    "Índice HNSW não criado (se a tabela antiga tinha VECTOR sem dimensão fixa, "
                    "execute ALTER TABLE jurisprudencia ALTER COLUMN vetor TYPE vector(%s)): %s",
                    dim,
                    idx_err,
                )
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def verificar_saude_banco() -> bool:
    """Executa um SELECT 1 no PostgreSQL para verificar conectividade."""
    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1;")
            cur.fetchone()
            cur.close()
        return True
    except Exception as exc:
        logger.warning("Falha na verificação de saúde do PostgreSQL: %s", exc)
        return False


def arquivo_ja_processado(onedrive_item_id: str) -> bool:
    """Verifica se o onedrive_item_id já foi indexado na coluna metadados JSONB."""
    with get_db_connection(register_pgvector=False) as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT 1 FROM jurisprudencia
                WHERE metadados->>'onedrive_item_id' = %s
                LIMIT 1;
                """,
                (onedrive_item_id,),
            )
            return cur.fetchone() is not None
        finally:
            cur.close()


def adicionar_documento(
    texto: str,
    metadados: Optional[Dict[str, Any]] = None,
    id_doc: Optional[str] = None,
    vetor: Optional[List[float]] = None,
) -> str:
    """Gera o embedding (se não fornecido) e salva um documento no PostgreSQL (pgvector)."""
    doc_id = id_doc or str(uuid.uuid4())
    vetor_final = vetor if vetor is not None else gerar_embedding(texto)

    with get_db_connection(register_pgvector=True) as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO jurisprudencia (id, texto, metadados, vetor)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING;
                """,
                (doc_id, texto, Json(metadados or {}), vetor_final),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()

    return doc_id


def adicionar_documentos_em_lote(documentos: List[Dict[str, Any]]) -> int:
    """Insere documentos em lote via execute_values para alta performance no ETL."""
    if not documentos:
        return 0

    registros = [
        (
            doc.get("id") or str(uuid.uuid4()),
            doc["texto"],
            Json(doc.get("metadados") or {}),
            doc["vetor"],
        )
        for doc in documentos
    ]

    with get_db_connection(register_pgvector=True) as conn:
        cur = conn.cursor()
        try:
            execute_values(
                cur,
                """
                INSERT INTO jurisprudencia (id, texto, metadados, vetor)
                VALUES %s
                ON CONFLICT (id) DO NOTHING;
                """,
                registros,
                template="(%s, %s, %s, %s)",
            )
            inseridos = cur.rowcount if cur.rowcount >= 0 else len(registros)
            conn.commit()
            return inseridos
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def buscar_similaridade(
    query: str,
    limite: int = 3,
    filtros_metadados: Optional[Dict[str, Any]] = None,
    hibrida: bool = True,
    usar_reranker: bool = True,
) -> List[Dict[str, Any]]:
    """
    Busca documentos semelhantes no pgvector com pré-filtro opcional de metadados JSONB,
    fusão híbrida RRF (cosseno <=> + FTS) e reranking opcional no topo.
    """
    vetor_query = gerar_embedding(query)
    limite_busca = max(limite * 4, 12) if (usar_reranker and settings.RERANKER_ENABLED) else limite
    candidatos = max(limite_busca * 2, 20)
    filtro_json = Json(filtros_metadados) if filtros_metadados else None

    with get_db_connection(register_pgvector=True) as conn:
        cur = conn.cursor()
        try:
            where_meta = "WHERE metadados @> %s::jsonb" if filtro_json is not None else ""
            and_meta = "AND metadados @> %s::jsonb" if filtro_json is not None else ""

            if hibrida:
                sql = f"""
                WITH sem AS (
                    SELECT
                        id,
                        (vetor <=> %s::vector) AS dist,
                        ROW_NUMBER() OVER (ORDER BY vetor <=> %s::vector ASC) AS rnk
                    FROM jurisprudencia
                    {where_meta}
                    ORDER BY vetor <=> %s::vector ASC
                    LIMIT %s
                ),
                fts AS (
                    SELECT
                        id,
                        ROW_NUMBER() OVER (
                            ORDER BY ts_rank(texto_tsv, plainto_tsquery('portuguese', %s)) DESC
                        ) AS rnk
                    FROM jurisprudencia
                    WHERE texto_tsv @@ plainto_tsquery('portuguese', %s)
                    {and_meta}
                    LIMIT %s
                ),
                rrf AS (
                    SELECT id, 1.0 / (60 + rnk) AS score_rrf FROM sem
                    UNION ALL
                    SELECT id, 1.0 / (60 + rnk) AS score_rrf FROM fts
                ),
                agregado AS (
                    SELECT id, SUM(score_rrf) AS score_rrf
                    FROM rrf
                    GROUP BY id
                )
                SELECT
                    j.id::text,
                    j.texto,
                    j.metadados,
                    (j.vetor <=> %s::vector) AS score,
                    a.score_rrf
                FROM agregado a
                JOIN jurisprudencia j ON j.id = a.id
                ORDER BY a.score_rrf DESC, score ASC
                LIMIT %s;
                """
                params: List[Any] = [vetor_query, vetor_query]
                if filtro_json is not None:
                    params.append(filtro_json)
                params.extend([vetor_query, candidatos, query, query])
                if filtro_json is not None:
                    params.append(filtro_json)
                params.extend([candidatos, vetor_query, limite_busca])
            else:
                sql = f"""
                SELECT
                    id::text,
                    texto,
                    metadados,
                    (vetor <=> %s::vector) AS score,
                    0.0 AS score_rrf
                FROM jurisprudencia
                {where_meta}
                ORDER BY score ASC
                LIMIT %s;
                """
                params = [vetor_query]
                if filtro_json is not None:
                    params.append(filtro_json)
                params.append(limite_busca)

            cur.execute(sql, tuple(params))
            resultados = cur.fetchall()

            docs = [
                {
                    "id": row[0],
                    "texto_recuperado": row[1],
                    "metadados": row[2] if row[2] else {},
                    "score": float(row[3]),
                    "score_rrf": float(row[4]),
                }
                for row in resultados
            ]
            if usar_reranker and settings.RERANKER_ENABLED:
                return reranquear_resultados(query, docs, limite=limite)
            return docs[:limite]
        finally:
            cur.close()
