from datetime import datetime, timedelta, timezone
import logging
import threading
from typing import Any, Dict, Optional
import uuid

import bcrypt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt

from app.config import settings
from app.services.vector_db import get_db_connection

logger = logging.getLogger(__name__)
security = HTTPBearer(auto_error=False)

_mem_lock = threading.Lock()
_MEM_USERS: Dict[str, Dict[str, Any]] = {}


def hash_senha(senha: str) -> str:
    """Gera hash seguro com bcrypt."""
    return bcrypt.hashpw(senha.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verificar_senha(senha: str, senha_hash: str) -> bool:
    """Valida senha em texto plano contra hash bcrypt."""
    try:
        return bcrypt.checkpw(senha.encode("utf-8"), senha_hash.encode("utf-8"))
    except Exception:
        return False


def _garantir_admin_memoria() -> None:
    email_admin = settings.ADMIN_INITIAL_EMAIL.lower().strip()
    with _mem_lock:
        if not _MEM_USERS:
            _MEM_USERS[email_admin] = {
                "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"user://{email_admin}")),
                "email": email_admin,
                "nome": "Administrador Ovid.IA",
                "senha_hash": hash_senha(settings.ADMIN_INITIAL_PASSWORD),
                "perfil": "admin",
                "ativo": True,
                "criado_em": datetime.now(timezone.utc).isoformat(),
            }


def inicializar_tabelas_auth() -> None:
    """Cria tabela usuarios no PostgreSQL e semeia o administrador inicial se vazia."""
    _garantir_admin_memoria()
    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS usuarios (
                        id UUID PRIMARY KEY,
                        email TEXT UNIQUE NOT NULL,
                        nome TEXT NOT NULL,
                        senha_hash TEXT NOT NULL,
                        perfil TEXT NOT NULL DEFAULT 'advogado',
                        ativo BOOLEAN NOT NULL DEFAULT TRUE,
                        criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    """
                )
                cur.execute("SELECT COUNT(*) FROM usuarios;")
                total = cur.fetchone()[0]
                if total == 0:
                    email_admin = settings.ADMIN_INITIAL_EMAIL.lower().strip()
                    admin_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"user://{email_admin}"))
                    cur.execute(
                        """
                        INSERT INTO usuarios (id, email, nome, senha_hash, perfil, ativo)
                        VALUES (%s, %s, %s, %s, 'admin', TRUE)
                        ON CONFLICT (email) DO NOTHING;
                        """,
                        (
                            admin_id,
                            email_admin,
                            "Administrador Ovid.IA",
                            hash_senha(settings.ADMIN_INITIAL_PASSWORD),
                        ),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cur.close()
    except Exception as exc:
        logger.warning("Auth operando com fallback em memória (PostgreSQL indisponível): %s", exc)


def obter_usuario_por_email(email: str) -> Optional[Dict[str, Any]]:
    email_norm = (email or "").lower().strip()
    if not email_norm:
        return None
    _garantir_admin_memoria()

    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT id::text, email, nome, senha_hash, perfil, ativo, criado_em::text
                    FROM usuarios
                    WHERE email = %s
                    LIMIT 1;
                    """,
                    (email_norm,),
                )
                row = cur.fetchone()
                if row:
                    return {
                        "id": row[0],
                        "email": row[1],
                        "nome": row[2],
                        "senha_hash": row[3],
                        "perfil": row[4],
                        "ativo": bool(row[5]),
                        "criado_em": row[6],
                    }
            finally:
                cur.close()
    except Exception:
        pass

    with _mem_lock:
        return _MEM_USERS.get(email_norm)


def criar_usuario(
    email: str,
    nome: str,
    senha: str,
    perfil: str = "advogado",
) -> Dict[str, Any]:
    email_norm = email.lower().strip()
    if perfil not in {"admin", "advogado", "auditor"}:
        raise ValueError("Perfil inválido. Use 'admin', 'advogado' ou 'auditor'.")

    _garantir_admin_memoria()
    if obter_usuario_por_email(email_norm) is not None:
        raise ValueError(f"Usuário '{email_norm}' já cadastrado.")

    user_id = str(uuid.uuid4())
    senha_hash = hash_senha(senha)
    registro = {
        "id": user_id,
        "email": email_norm,
        "nome": nome.strip(),
        "senha_hash": senha_hash,
        "perfil": perfil,
        "ativo": True,
        "criado_em": datetime.now(timezone.utc).isoformat(),
    }

    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    INSERT INTO usuarios (id, email, nome, senha_hash, perfil, ativo)
                    VALUES (%s, %s, %s, %s, %s, TRUE);
                    """,
                    (user_id, email_norm, nome.strip(), senha_hash, perfil),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cur.close()
    except Exception as exc:
        logger.warning("Salvando usuário em memória (PostgreSQL indisponível): %s", exc)

    with _mem_lock:
        _MEM_USERS[email_norm] = registro

    return {k: v for k, v in registro.items() if k != "senha_hash"}


def autenticar_usuario(email: str, senha: str) -> Optional[Dict[str, Any]]:
    user = obter_usuario_por_email(email)
    if not user or not user.get("ativo", True):
        return None
    if not verificar_senha(senha, user["senha_hash"]):
        return None
    return {k: v for k, v in user.items() if k != "senha_hash"}


def criar_token_acesso(usuario: Dict[str, Any]) -> str:
    agora = datetime.now(timezone.utc)
    expira = agora + timedelta(minutes=settings.JWT_EXPIRE_MINUTES)
    payload = {
        "sub": usuario["email"],
        "nome": usuario.get("nome", ""),
        "perfil": usuario.get("perfil", "advogado"),
        "iat": agora,
        "exp": expira,
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decodificar_token(token: str) -> Dict[str, Any]:
    return jwt.decode(
        token,
        settings.JWT_SECRET_KEY,
        algorithms=[settings.JWT_ALGORITHM],
    )


def obter_usuario_atual(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> Dict[str, Any]:
    """
    Dependência FastAPI:
    - Se AUTH_ENABLED=True, exige Bearer JWT válido (HTTP 401 caso ausente/inválido).
    - Se AUTH_ENABLED=False, valida token se enviado ou retorna operador local padrão.
    """
    if credentials and credentials.credentials:
        try:
            payload = decodificar_token(credentials.credentials)
            return {
                "email": payload.get("sub", "desconhecido"),
                "nome": payload.get("nome", ""),
                "perfil": payload.get("perfil", "advogado"),
            }
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Token inválido ou expirado: {exc}",
                headers={"WWW-Authenticate": "Bearer"},
            )

    if settings.AUTH_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticação obrigatória. Faça login em /auth/login.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return {
        "email": settings.ADMIN_INITIAL_EMAIL,
        "nome": "Operador Local (Dev)",
        "perfil": "admin",
    }


def exigir_admin(usuario: Dict[str, Any] = Depends(obter_usuario_atual)) -> Dict[str, Any]:
    """Dependência FastAPI que restringe a rota ao perfil 'admin'."""
    if usuario.get("perfil") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso restrito a administradores.",
        )
    return usuario
