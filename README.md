# Ovid.IA - Copiloto Jurídico Air-Gap (Enterprise Edition) ⚖️🤖

O Ovid.IA é um assistente jurídico (LegalTech) focado em **Sigilo Absoluto e Privacidade de Dados (LGPD)**. Através de uma arquitetura estrita de *Air-Gap Inference*, o sistema opera modelos fundacionais (LLMs) totalmente locais (sem nuvem pública), garantindo que dados corporativos, contratos e peças processuais sensíveis jamais sejam enviados a provedores terceiros como OpenAI, Anthropic ou Google.

O sistema integra-se nativamente ao ecossistema Microsoft 365, extraindo o acervo do escritório diretamente do **OneDrive Corporativo** para a Memória RAM, preservando o modelo operacional da firma sem comprometer a segurança.

---

## 🏛️ Visão Arquitetural

A infraestrutura é modular e conteinerizada (stateless), desenhada para rodar desde o *bare-metal* do escritório até instâncias isoladas em VPC na AWS.

### Tech Stack
- **Orquestração:** Docker Compose.
- **Armazenamento de Ficheiros:** Microsoft OneDrive via Graph API (`msal`). Zero persistência local (ETL In-Memory).
- **Banco de Dados (Vetor e Relacional):** PostgreSQL 16 com extensão `pgvector` (HNSW + busca híbrida RRF com Full-Text Search).
- **Backend (API Gateway):** FastAPI (Python) + `pydantic-settings`.
- **Frontend (Interface do Advogado):** Streamlit + exportação `.docx`.
- **Motor de IA (Air-Gap):** Ollama executando localmente modelos LLM (*Hermes 3*, *Qwen 2.5*) e de *Embeddings* (`nomic-embed-text`).

---

## 🏗️ Diagrama de Arquitetura (Mermaid)

```mermaid
graph TD
    %% Estilos
    classDef frontend fill:#4CAF50,stroke:#388E3C,stroke-width:2px,color:white;
    classDef backend fill:#2196F3,stroke:#1976D2,stroke-width:2px,color:white;
    classDef ia fill:#9C27B0,stroke:#7B1FA2,stroke-width:2px,color:white;
    classDef db fill:#FF9800,stroke:#F57C00,stroke-width:2px,color:white;
    classDef cloud fill:#0078D4,stroke:#005A9E,stroke-width:2px,color:white;

    Advogado((Usuário))

    subgraph "Camada de Apresentação"
        UI[Streamlit UI]
    end

    subgraph "Camada Lógica (Stateless)"
        API[FastAPI Gateway]
        ETL_Memory[Parser em Memória - BytesIO]
        QA_CircuitBreaker[QA LLM-as-a-Judge]
    end

    subgraph "Camada de Persistência Híbrida"
        PG[(PostgreSQL + pgvector)]
    end
    
    subgraph "M365 Corporativo"
        GraphAPI[Microsoft Graph API]:::cloud
        OneDrive[(OneDrive Cloud)]:::cloud
    end

    subgraph "IA Local (Air-Gap)"
        Ollama[Ollama - Embeddings & Inference]
    end

    Advogado -->|Busca Peça Padrão| UI
    UI -->|POST /pecas/padronizar| API
    
    API -->|1. Busca SQL/Vetor Híbrida| PG
    PG -.->|Retorna item_id| API
    
    API -->|2. MSAL Auth| GraphAPI
    GraphAPI -->|3. Download File Stream| OneDrive
    OneDrive -.->|4. PDF/DOCX In-Memory| ETL_Memory
    
    ETL_Memory -->|5. Padrão Ouro Completo| Ollama
    Ollama -.->|6. Peça Clonada/Rascunho| QA_CircuitBreaker
    
    QA_CircuitBreaker <-->|"7. Loop de Autocorreção (Max 3x)"| Ollama
    QA_CircuitBreaker -.->|8. Peça Validada| UI

    class UI frontend;
    class API,ETL_Memory,QA_CircuitBreaker backend;
    class Ollama ia;
    class PG db;
```

---

## 🧠 Fluxos de Engenharia Críticos

### 1. Ingestão e Vetorização Segura (In-Memory ETL)
Para garantir conformidade extrema, o Ovid.IA não salva documentos físicos (PDFs, DOCXs) no disco local.
O backend conecta-se à Graph API, lista pastas recursivamente com paginação e faz o download do arquivo diretamente para um `io.BytesIO` na Memória RAM. O texto é extraído, classificado e vetorizado pelo modelo local (`nomic-embed-text`). Em seguida, os *Embeddings* e *Metadados* (incluindo o `onedrive_item_id`) são gravados em lote no PostgreSQL, e o buffer é removido da RAM com `gc.collect()`.

### 2. Módulo de Padronização (RAG Small-to-Big)
Ao buscar jurisprudência interna ou pedir a redação de uma peça em `POST /pecas/padronizar`:
1. **Recuperação Híbrida (Small):** O sistema executa uma query híbrida no `pgvector` combinando filtro JSONB (`metadados @> ...`), distância de cosseno (`<=>`) com índice HNSW e Full-Text Search (`tsvector`) via Reciprocal Rank Fusion (RRF).
2. **Injeção de Padrão Ouro (Big):** Após encontrar o melhor precedente, utilizando o `onedrive_item_id`, o serviço baixa o documento integral em memória do OneDrive e o envia ao LLM local como Padrão Ouro estrutural.

### 3. Disjuntor de Qualidade (Quality Assurance Circuit Breaker)
Todo rascunho de peça gerado passa por um *Pipeline Determinístico e Semântico*:
- **Validações Hard:** Dígitos verificadores Mod-11 de CPF e CNPJ, formato CNJ, validade de datas e detecção de placeholders (`[INSERIR]`, `{{...}}`, `XXXX`, `TODO`).
- **Semântica (LLM-as-a-Judge):** Um agente auditor avalia coerência factual, estrutura e português jurídico.
Se houver reprovação, o disjuntor aciona até 3 tentativas de autocorreção antes de sinalizar revisão humana.

---

## 📁 Estrutura de Diretórios (Monorepo)

```text
Ovid.IA/
├── backend/
│   ├── app/
│   │   ├── config.py                     # Configurações centralizadas (pydantic-settings)
│   │   ├── main.py                       # FastAPI Router, Lifespan & Healthcheck
│   │   ├── schemas.py                    # Contratos Pydantic (API & QA)
│   │   └── services/
│   │       ├── classificador.py          # Classificação de categoria, tipo, CNJ e ano
│   │       ├── datajud.py                # Consulta oficial Datajud CNJ (todos os tribunais)
│   │       ├── embeddings.py             # Cliente local Ollama Embeddings
│   │       ├── onedrive_service.py       # Autenticação MSAL singleton e stream BytesIO
│   │       ├── padronizacao.py           # Orquestrador RAG Small-to-Big
│   │       ├── parser.py                 # Extração PDF/DOCX em RAM + chunking com overlap
│   │       ├── prazos.py                 # Motor CPC (dias úteis, feriados BR e recesso)
│   │       ├── qa_circuit_breaker.py     # Validador determinístico + LLM-as-a-Judge (3x)
│   │       └── vector_db.py              # Pool PostgreSQL + pgvector (HNSW + FTS RRF)
│   └── requirements.txt
├── etl/
│   ├── 01_gerar_inventario_acervo.py
│   ├── 02_injetar_acervo_banco_vetorial.py
│   ├── 03_ingestao_onedrive_pg.py
│   ├── etl_jurisprudencia.py
│   └── gerar_reserva_offline.py
├── frontend/
│   ├── app.py                            # UI em Streamlit
│   └── export_utils.py                   # Exportação .docx (Parecer, Intake e Peça)
├── tests/                                # Suíte de testes automatizados (pytest)
├── docker-compose.yml                    # Orquestração local do PostgreSQL + pgvector
├── .env.example                          # Modelo de variáveis de ambiente
└── .env                                  # Credenciais Secretas (Ignorado no Git)
```

---

## 🚀 Guia de Instalação e Execução

### 1. Pré-Requisitos
- **Docker** instalado e em execução.
- **Python 3.12+**.
- **Ollama** rodando localmente com os modelos necessários:
```bash
ollama pull hermes3:8b
ollama pull qwen2.5:3b
ollama pull nomic-embed-text
```
- Registro de Aplicação no **Entra ID (Azure)** com API Permissions do tipo *Application* em `Files.Read.All`.

### 2. Configurando as Variáveis de Ambiente
Copie `.env.example` para `.env` na raiz do projeto e preencha suas credenciais:

```bash
cp .env.example .env
```

Principais variáveis:
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT`
- `OLLAMA_BASE_URL`, `OLLAMA_CHAT_MODEL`, `OLLAMA_RAG_MODEL`, `OLLAMA_EMBEDDING_MODEL`, `EMBEDDING_DIM`
- `ONEDRIVE_TENANT_ID`, `ONEDRIVE_CLIENT_ID`, `ONEDRIVE_CLIENT_SECRET`, `ONEDRIVE_USER_ID` (ou `ONEDRIVE_DRIVE_ID`), `ONEDRIVE_FOLDER_ID`
- `DATAJUD_API_KEY`, `ESCAVADOR_API_KEY`

### 3. Subindo o Banco de Dados
Na raiz do projeto, instancie o PostgreSQL com extensão `pgvector`:
```bash
docker compose up -d
```

### 4. Inicializando os Serviços (Locais)
**Terminal 1 (Backend):**
```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --reload --port 8000
```

**Terminal 2 (Frontend):**
```bash
source backend/.venv/bin/activate
streamlit run frontend/app.py
```

### 5. Executando os Testes Automatizados
A suíte de testes valida prazos CPC, parser com overlap, Datajud, QA Disjuntor, OneDrive/Small-to-Big e endpoints da API de forma isolada (sem depender de Docker ou Ollama ativos):
```bash
backend/.venv/bin/python -m pytest -v
```

---

## ☁️ Transição para a Nuvem (Fase 3 - Scalability)
O Ovid.IA foi concebido seguindo os princípios do *12-Factor App*, facilitando o Lift-and-Shift para a Amazon Web Services (AWS):
- **FastAPI/Streamlit:** Hospedagem direta no *Amazon ECS* via instâncias *Fargate* ou *EC2*.
- **Postgres:** Migração *plug-and-play* para *Amazon RDS for PostgreSQL* (suporte nativo ao `pgvector`).
- **Ollama:** Substituição pelo framework corporativo `vLLM` orquestrado em Clusters GPU (`g5.xlarge`) dentro de sub-redes privadas (VPC Isolada).
