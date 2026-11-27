from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT_DIR / ".env"


class Settings(BaseSettings):
    """Configurações centralizadas do Ovid.IA carregadas do .env e variáveis de ambiente."""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # PostgreSQL + pgvector
    POSTGRES_USER: str = "ovidia_user"
    POSTGRES_PASSWORD: str = "ovidia_password"
    POSTGRES_DB: str = "ovidia_db"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    PG_POOL_MIN: int = 1
    PG_POOL_MAX: int = 10

    # Ollama (Air-Gap Local Inference & Embeddings)
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_CHAT_MODEL: str = "hermes3:8b"
    OLLAMA_RAG_MODEL: str = "qwen2.5:3b"
    OLLAMA_JUDGE_MODEL: str = "hermes3:8b"
    OLLAMA_EMBEDDING_MODEL: str = "nomic-embed-text"
    EMBEDDING_DIM: int = 768
    OLLAMA_TIMEOUT: int = 120
    OLLAMA_NUM_CTX: int = 8192

    # Estratégia de Qualidade & Chunking para Documentos Extensos
    AUDITORIA_CHUNK_SIZE: int = 4000
    AUDITORIA_CHUNK_OVERLAP: int = 400
    GRAMATICA_CHUNK_SIZE: int = 3500
    GRAMATICA_CHUNK_OVERLAP: int = 350
    PADRAO_OURO_MAX_PAGES: int = 20
    PADRAO_OURO_MAX_CHARS: int = 16000
    MAX_CONCORRENCIA_LLM: int = 1

    # Microsoft OneDrive / Graph API
    ONEDRIVE_TENANT_ID: Optional[str] = None
    ONEDRIVE_CLIENT_ID: Optional[str] = None
    ONEDRIVE_CLIENT_SECRET: Optional[str] = None
    ONEDRIVE_USER_ID: Optional[str] = None
    ONEDRIVE_DRIVE_ID: Optional[str] = None
    ONEDRIVE_FOLDER_ID: str = "root"

    # Datajud (CNJ)
    DATAJUD_API_KEY: str = "cDZHYzlZa0JadVREZDJCendQbXY6SkJlTzNjLV9TRENyQk1RdnFKZGRQdw=="
    DATAJUD_BASE_URL: str = "https://api-publica.datajud.cnj.jus.br"

    # APIs Externas e Aplicação
    ESCAVADOR_API_KEY: Optional[str] = None
    HF_TOKEN: Optional[str] = None
    API_URL: str = "http://127.0.0.1:8000"
    CORS_ORIGINS: str = "*"
    QA_MAX_RETRIES: int = 3


settings = Settings()
