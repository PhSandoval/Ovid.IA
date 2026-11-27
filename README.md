# Ovid.IA - Copiloto Jurídico Air-Gap (Enterprise Edition) ⚖️🤖

O **Ovid.IA** é uma plataforma jurídica (*LegalTech*) projetada sob uma arquitetura **Compound AI + Air-Gap Inference**, com foco absoluto em **Sigilo Profissional e Conformidade com a LGPD**. Todos os modelos de linguagem e embeddings rodam em infraestrutura local ou privada (sem envio de documentos a APIs públicas como OpenAI, Anthropic ou Google), combinados com motores determinísticos para cálculos processuais, validação documental e consulta oficial ao Poder Judiciário.

O sistema integra-se ao ecossistema **Microsoft 365**, lendo o acervo diretamente do **OneDrive Corporativo** em memória RAM (`io.BytesIO`), sem gravar PDFs ou DOCXs de clientes no disco local.

---

## 🏛️ Visão Arquitetural & Diferenciais

- **Sigilo Absoluto (Air-Gap):** Inferência e embeddings executados localmente via **Ollama** (ou **vLLM** em servidor dedicado/VPC privada).
- **Zero Persistência Local (In-Memory ETL):** Documentos baixados do OneDrive permanecem apenas em `io.BytesIO`, com limpeza imediata via `gc.collect()`.
- **Qualidade Superior com Compound AI:** O LLM nunca atua sozinho em pontos críticos — é apoiado por verificação literal de citações (`grounding.py`), validação Mod-11 de CPF/CNPJ, Motor de Prazos CPC (`holidays` + recesso forense) e Disjuntor de Qualidade (*LLM-as-a-Judge* até 3 tentativas).
- **Pronto para Autos de 1.000+ Páginas:** Extração rápida via `pypdfium2`, detecção de páginas escaneadas sem OCR, chunking estrutural por cláusula, janela `OLLAMA_NUM_CTX=8192`, segmentação de peças processuais com Map-Reduce e filtragem de alta revocação para intimações.

### Tech Stack
- **Orquestração & Banco de Dados:** Docker Compose + **PostgreSQL 16** com extensão **pgvector** (`VECTOR(768)`, índice HNSW cosseno `<=>`, Full-Text Search `tsvector` + RRF `k=60`, índices GIN e `ThreadedConnectionPool`).
- **Armazenamento Corporativo:** Microsoft OneDrive via Graph API (`msal` singleton, paginação `@odata.nextLink`, varredura recursiva e download em `io.BytesIO`).
- **Backend (API Gateway):** **FastAPI** + `pydantic-settings` + `lifespan` + `CORSMiddleware`.
- **Extração de Documentos:** `pypdfium2` (primário), `pdfplumber` e `pypdf` (fallbacks), `python-docx` (parágrafos e tabelas).
- **Motor Jurídico Determinístico:** `holidays` (feriados BR/UF + recesso Art. 220 CPC + disponibilização Art. 224 §2º CPC) e integração oficial **Datajud (CNJ)** para TJs, TRFs, TRTs/TST, TREs/TSE, STJ, STM e TJMs.
- **Frontend:** **Streamlit** com streaming NDJSON, controle de estado em sessão e exportação `.docx` (Parecer, Intake e Peça Padronizada).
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
        API["FastAPI Gateway + Lifespan"]
        Parser["Parser pypdfium2 / BytesIO"]
        Grounding["Grounding Literal e Segmentação"]
        QA["QA Disjuntor (Mod-11 + Juiz LLM)"]
        CPC["Motor CPC + Classificador"]
    end

    subgraph "Camada de Persistência Híbrida"
        PG[("PostgreSQL 16 + pgvector + FTS")]
    end

    subgraph "Integrações Externas Corporativas e Judiciais"
        GraphAPI["Microsoft Graph API (MSAL)"]:::cloud
        OneDrive[("OneDrive Corporativo")]:::cloud
        Datajud["API Pública Datajud (CNJ)"]:::cloud
    end

    subgraph "IA Local (Air-Gap)"
        Ollama["Ollama (Chat, Embeddings e Juiz)"]
    end

    Advogado -->|"Upload PDF ou Consulta"| UI
    UI -->|"HTTP / NDJSON Streaming"| API

    API -->|"Extração em RAM"| Parser
    Parser -->|"Páginas e Lotes"| Grounding
    API -->|"Cálculo de Prazos CPC"| CPC
    API -->|"Busca Híbrida RRF / JSONB"| PG
    PG -.->|"Trechos + onedrive_item_id"| API

    API -->|"MSAL Client Credentials"| GraphAPI
    GraphAPI -->|"Stream em RAM"| OneDrive
    OneDrive -.->|"Padrão Ouro BytesIO"| Parser

    API -->|"Consulta Processual CNJ"| Datajud
    API -->|"Inferência num_ctx=8192"| Ollama
    Ollama -.->|"Rascunho / JSON"| QA
    QA <-->|"Autocorreção (Max 3x)"| Ollama
    QA -.->|"Resultado Validado"| UI

    class UI frontend;
    class API,Parser,Grounding,QA,CPC backend;
    class Ollama ia;
    class PG db;
```

---

## 🌐 Catálogo de Endpoints REST

| Método | Rota | Descrição |
| :--- | :--- | :--- |
| `GET` | `/health` | Verifica conectividade com PostgreSQL + pgvector e servidor Ollama local. |
| `POST` | `/contratos/analisar` | Auditoria jurídica em streaming NDJSON (chunking por cláusula, `num_ctx=8192` e verificação literal por página). |
| `POST` | `/contratos/revisar_gramatica` | Revisão ortográfica e gramatical em streaming NDJSON com indicação de página e páginas escaneadas. |
| `POST` | `/jurisprudencia/indexar` | Gera embedding via Ollama e persiste texto + metadados JSONB no PostgreSQL (`pgvector`). |
| `POST` | `/jurisprudencia/buscar` | Busca híbrida (cosseno `<=>` + FTS `tsvector` via RRF) e geração de parecer em streaming NDJSON. |
| `POST` | `/jurisprudencia/buscar_externo` | Gancho corporativo para consulta externa via API Escavador (`ESCAVADOR_API_KEY`). |
| `POST` | `/pecas/padronizar` *(alias `/pecas`)* | RAG Small-to-Big (pré-filtro JSONB + download integral em RAM do Padrão Ouro) + QA Disjuntor (3x). |
| `POST` | `/estilometria/gerar` | Endpoint legado compatível redirecionado para o motor de padronização + QA Disjuntor. |
| `POST` | `/autos/resumir` | Ficha de Intake com segmentação estrutural de peças, Map-Reduce para autos extensos e índice dos autos. |
| `POST` | `/diario-oficial/triar` | Extração de entidades de publicações do DJE (NER) + cálculo determinístico de prazo fatal CPC. |
| `POST` | `/prazos/extrair` | Filtragem de alta revocação em 100% das páginas de PDFs longos + extração de prazos e cálculo CPC. |
| `GET` | `/datajud/consultar/{cnj}` | Consulta direta de capa e últimas 5 movimentações na API Pública do Datajud (CNJ). |

---

## 🧠 Fluxos de Engenharia Críticos

### 1. Ingestão Segura em Memória (`etl/03_ingestao_onedrive_pg.py`)
1. Autentica na Microsoft Graph API via `msal` (singleton em memória) e lista pastas recursivamente com paginação (`@odata.nextLink`).
2. Verifica idempotência no PostgreSQL via `metadados->>'onedrive_item_id'` antes de baixar.
3. Faz o download de `.pdf` e `.docx` diretamente para `io.BytesIO`, extrai texto, libera o buffer com `del` + `gc.collect()` e enriquece metadados com `classificador.py` (categoria, tipo documental, CNJ, ano e status Padrão Ouro).
4. Gera embeddings em lote no Ollama (`nomic-embed-text`, 768D) e grava em lote via `execute_values`.

### 2. Padronização RAG Small-to-Big (`padronizacao.py`)
1. **Small (Recuperação Híbrida):** Executa consulta híbrida no `pgvector` combinando filtro relacional `metadados @> ...::jsonb`, distância de cosseno (`<=>`) com índice HNSW e Full-Text Search (`tsvector`) via **Reciprocal Rank Fusion (RRF, `k=60`)**.
2. **Big (Padrão Ouro em RAM):** Recupera o `onedrive_item_id` do melhor precedente, baixa o documento completo em `io.BytesIO` (até `PADRAO_OURO_MAX_PAGES`) e injeta no contexto do LLM (`PADRAO_OURO_MAX_CHARS`) para clonar a estrutura formal do escritório.

### 3. Disjuntor de Qualidade (`qa_circuit_breaker.py`)
- **Validações Determinísticas:** Dígitos verificadores Mod-11 de CPF e CNPJ, validação de segmento CNJ, validade de datas (`DD/MM/YYYY`), tamanho mínimo e detecção de placeholders (`[INSERIR]`, `[PREENCHER]`, `{{...}}`, `XXXX`, `TODO`).
- **Avaliação Semântica (LLM-as-a-Judge):** Verifica coerência com os fatos e estrutura formal.
- **Autocorreção (Max 3x):** Se reprovar, injeta os apontamentos como feedback para regeneração; ao atingir o limite de 3 tentativas, abre o disjuntor e sinaliza `revisao_humana_necessaria`.

### 4. Escala para 1.000+ Páginas e Grounding (`parser.py` + `grounding.py`)
- `pypdfium2` extrai páginas em alta velocidade e identifica páginas escaneadas (`< 30` caracteres sem OCR), exibindo alerta ao usuário.
- `verificar_grounding_alerta` exige `pagina` e `trecho_literal` nos alertas de auditoria e confirma deterministicamente se a citação existe no PDF.
- `segmentar_autos_por_pecas` cria o índice estrutural dos autos, descarta anexos repetitivos (boletos/DANFEs/comprovantes) e aplica Map-Reduce em `/autos/resumir` para não haver truncamento silencioso.

---

## 📁 Estrutura de Diretórios (Monorepo)

```text
Ovid.IA/
├── backend/
│   ├── app/
│   │   ├── config.py                     # Configurações centralizadas (pydantic-settings)
│   │   ├── main.py                       # FastAPI Router, Lifespan, CORS e Healthcheck
│   │   ├── schemas.py                    # Contratos Pydantic (API, Auditoria e QA)
│   │   └── services/
│   │       ├── classificador.py          # Classificação de categoria, tipo, CNJ e ano
│   │       ├── datajud.py                # Consulta oficial Datajud CNJ (todos os tribunais)
│   │       ├── embeddings.py             # Cliente local Ollama Embeddings (768D)
│   │       ├── grounding.py              # Grounding literal, segmentação de autos e triagem de intimações
│   │       ├── onedrive_service.py       # Singleton MSAL, paginação e download BytesIO
│   │       ├── padronizacao.py           # Orquestrador RAG Small-to-Big
│   │       ├── parser.py                 # Extração pypdfium2/DOCX em RAM + chunking por cláusula
│   │       ├── prazos.py                 # Motor CPC (dias úteis, feriados BR/UF e recesso)
│   │       ├── qa_circuit_breaker.py     # Validador determinístico Mod-11 + LLM-as-a-Judge (3x)
│   │       └── vector_db.py              # Pool PostgreSQL + pgvector (HNSW + FTS RRF)
│   └── requirements.txt
├── docs/
│   └── Arquitetura.md                    # Documentação técnica detalhada e diagramas
├── etl/
│   ├── 01_gerar_inventario_acervo.py     # Inventário CSV local usando classificador.py
│   ├── 02_injetar_acervo_banco_vetorial.py # Injeção do acervo local para PostgreSQL + pgvector
│   ├── 03_ingestao_onedrive_pg.py        # ETL In-Memory OneDrive -> PostgreSQL + pgvector
│   ├── etl_jurisprudencia.py             # Carga de jurisprudência (HuggingFace/Parquet -> PGVector)
│   └── gerar_reserva_offline.py          # Geração de reserva offline Parquet (STJ/TJSP)
├── frontend/
│   ├── app.py                            # Interface Streamlit (7 módulos + avisos OCR/grounding)
│   └── export_utils.py                   # Exportação .docx (Parecer, Intake e Peça Padronizada)
├── tests/                                # Suíte automatizada offline (pytest - 32 testes)
│   ├── conftest.py
│   ├── test_api_endpoints.py
│   ├── test_datajud.py
│   ├── test_grounding_and_scale.py
│   ├── test_onedrive_and_padronizacao.py
│   ├── test_parser.py
│   ├── test_prazos.py
│   └── test_qa_circuit_breaker.py
├── docker-compose.yml                    # Container PostgreSQL 16 + pgvector
├── .env.example                          # Modelo completo de variáveis de ambiente
├── .gitignore                            # Proteções LGPD (.env, Acervo_Clientes, PDFs, inventários)
└── README.md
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
- *(Opcional para OneDrive)* Registro de Aplicação no **Microsoft Entra ID (Azure)** com permissão *Application* `Files.Read.All`.

### 2. Ambiente Virtual e Dependências
```bash
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt
```

### 3. Variáveis de Ambiente
Copie o modelo e preencha suas credenciais em `.env` (consulte `.env.example` para todos os defaults):
```bash
cp .env.example .env
```

Grupos de variáveis disponíveis em `.env.example`:
- **PostgreSQL + pgvector:** `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT`, `PG_POOL_MIN`, `PG_POOL_MAX`.
- **Ollama (Air-Gap):** `OLLAMA_BASE_URL`, `OLLAMA_CHAT_MODEL`, `OLLAMA_RAG_MODEL`, `OLLAMA_JUDGE_MODEL`, `OLLAMA_EMBEDDING_MODEL`, `EMBEDDING_DIM`, `OLLAMA_TIMEOUT`, `OLLAMA_NUM_CTX`.
- **Chunking & Escala:** `AUDITORIA_CHUNK_SIZE`, `AUDITORIA_CHUNK_OVERLAP`, `GRAMATICA_CHUNK_SIZE`, `GRAMATICA_CHUNK_OVERLAP`, `PADRAO_OURO_MAX_PAGES`, `PADRAO_OURO_MAX_CHARS`, `MAX_CONCORRENCIA_LLM`.
- **Microsoft 365 / OneDrive:** `ONEDRIVE_TENANT_ID`, `ONEDRIVE_CLIENT_ID`, `ONEDRIVE_CLIENT_SECRET`, `ONEDRIVE_USER_ID` (ou `ONEDRIVE_DRIVE_ID`), `ONEDRIVE_FOLDER_ID`.
- **Datajud & Aplicação:** `DATAJUD_API_KEY`, `DATAJUD_BASE_URL`, `ESCAVADOR_API_KEY`, `HF_TOKEN`, `API_URL`, `CORS_ORIGINS`, `QA_MAX_RETRIES`.

### 4. Subindo o Banco de Dados e Serviços Locais
```bash
# 1. Subir PostgreSQL + pgvector
docker compose up -d

# 2. Terminal 1 — Backend (FastAPI)
cd backend
../backend/.venv/bin/python -m uvicorn app.main:app --reload --port 8000

# 3. Terminal 2 — Frontend (Streamlit)
backend/.venv/bin/python -m streamlit run frontend/app.py
```

### 5. Pipeline de Ingestão (ETL)
```bash
# Ingestão corporativa Air-Gap direto do OneDrive (In-Memory)
backend/.venv/bin/python etl/03_ingestao_onedrive_pg.py
```

### 6. Executando os Testes Automatizados
A suíte de testes (`32` casos em `tests/`) roda 100% offline com mocks para PostgreSQL, Ollama, OneDrive e Datajud:
```bash
backend/.venv/bin/python -m pytest -v
```

---

## ☁️ Produção e Escala (On-Premise Dedicado vs. AWS VPC)

O Ovid.IA segue os princípios *12-Factor* e pode operar em duas topologias principais de produção (detalhes completos em [docs/Arquitetura.md](docs/Arquitetura.md)):

- **Servidor Dedicado no Escritório (On-Premise):** PC Linux com GPU NVIDIA (ex.: RTX 3090/4090 24–48 GB VRAM) rodando `vLLM` ou Mac Studio (64–128 GB), com acesso restrito via VPN corporativa (ex.: WireGuard/Tailscale), nobreak e backup criptografado do PostgreSQL.
- **Nuvem Privada (AWS VPC Isolada):** Containers FastAPI/Streamlit no *Amazon ECS*, banco no *Amazon RDS for PostgreSQL* (`pgvector`) e cluster `vLLM` em instâncias GPU (`g6.xlarge` / `g5.xlarge`) com `MAX_CONCORRENCIA_LLM` ajustado para processamento paralelo de autos extensos.
