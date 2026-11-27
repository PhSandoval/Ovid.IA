# Ovid.IA - Copiloto Jurídico Air-Gap (Enterprise Edition) ⚖️🤖

O **Ovid.IA** é uma plataforma jurídica (*LegalTech*) projetada sob uma arquitetura **Compound AI + Air-Gap Inference**, com foco absoluto em **Sigilo Profissional e Conformidade com a LGPD**. Todos os modelos de linguagem e embeddings rodam em infraestrutura local ou privada (sem envio de documentos a APIs públicas como OpenAI, Anthropic ou Google), combinados com motores determinísticos para cálculos processuais, validação documental, governança corporativa e consulta oficial ao Poder Judiciário.

O sistema integra-se ao ecossistema **Microsoft 365**, lendo o acervo diretamente do **OneDrive Corporativo** em memória RAM (`io.BytesIO`), sem gravar PDFs ou DOCXs de clientes no disco local.

---

## 🏛️ Visão Arquitetural & Diferenciais

- **Sigilo Absoluto (Air-Gap):** Inferência e embeddings executados localmente via **Ollama** (ou **vLLM** em servidor dedicado/VPC privada).
- **Zero Persistência Local (In-Memory ETL):** Documentos baixados do OneDrive permanecem apenas em `io.BytesIO`, com limpeza imediata via `gc.collect()`.
- **Qualidade Superior com Compound AI:** O LLM é apoiado por Reranker jurídico (`reranker.py`), verificação literal de citações (`grounding.py`), OCR sob demanda (`ocr.py`), Playbooks por área (`playbooks.py`), validação Mod-11 de CPF/CNPJ, Motor de Prazos CPC (`holidays` + recesso forense) e Disjuntor de Qualidade (*LLM-as-a-Judge* até 3 tentativas).
- **Pronto para Autos de 1.000+ Páginas e Multi-Usuário:** Extração rápida via `pypdfium2`, fila de Jobs Assíncronos (`202 Accepted`), Autenticação JWT + RBAC (`auth.py`), Trilha de Auditoria LGPD (`audit.py`) e stack Full-Stack containerizada (`postgres-vector` + `backend` + `frontend`).

### Tech Stack
- **Orquestração & Containers:** Docker Compose Full-Stack (`postgres-vector`, `backend/Dockerfile` com `tesseract-ocr-por`, `frontend/Dockerfile`).
- **Banco de Dados (Vetor, FTS e Governança):** **PostgreSQL 16** com extensão **pgvector** (`VECTOR(768)`, índice HNSW cosseno `<=>`, Full-Text Search `tsvector` + RRF `k=60`, índices GIN e `ThreadedConnectionPool`).
- **Armazenamento Corporativo:** Microsoft OneDrive via Graph API (`msal` singleton, paginação `@odata.nextLink`, varredura recursiva e download em `io.BytesIO`).
- **Backend (API Gateway):** **FastAPI** + `pydantic-settings` + `PyJWT` + `bcrypt` + `lifespan` + `CORSMiddleware`.
- **Extração & OCR:** `pypdfium2` (primário), `pdfplumber` e `pypdf` (fallbacks), `pytesseract` (OCR sob demanda em páginas escaneadas), `python-docx`.
- **Motor Jurídico Determinístico:** `holidays` (feriados BR/UF + recesso Art. 220 CPC + disponibilização Art. 224 §2º CPC) e integração oficial **Datajud (CNJ)** para TJs, TRFs, TRTs/TST, TREs/TSE, STJ, STM e TJMs.
- **Frontend:** **Streamlit** (8 módulos incluindo Histórico, Playbooks, Trilha de Auditoria e Login corporativo) + exportação `.docx`.
- **Motor de IA Local:** **Ollama** (`hermes3:8b`, `qwen2.5:3b`, `nomic-embed-text` 768D).

---

## 🏗️ Diagrama de Arquitetura (Mermaid)

```mermaid
graph TD
    classDef frontend fill:#4CAF50,stroke:#388E3C,stroke-width:2px,color:white;
    classDef backend fill:#2196F3,stroke:#1976D2,stroke-width:2px,color:white;
    classDef ia fill:#9C27B0,stroke:#7B1FA2,stroke-width:2px,color:white;
    classDef db fill:#FF9800,stroke:#F57C00,stroke-width:2px,color:white;
    classDef cloud fill:#0078D4,stroke:#005A9E,stroke-width:2px,color:white;

    Advogado(("Advogado / Usuário"))

    subgraph "Camada de Apresentação"
        UI["Streamlit UI + Exportação DOCX"]
    end

    subgraph "Camada Lógica (FastAPI Stateless)"
        API["FastAPI Gateway + Auth JWT + Audit"]
        Parser["Parser pypdfium2 + OCR Sob Demanda"]
        Grounding["Grounding Literal, Segmentação e Reranker"]
        QA["QA Disjuntor (Mod-11 + Juiz LLM)"]
        Jobs["Fila Assíncrona + Playbooks + Motor CPC"]
    end

    subgraph "Camada de Persistência Híbrida"
        PG[("PostgreSQL 16 + pgvector + FTS + Governança")]
    end

    subgraph "Integrações Externas Corporativas e Judiciais"
        GraphAPI["Microsoft Graph API (MSAL)"]:::cloud
        OneDrive[("OneDrive Corporativo")]:::cloud
        Datajud["API Pública Datajud (CNJ)"]:::cloud
    end

    subgraph "IA Local (Air-Gap)"
        Ollama["Ollama (Chat, Embeddings e Juiz)"]
    end

    Advogado -->|"Login / Upload PDF / Consulta"| UI
    UI -->|"HTTP + Bearer JWT / NDJSON"| API

    API -->|"Extração em RAM"| Parser
    Parser -->|"Páginas e Lotes"| Grounding
    API -->|"Jobs, Playbooks e CPC"| Jobs
    API -->|"Busca Híbrida + Reranker"| PG
    PG -.->|"Trechos + onedrive_item_id + Estado"| API

    API -->|"MSAL Client Credentials"| GraphAPI
    GraphAPI -->|"Stream em RAM"| OneDrive
    OneDrive -.->|"Padrão Ouro BytesIO"| Parser

    API -->|"Consulta Processual CNJ"| Datajud
    API -->|"Inferência num_ctx=8192"| Ollama
    Ollama -.->|"Rascunho / JSON"| QA
    QA <-->|"Autocorreção (Max 3x)"| Ollama
    QA -.->|"Resultado Validado"| UI

    class UI frontend;
    class API,Parser,Grounding,QA,Jobs backend;
    class Ollama ia;
    class PG db;
```

---

## 🌐 Catálogo de Endpoints REST

| Método | Rota | Descrição |
| :--- | :--- | :--- |
| `GET` | `/health` | Verifica conectividade com PostgreSQL + pgvector, Ollama, OCR, Reranker e Auth. |
| `POST` | `/auth/login` | Autentica usuário (`bcrypt`) e retorna token JWT Bearer. |
| `GET` | `/auth/me` | Retorna o perfil do usuário autenticado na requisição atual. |
| `POST` | `/auth/usuarios` | Cria novo usuário (`admin`, `advogado` ou `auditor`) — restrito a `admin`. |
| `GET` | `/auditoria/logs` | Lista a trilha de auditoria LGPD (quem, módulo, ação, recurso, latência). |
| `GET` / `POST` | `/playbooks` | Lista e gerencia playbooks jurídicos por área (`POST` restrito a `admin`). |
| `POST` | `/contratos/analisar` | Auditoria jurídica em streaming NDJSON (Playbook + chunking por cláusula + grounding literal). |
| `POST` | `/contratos/revisar_gramatica` | Revisão ortográfica e gramatical em streaming NDJSON com indicação de página e OCR. |
| `POST` | `/jurisprudencia/indexar` | Gera embedding via Ollama e persiste texto + metadados JSONB no PostgreSQL. |
| `POST` | `/jurisprudencia/buscar` | Busca híbrida RRF + Reranker e geração de parecer em streaming NDJSON. |
| `POST` | `/jurisprudencia/buscar_externo` | Gancho corporativo para consulta externa via API Escavador (`ESCAVADOR_API_KEY`). |
| `POST` | `/pecas/padronizar` *(alias `/pecas`)* | RAG Small-to-Big (pré-filtro JSONB + download integral em RAM do Padrão Ouro) + QA Disjuntor (3x). |
| `POST` | `/estilometria/gerar` | Endpoint legado compatível redirecionado para o motor de padronização + QA Disjuntor. |
| `POST` | `/autos/resumir` | Ficha de Intake com segmentação estrutural de peças, Map-Reduce e índice dos autos. |
| `POST` | `/diario-oficial/triar` | Extração de entidades de publicações do DJE (NER) + cálculo determinístico CPC. |
| `POST` | `/prazos/extrair` | Filtragem de alta revocação em 100% das páginas de PDFs longos + cálculo CPC. |
| `GET` | `/datajud/consultar/{cnj}` | Consulta direta de capa e últimas 5 movimentações na API Pública do Datajud (CNJ). |
| `POST` | `/jobs/contratos/analisar` | Enfileira auditoria assíncrona (`202 Accepted`) para contratos massivos sem timeout. |
| `POST` | `/jobs/autos/resumir` | Enfileira resumo assíncrono de autos (`202 Accepted`) com Map-Reduce em background. |
| `GET` | `/jobs` e `/jobs/{job_id}` | Lista histórico de jobs e consulta progresso/resultado completo. |

---

## 📁 Estrutura de Diretórios (Monorepo)

```text
Ovid.IA/
├── backend/
│   ├── Dockerfile                        # Imagem API com Tesseract PT-BR e usuário não-root
│   ├── app/
│   │   ├── config.py                     # Configurações centralizadas (pydantic-settings)
│   │   ├── main.py                       # FastAPI Router, Lifespan, Auth, Jobs & Healthcheck
│   │   ├── schemas.py                    # Contratos Pydantic (API, Auditoria, Auth, Playbooks, Jobs)
│   │   └── services/
│   │       ├── audit.py                  # Trilha de auditoria LGPD (PostgreSQL + fallback RAM)
│   │       ├── auth.py                   # JWT Bearer + bcrypt + RBAC (admin/advogado/auditor)
│   │       ├── classificador.py          # Classificação de categoria, tipo, CNJ e ano
│   │       ├── datajud.py                # Consulta oficial Datajud CNJ (todos os tribunais)
│   │       ├── embeddings.py             # Cliente local Ollama Embeddings (768D)
│   │       ├── grounding.py              # Grounding literal, segmentação de autos e triagem de intimações
│   │       ├── jobs.py                   # Fila assíncrona e histórico de processamento
│   │       ├── ocr.py                    # OCR sob demanda em memória (pypdfium2 + Tesseract)
│   │       ├── onedrive_service.py       # Singleton MSAL, paginação e download BytesIO
│   │       ├── padronizacao.py           # Orquestrador RAG Small-to-Big
│   │       ├── parser.py                 # Extração pypdfium2/OCR/DOCX em RAM + chunking por cláusula
│   │       ├── playbooks.py              # Playbooks jurídicos configuráveis por área
│   │       ├── prazos.py                 # Motor CPC (dias úteis, feriados BR/UF e recesso)
│   │       ├── qa_circuit_breaker.py     # Validador determinístico Mod-11 + LLM-as-a-Judge (3x)
│   │       ├── reranker.py               # Reranking jurídico (hybrid_lexical e cross_encoder)
│   │       └── vector_db.py              # Pool PostgreSQL + pgvector (HNSW + FTS RRF + Reranker)
│   └── requirements.txt
├── docs/
│   └── Arquitetura.md                    # Documentação técnica detalhada e diagramas
├── etl/
│   ├── 01_gerar_inventario_acervo.py
│   ├── 02_injetar_acervo_banco_vetorial.py
│   ├── 03_ingestao_onedrive_pg.py
│   ├── etl_jurisprudencia.py
│   └── gerar_reserva_offline.py
├── evals/
│   ├── golden_dataset.json               # Casos-ouro determinísticos e de pipeline
│   └── run_eval.py                       # Benchmark automático com scorecard de acurácia
├── frontend/
│   ├── Dockerfile                        # Imagem Streamlit não-root
│   ├── app.py                            # Interface Streamlit (8 módulos + Login + Governança)
│   └── export_utils.py                   # Exportação .docx (Parecer, Intake e Peça Padronizada)
├── tests/                                # Suíte automatizada offline (pytest)
│   ├── conftest.py
│   ├── test_api_endpoints.py
│   ├── test_datajud.py
│   ├── test_enterprise_features.py
│   ├── test_grounding_and_scale.py
│   ├── test_onedrive_and_padronizacao.py
│   ├── test_parser.py
│   ├── test_prazos.py
│   └── test_qa_circuit_breaker.py
├── docker-compose.yml                    # Stack Full-Stack (postgres-vector + backend + frontend)
├── .env.example                          # Modelo completo de variáveis de ambiente
├── .gitignore                            # Proteções LGPD (.env, Acervo_Clientes, PDFs, inventários)
└── README.md
```

---

## 🚀 Guia de Instalação e Execução

### 1. Pré-Requisitos
- **Docker** instalado e em execução.
- **Python 3.12+** (para execução fora de container ou testes).
- **Ollama** rodando localmente com os modelos necessários:
```bash
ollama pull hermes3:8b
ollama pull qwen2.5:3b
ollama pull nomic-embed-text
```

### 2. Variáveis de Ambiente
```bash
cp .env.example .env
```
Consulte `.env.example` para configurar PostgreSQL, Ollama (`OLLAMA_NUM_CTX`), Reranker/OCR, Autenticação (`AUTH_ENABLED`, `JWT_SECRET_KEY`, `ADMIN_INITIAL_EMAIL`, `ADMIN_INITIAL_PASSWORD`), OneDrive Graph API e Datajud.

### 3. Execução Full-Stack com Docker Compose (Recomendado para Produção)
```bash
docker compose up -d --build
```
- **Frontend Streamlit:** `http://localhost:8501`
- **Backend FastAPI (Swagger):** `http://localhost:8000/docs`
- **PostgreSQL + pgvector:** `localhost:5432`

### 4. Execução Local (Desenvolvimento)
```bash
# 1. Instalar dependências
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt

# 2. Subir apenas o PostgreSQL
docker compose up -d postgres-vector

# 3. Backend (Terminal 1)
cd backend && ../backend/.venv/bin/python -m uvicorn app.main:app --reload --port 8000

# 4. Frontend (Terminal 2)
backend/.venv/bin/python -m streamlit run frontend/app.py
```

### 5. Testes Automatizados e Golden Benchmark
```bash
# Suíte completa de testes unitários e de API
backend/.venv/bin/python -m pytest -v

# Benchmark de acurácia sobre o Golden Dataset
backend/.venv/bin/python evals/run_eval.py
```

---

## ☁️ Produção e Escala (On-Premise Dedicado vs. AWS VPC)

Detalhes completos de topologia em [docs/Arquitetura.md](docs/Arquitetura.md):
- **Servidor Dedicado On-Premise:** PC Linux com GPU NVIDIA (ex.: RTX 3090/4090 24–48 GB VRAM) rodando `vLLM` ou Mac Studio (64–128 GB), com acesso restrito via VPN corporativa, `AUTH_ENABLED=true` e backup criptografado do PostgreSQL.
- **Nuvem Privada (AWS VPC Isolada):** Containers no *Amazon ECS*, banco no *Amazon RDS for PostgreSQL* (`pgvector`) e cluster `vLLM` em instâncias GPU (`g6.xlarge` / `g5.xlarge`).
