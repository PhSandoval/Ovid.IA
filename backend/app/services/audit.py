from collections import deque
from datetime import datetime, timezone
import logging
import threading
from typing import Any, Deque, Dict, List, Optional
import uuid

from psycopg2.extras import Json

from app.services.vector_db import get_db_connection

logger = logging.getLogger(__name__)

_audit_lock = threading.Lock()
_MEM_AUDIT_LOGS: Deque[Dict[str, Any]] = deque(maxlen=500)


def inicializar_tabela_auditoria() -> None:
    """Cria a tabela audit_logs no PostgreSQL para trilha de conformidade LGPD."""
    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS audit_logs (
                        id UUID PRIMARY KEY,
                        criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        usuario_email TEXT NOT NULL,
                        perfil TEXT NOT NULL,
                        modulo TEXT NOT NULL,
                        acao TEXT NOT NULL,
                        recurso TEXT,
                        status TEXT NOT NULL DEFAULT 'sucesso',
                        duracao_ms INTEGER NOT NULL DEFAULT 0,
                        detalhes JSONB NOT NULL DEFAULT '{}'::jsonb
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_audit_logs_criado_em
                    ON audit_logs (criado_em DESC);
                    """
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cur.close()
    except Exception as exc:
        logger.warning("Auditoria operando com fallback em memória (PostgreSQL indisponível): %s", exc)


def registrar_auditoria(
    usuario_email: str,
    perfil: str,
    modulo: str,
    acao: str,
    recurso: Optional[str] = None,
    status: str = "sucesso",
    duracao_ms: int = 0,
    detalhes: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Registra evento de auditoria de forma resiliente (nunca falha o fluxo principal)."""
    log_id = str(uuid.uuid4())
    registro = {
        "id": log_id,
        "criado_em": datetime.now(timezone.utc).isoformat(),
        "usuario_email": usuario_email or "anonimo",
        "perfil": perfil or "advogado",
        "modulo": modulo,
        "acao": acao,
        "recurso": recurso,
        "status": status,
        "duracao_ms": int(duracao_ms),
        "detalhes": detalhes or {},
    }

    with _audit_lock:
        _MEM_AUDIT_LOGS.appendleft(registro)

    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    INSERT INTO audit_logs
                        (id, usuario_email, perfil, modulo, acao, recurso, status, duracao_ms, detalhes)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        log_id,
                        registro["usuario_email"],
                        registro["perfil"],
                        modulo,
                        acao,
                        recurso,
                        status,
                        int(duracao_ms),
                        Json(detalhes or {}),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
            finally:
                cur.close()
    except Exception:
        pass

    return log_id


def listar_auditoria(
    limite: int = 50,
    usuario_email: Optional[str] = None,
    modulo: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Lista os registros mais recentes da trilha de auditoria."""
    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                filtros = []
                params: List[Any] = []
                if usuario_email:
                    filtros.append("usuario_email = %s")
                    params.append(usuario_email)
                if modulo:
                    filtros.append("modulo = %s")
                    params.append(modulo)

                where_sql = ("WHERE " + " AND ".join(filtros)) if filtros else ""
                params.append(limite)
                cur.execute(
                    f"""
                    SELECT id::text, criado_em::text, usuario_email, perfil, modulo, acao,
                           recurso, status, duracao_ms, detalhes
                    FROM audit_logs
                    {where_sql}
                    ORDER BY criado_em DESC
                    LIMIT %s;
                    """,
                    tuple(params),
                )
                rows = cur.fetchall()
                return [
                    {
                        "id": r[0],
                        "criado_em": r[1],
                        "usuario_email": r[2],
                        "perfil": r[3],
                        "modulo": r[4],
                        "acao": r[5],
                        "recurso": r[6],
                        "status": r[7],
                        "duracao_ms": r[8],
                        "detalhes": r[9] or {},
                    }
                    for r in rows
                ]
            finally:
                cur.close()
    except Exception:
        with _audit_lock:
            itens = list(_MEM_AUDIT_LOGS)
        if usuario_email:
            itens = [i for i in itens if i["usuario_email"] == usuario_email]
        if modulo:
            itens = [i for i in itens if i["modulo"] == modulo]
        return itens[:limite]
