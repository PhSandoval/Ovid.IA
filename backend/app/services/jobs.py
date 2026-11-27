from datetime import datetime, timezone
import logging
import threading
from typing import Any, Dict, List, Optional
import uuid

from psycopg2.extras import Json

from app.services.vector_db import get_db_connection

logger = logging.getLogger(__name__)

_jobs_lock = threading.Lock()
_MEM_JOBS: Dict[str, Dict[str, Any]] = {}


def inicializar_tabela_jobs() -> None:
    """Cria a tabela jobs_processamento no PostgreSQL para fila assíncrona e histórico."""
    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS jobs_processamento (
                        id UUID PRIMARY KEY,
                        tipo TEXT NOT NULL,
                        usuario_email TEXT NOT NULL,
                        nome_arquivo TEXT,
                        status TEXT NOT NULL DEFAULT 'pendente',
                        progresso INTEGER NOT NULL DEFAULT 0,
                        etapa_atual TEXT NOT NULL DEFAULT 'Na fila',
                        resultado JSONB,
                        erro TEXT,
                        criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_jobs_criado_em
                    ON jobs_processamento (criado_em DESC);
                    """
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cur.close()
    except Exception as exc:
        logger.warning("Fila de jobs operando com fallback em memória (PostgreSQL indisponível): %s", exc)


def criar_job(
    tipo: str,
    usuario_email: str,
    nome_arquivo: Optional[str] = None,
) -> Dict[str, Any]:
    job_id = str(uuid.uuid4())
    agora = datetime.now(timezone.utc).isoformat()
    job = {
        "id": job_id,
        "tipo": tipo,
        "usuario_email": usuario_email,
        "nome_arquivo": nome_arquivo,
        "status": "pendente",
        "progresso": 0,
        "etapa_atual": "Na fila",
        "resultado": None,
        "erro": None,
        "criado_em": agora,
        "atualizado_em": agora,
    }

    with _jobs_lock:
        _MEM_JOBS[job_id] = dict(job)

    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    INSERT INTO jobs_processamento (id, tipo, usuario_email, nome_arquivo, status, progresso, etapa_atual)
                    VALUES (%s, %s, %s, %s, 'pendente', 0, 'Na fila');
                    """,
                    (job_id, tipo, usuario_email, nome_arquivo),
                )
                conn.commit()
            except Exception:
                conn.rollback()
            finally:
                cur.close()
    except Exception:
        pass

    return job


def atualizar_job(
    job_id: str,
    status: Optional[str] = None,
    progresso: Optional[int] = None,
    etapa_atual: Optional[str] = None,
    resultado: Optional[Dict[str, Any]] = None,
    erro: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    agora = datetime.now(timezone.utc).isoformat()

    with _jobs_lock:
        atual = _MEM_JOBS.get(job_id)
        if atual is not None:
            if status is not None:
                atual["status"] = status
            if progresso is not None:
                atual["progresso"] = max(0, min(100, int(progresso)))
            if etapa_atual is not None:
                atual["etapa_atual"] = etapa_atual
            if resultado is not None:
                atual["resultado"] = resultado
            if erro is not None:
                atual["erro"] = erro
            atual["atualizado_em"] = agora

    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                sets = ["atualizado_em = NOW()"]
                params: List[Any] = []
                if status is not None:
                    sets.append("status = %s")
                    params.append(status)
                if progresso is not None:
                    sets.append("progresso = %s")
                    params.append(max(0, min(100, int(progresso))))
                if etapa_atual is not None:
                    sets.append("etapa_atual = %s")
                    params.append(etapa_atual)
                if resultado is not None:
                    sets.append("resultado = %s")
                    params.append(Json(resultado))
                if erro is not None:
                    sets.append("erro = %s")
                    params.append(erro)

                params.append(job_id)
                cur.execute(
                    f"UPDATE jobs_processamento SET {', '.join(sets)} WHERE id = %s;",
                    tuple(params),
                )
                conn.commit()
            except Exception:
                conn.rollback()
            finally:
                cur.close()
    except Exception:
        pass

    return obter_job(job_id)


def obter_job(job_id: str) -> Optional[Dict[str, Any]]:
    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT id::text, tipo, usuario_email, nome_arquivo, status, progresso,
                           etapa_atual, resultado, erro, criado_em::text, atualizado_em::text
                    FROM jobs_processamento
                    WHERE id = %s
                    LIMIT 1;
                    """,
                    (job_id,),
                )
                r = cur.fetchone()
                if r:
                    return {
                        "id": r[0],
                        "tipo": r[1],
                        "usuario_email": r[2],
                        "nome_arquivo": r[3],
                        "status": r[4],
                        "progresso": r[5],
                        "etapa_atual": r[6],
                        "resultado": r[7],
                        "erro": r[8],
                        "criado_em": r[9],
                        "atualizado_em": r[10],
                    }
            finally:
                cur.close()
    except Exception:
        pass

    with _jobs_lock:
        job = _MEM_JOBS.get(job_id)
        return dict(job) if job else None


def listar_jobs(limite: int = 30, usuario_email: Optional[str] = None) -> List[Dict[str, Any]]:
    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                if usuario_email:
                    cur.execute(
                        """
                        SELECT id::text, tipo, usuario_email, nome_arquivo, status, progresso,
                               etapa_atual, resultado, erro, criado_em::text, atualizado_em::text
                        FROM jobs_processamento
                        WHERE usuario_email = %s
                        ORDER BY criado_em DESC
                        LIMIT %s;
                        """,
                        (usuario_email, limite),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id::text, tipo, usuario_email, nome_arquivo, status, progresso,
                               etapa_atual, resultado, erro, criado_em::text, atualizado_em::text
                        FROM jobs_processamento
                        ORDER BY criado_em DESC
                        LIMIT %s;
                        """,
                        (limite,),
                    )
                rows = cur.fetchall()
                return [
                    {
                        "id": r[0],
                        "tipo": r[1],
                        "usuario_email": r[2],
                        "nome_arquivo": r[3],
                        "status": r[4],
                        "progresso": r[5],
                        "etapa_atual": r[6],
                        "resultado": r[7],
                        "erro": r[8],
                        "criado_em": r[9],
                        "atualizado_em": r[10],
                    }
                    for r in rows
                ]
            finally:
                cur.close()
    except Exception:
        with _jobs_lock:
            itens = list(_MEM_JOBS.values())
        if usuario_email:
            itens = [j for j in itens if j["usuario_email"] == usuario_email]
        itens.sort(key=lambda x: x["criado_em"], reverse=True)
        return itens[:limite]
