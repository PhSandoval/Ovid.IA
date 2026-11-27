# Arquitetura Técnica — Ovid.IA (Enterprise Air-Gap)

Este documento descreve a arquitetura técnica completa do **Ovid.IA**, detalhando o modelo *Compound AI*, a camada de persistência híbrida em PostgreSQL (`pgvector` + Full-Text Search + Reranker), o pipeline *In-Memory* via Microsoft Graph API, os módulos Enterprise (Autenticação JWT/RBAC, Auditoria LGPD, Playbooks Jurídicos, Jobs Assíncronos e OCR sob demanda) e as topologias de produção.

---

## 1. Visão Geral (Compound AI Air-Gap)

| Responsabilidade | Camada Probabilística (LLM Local) | Camada Determinística / Infraestrutura |
| :--- | :--- | :--- |
| **Auditoria de Contratos** | Identifica riscos jurídicos e ambiguidade guiados por Playbook (`playbooks.py`). | `grounding.py` valida citação literal e página no PDF (`verificado_no_texto`). |
| **Resumo de Autos (Intake)** | Extrai JSON estruturado e consolida via Map-Reduce. | `segmentar_autos_por_pecas` cria índice estrutural e filtra anexos repetitivos. |
| **Busca Jurisprudencial (RAG)** | Redige parecer estritamente ancorado em streaming. | HNSW cosseno + FTS `tsvector` (RRF `k=60`) + `reranker.py` no topo. |
| **Prazos Processuais** | Extrai número do processo, ato e dias do prazo (NER). | `prazos.py` + `holidays` aplica Art. 219, 220 (recesso) e 224 (CPC). |
| **Padronização de Peças** | Redige peça clonando Padrão Ouro + Juiz LLM-as-a-Judge. | `qa_circuit_breaker.py` valida CPF/CNPJ (Mod-11), CNJ, datas e placeholders. |
| **Consulta Judicial** | — | `datajud.py` consulta diretamente a API oficial do CNJ via Elasticsearch. |
| **Governança & Escala** | — | `auth.py` (JWT/bcrypt), `audit.py` (logs LGPD), `jobs.py` (202 Async), `ocr.py` (Tesseract). |

---

## 2. Diagrama de Componentes

```mermaid
graph TD
    classDef frontend fill:#4CAF50,stroke:#388E3C,stroke-width:2px,color:white;
    classDef backend fill:#2196F3,stroke:#1976D2,stroke-width:2px,color:white;
    classDef ia fill:#9C27B0,stroke:#7B1FA2,stroke-width:2px,color:white;
    classDef db fill:#FF9800,stroke:#F57C00,stroke-width:2px,color:white;
    classDef cloud fill:#0078D4,stroke:#005A9E,stroke-width:2px,color:white;

    Advogado(("Usuário / Advogado"))

    subgraph "Frontend"
        UI["Streamlit UI (8 Módulos + Login + Governança)"]
    end

    subgraph "Backend FastAPI (Stateless)"
        API["main.py (Routers, Lifespan, CORS, /health)"]
        Sec["auth.py (JWT/bcrypt) + audit.py (LGPD)"]
        Cfg["config.py (pydantic-settings)"]
        Parser["parser.py (pypdfium2 + ocr.py + Overlap)"]
        Grounding["grounding.py + playbooks.py + jobs.py"]
        Pad["padronizacao.py + reranker.py"]
        QA["qa_circuit_breaker.py (Mod-11 + LLM Judge)"]
        Prazos["prazos.py (CPC + Feriados + Recesso)"]
    end

    subgraph "Persistência Híbrida & Governança"
        PG[("PostgreSQL 16 + pgvector + tsvector + Tabelas Enterprise")]
    end

    subgraph "Integrações"
        Graph["onedrive_service.py (MSAL Singleton)"]:::cloud
        OneDrive[("Microsoft OneDrive Cloud")]:::cloud
        Datajud["datajud.py -> API Pública CNJ"]:::cloud
    end

    subgraph "Motor de IA Air-Gap"
        Ollama["Ollama (Chat, RAG, Judge e nomic-embed-text)"]
    end

    Advogado -->|"Interage via Browser"| UI
    UI -->|"REST + Bearer JWT / NDJSON"| API
    API --- Cfg
    API --> Sec
    API --> Parser
    API --> Grounding
    API --> Pad
    API --> Prazos
    API --> Datajud

    Pad --> PG
    Pad --> Graph
    Graph -->|"Stream BytesIO"| OneDrive
    Pad --> QA
    QA <-->|"Autocorreção (Max 3x)"| Ollama

    API -->|"Embeddings e Inferência"| Ollama
    API -->|"Pool ThreadedConnectionPool"| PG

    class UI frontend;
    class API,Sec,Cfg,Parser,Grounding,Pad,QA,Prazos backend;
    class Ollama ia;
    class PG db;
```

---

## 3. Fluxo de Sequência — RAG Small-to-Big + Reranker + QA Disjuntor

```mermaid
sequenceDiagram
    autonumber
    actor Adv as Advogado
    participant UI as Streamlit UI
    participant API as FastAPI (/pecas/padronizar)
    participant PG as PostgreSQL + pgvector + Reranker
    participant OD as OneDrive (Graph API)
    participant LLM as Ollama (Chat + Judge)
    participant QA as QA Circuit Breaker

    Adv->>UI: Informa tipo_peca, categoria e fatos_brutos
    UI->>API: POST /pecas/padronizar (Bearer JWT se AUTH_ENABLED=true)
    API->>LLM: Gera embedding da consulta (768D)
    API->>PG: Busca Híbrida RRF + Reranker Jurídico
    PG-->>API: Top precedentes + metadados (onedrive_item_id)

    alt onedrive_item_id presente e credenciais configuradas
        API->>OD: Download integral para io.BytesIO (RAM)
        OD-->>API: Stream binário (PDF/DOCX)
        Note over API: Extrai texto com pypdfium2/OCR/docx e executa gc.collect()
    else Fallback local
        Note over API: Usa trechos recuperados do pgvector
    end

    loop Até QA_MAX_RETRIES (padrão 3 tentativas)
        API->>LLM: Redige peça clonando Padrão Ouro (+ feedback se retry)
        LLM-->>QA: Rascunho gerado
        QA->>QA: Valida Mod-11 CPF/CNPJ, CNJ, datas e placeholders
        QA->>LLM: Avalia coerência e estrutura (LLM-as-a-Judge)
        LLM-->>QA: JSON {aprovado, pontuacao, problemas, sugestoes}
    end

    API->>PG: Grava evento na trilha audit_logs
    API-->>UI: RespostaPadronizacao (texto_gerado + relatorio_qa)
    UI-->>Adv: Exibe peça, selo QA e botão de exportação DOCX
```

---

## 4. Camada de Persistência (`PostgreSQL 16 + pgvector`)

O pool `ThreadedConnectionPool` gerencia conexões para 5 tabelas principais (com fallback resiliente em memória em modo offline/testes para governança e jobs):
1. `jurisprudencia`: `id UUID`, `texto TEXT`, `metadados JSONB`, `vetor VECTOR(768)`, `texto_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('portuguese', texto)) STORED` + índices HNSW (`vector_cosine_ops`), GIN (`metadados`), B-Tree (`onedrive_item_id`) e GIN (`texto_tsv`).
2. `usuarios`: contas (`admin`, `advogado`, `auditor`) com senha protegida por `bcrypt`.
3. `audit_logs`: trilha imutável de acessos, módulos acionados, recursos e latência.
4. `playbooks_juridicos`: diretrizes do escritório por área jurídica injetadas dinamicamente no auditor.
5. `jobs_processamento`: fila e histórico de processamentos assíncronos (`202 Accepted`) com progresso percentual e resultado persistido.

---

## 5. Engenharia para Documentos Extensos (1.000+ Páginas)

1. **`pypdfium2` + OCR Sob Demanda (`ocr.py`):** páginas digitais são extraídas em milissegundos; páginas escaneadas (`< 30` caracteres) acionam `pytesseract` (`OCR_IDIOMA=por`) exclusivamente em memória RAM (até `OCR_MAX_PAGINAS`) quando o Tesseract está disponível no host/container.
2. **Janela `OLLAMA_NUM_CTX=8192` e Chunking por Cláusula:** `AUDITORIA_CHUNK_SIZE=4000` (`overlap=400`) evitando corte no meio de cláusulas contratuais.
3. **Verificação Literal & Segmentação (`grounding.py`):** citações validadas contra o PDF (`verificado_no_texto`), segmentação de peças processuais com descarte de anexos repetitivos + Map-Reduce no `/autos/resumir`, e triagem de alta revocação no `/prazos/extrair`.
4. **Jobs Assíncronos (`/jobs/contratos/analisar`, `/jobs/autos/resumir`):** evitam timeouts HTTP e permitem que o advogado acompanhe o progresso e consulte o resultado na aba **Histórico & Governança**.

---

## 6. Topologias de Implantação

| Cenário | Infraestrutura | Configuração Recomendada |
| :--- | :--- | :--- |
| **Desenvolvimento Local** | MacBook / Workstation + Docker (`postgres-vector`) + Ollama | `AUTH_ENABLED=false`, `MAX_CONCORRENCIA_LLM=1` |
| **Full-Stack Containerizado / Escritório** | `docker compose up -d --build` em PC Linux com GPU NVIDIA + `vLLM` (ou Mac Studio) + VPN | `AUTH_ENABLED=true`, `JWT_SECRET_KEY` forte, `RERANKER_MODE=cross_encoder`, `MAX_CONCORRENCIA_LLM=8` |
| **Cloud Privada (AWS VPC Isolada)** | Amazon ECS (`backend`/`frontend`) + Amazon RDS (`pgvector`) + EC2 GPU (`g6.xlarge` / `g5.xlarge`) | Auto-stop noturno/FDS, `AUTH_ENABLED=true`, `MAX_CONCORRENCIA_LLM=8..16` |
