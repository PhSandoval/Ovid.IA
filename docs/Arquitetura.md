# Arquitetura Técnica — Ovid.IA (Enterprise Air-Gap)

Este documento descreve a arquitetura técnica atual do **Ovid.IA**, detalhando o modelo *Compound AI*, a camada de persistência híbrida em PostgreSQL (`pgvector` + Full-Text Search), o pipeline de ingestão *In-Memory* via Microsoft Graph API, os mecanismos de qualidade e escala para documentos de 1.000+ páginas e as topologias de implantação.

---

## 1. Visão Geral (Compound AI Air-Gap)

O Ovid.IA separa responsabilidades entre **inferência probabilística** (executada localmente em modelos Ollama/vLLM sem envio de dados à nuvem pública) e **garantias determinísticas em Python**:

| Responsabilidade | Camada Probabilística (LLM Local) | Camada Determinística (Python / API Oficial) |
| :--- | :--- | :--- |
| **Auditoria de Contratos** | Identifica riscos jurídicos e ambiguidade com `pagina` e `trecho_literal`. | `grounding.py` valida se a citação existe no PDF (`verificado_no_texto`). |
| **Resumo de Autos (Intake)** | Extrai JSON estruturado e consolida Map-Reduce. | `segmentar_autos_por_pecas` cria índice estrutural e filtra anexos repetitivos. |
| **Prazos Processuais** | Extrai número do processo, ato e dias do prazo (NER). | `prazos.py` + `holidays` aplica Art. 219, 220 (recesso) e 224 (CPC). |
| **Padronização de Peças** | Redige peça clonando Padrão Ouro + Juiz LLM-as-a-Judge. | `qa_circuit_breaker.py` valida CPF/CNPJ (Mod-11), CNJ, datas e placeholders. |
| **Consulta Judicial** | — | `datajud.py` consulta diretamente a API oficial do CNJ via Elasticsearch. |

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
        UI["Streamlit UI (7 Módulos + Exportação DOCX)"]
    end

    subgraph "Backend FastAPI (Stateless)"
        API["main.py (Routers, Lifespan, CORS, /health)"]
        Cfg["config.py (pydantic-settings)"]
        Parser["parser.py (pypdfium2 + BytesIO + Overlap)"]
        Grounding["grounding.py (Verificação Literal + Map-Reduce)"]
        Pad["padronizacao.py (RAG Small-to-Big)"]
        QA["qa_circuit_breaker.py (Mod-11 + LLM Judge)"]
        Prazos["prazos.py (CPC + Feriados + Recesso)"]
        Classif["classificador.py (Metadados Jurídicos)"]
    end

    subgraph "Persistência Híbrida"
        PG[("PostgreSQL 16 + pgvector + tsvector")]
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
    UI -->|"REST / NDJSON"| API
    API --- Cfg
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
    Classif -.->|"Enriquece Metadados no ETL"| PG

    class UI frontend;
    class API,Cfg,Parser,Grounding,Pad,QA,Prazos,Classif backend;
    class Ollama ia;
    class PG db;
```

---

## 3. Fluxo de Sequência — RAG Small-to-Big + QA Disjuntor

```mermaid
sequenceDiagram
    autonumber
    actor Adv as Advogado
    participant UI as Streamlit UI
    participant API as FastAPI (/pecas/padronizar)
    participant PG as PostgreSQL + pgvector
    participant OD as OneDrive (Graph API)
    participant LLM as Ollama (Chat + Judge)
    participant QA as QA Circuit Breaker

    Adv->>UI: Informa tipo_peca, categoria e fatos_brutos
    UI->>API: POST /pecas/padronizar
    API->>LLM: Gera embedding da consulta (768D)
    API->>PG: Busca Híbrida RRF (filtro JSONB + HNSW cosseno + FTS)
    PG-->>API: Top precedentes + metadados (onedrive_item_id)

    alt onedrive_item_id presente e credenciais configuradas
        API->>OD: Download integral para io.BytesIO (RAM)
        OD-->>API: Stream binário (PDF/DOCX)
        Note over API: Extrai texto com pypdfium2/docx (até 20 págs) e executa gc.collect()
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

    API-->>UI: RespostaPadronizacao (texto_gerado + relatorio_qa)
    UI-->>Adv: Exibe peça, selo QA e botão de exportação DOCX
```

---

## 4. Camada de Persistência Híbrida (`vector_db.py`)

O módulo `backend/app/services/vector_db.py` utiliza `psycopg2.pool.ThreadedConnectionPool` (gerenciado pelo `lifespan` do FastAPI) e não executa side-effects de conexão durante a importação.

### Schema da Tabela `jurisprudencia`
```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS jurisprudencia (
    id UUID PRIMARY KEY,
    texto TEXT NOT NULL,
    metadados JSONB NOT NULL DEFAULT '{}'::jsonb,
    vetor VECTOR(768),
    texto_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('portuguese', texto)) STORED
);
```

### Índices Criados Automaticamente em `inicializar_banco()`
- `idx_jurisprudencia_vetor_hnsw`: índice **HNSW** com operador de distância de cosseno (`vector_cosine_ops`, `<=>`).
- `idx_jurisprudencia_metadados_gin`: índice **GIN** sobre `metadados` para pré-filtros `JSONB` (`metadados @> %s::jsonb`).
- `idx_jurisprudencia_onedrive_item_id`: índice B-Tree funcional em `(metadados->>'onedrive_item_id')` para garantir idempotência instantânea no ETL.
- `idx_jurisprudencia_tsv_gin`: índice **GIN** em `texto_tsv` para Full-Text Search em língua portuguesa.

### Busca Híbrida com Reciprocal Rank Fusion (RRF)
Em `buscar_similaridade(..., hibrida=True)`:
1. A subconsulta `sem` ranqueia os top candidatos pela distância de cosseno (`vetor <=> query_vec`), aplicando opcionalmente o pré-filtro `metadados @> filtros`.
2. A subconsulta `fts` ranqueia correspondências lexicais via `plainto_tsquery('portuguese', query)` e `ts_rank` (essencial para artigos de lei, súmulas e números exatos).
3. As listas são fundidas por **RRF (`1.0 / (60 + rank)`)**, preservando retorno vetorial mesmo quando a consulta não possui termos exatos no FTS.

---

## 5. Engenharia para Documentos Extensos (1.000+ Páginas)

Para lidar com processos e contratos longos mantendo alta qualidade sem truncamento silencioso:

1. **Extração com `pypdfium2` e Rastreamento de Páginas:**
   - `extrair_paginas_pdf_bytes` lê página a página em alta velocidade (com fallback para `pdfplumber` e `pypdf`), marcando páginas com `< 30` caracteres como `escaneada=True`.
   - O Frontend alerta o advogado sobre quais páginas precisam de OCR prévio.
2. **Janela de Contexto Explícita (`OLLAMA_NUM_CTX=8192`):**
   - Todas as chamadas ao Ollama informam explicitamente `num_ctx`, evitando o corte silencioso do padrão de 2.048 tokens.
3. **Chunking Estrutural por Cláusula (`parser.py`):**
   - Auditoria utiliza blocos de `AUDITORIA_CHUNK_SIZE=4000` (`overlap=400`) e Revisão Gramatical `GRAMATICA_CHUNK_SIZE=3500` (`overlap=350`).
   - O fatiamento detecta cabeçalhos (`CLÁUSULA`, `SEÇÃO`, `CAPÍTULO`, `ART.`, `DOS FATOS`, `DO DIREITO`, `DOS PEDIDOS`) para evitar separar uma regra contratual de suas exceções.
4. **Verificação de Grounding e Segmentação (`grounding.py`):**
   - **Auditoria (`/contratos/analisar`):** exige `pagina` e `trecho_literal` no JSON do modelo e valida via `verificar_grounding_alerta` se o trecho existe de fato no texto do lote (`verificado_no_texto`).
   - **Resumo de Autos (`/autos/resumir`):** `segmentar_autos_por_pecas` varre 100% das páginas, gera o `indice_autos` (Inicial, Emenda, Contestação, Réplica, Laudo, Sentença, Acórdão, Recurso, Decisão), descarta anexos repetitivos (notas fiscais, boletos, comprovantes) e executa **Map-Reduce** quando há múltiplos blocos de contexto.
   - **Gestão de Prazos (`/prazos/extrair`):** `selecionar_paginas_intimacoes` inspeciona 100% das páginas em documentos com mais de 10 páginas buscando gatilhos de intimação/prazo e processa todos os lotes relevantes com deduplicação.

---

## 6. Segurança, Privacidade e Conformidade LGPD

- **Inferência 100% Air-Gap:** Nenhum dado de cliente é enviado a APIs generativas externas.
- **Processamento Exclusivo em RAM:** Arquivos do OneDrive e uploads do usuário trafegam em `io.BytesIO`, sendo encerrados e coletados via `gc.collect()` logo após a extração.
- **MSAL Singleton Seguro:** `onedrive_service.py` mantém uma única instância de `ConfidentialClientApplication` para reaproveitar cache de token em memória via Client Credentials Flow (`Files.Read.All`).
- **Higiene de Repositório:** `.gitignore` bloqueia `.env`, `Acervo_Clientes/`, `data/inventario_*.csv`, `*.pdf`, `*.mp4` e `diagram.png`. O módulo `classificador.py` não contém nomes de clientes reais.

---

## 7. Topologias de Implantação e Escala

| Cenário | Infraestrutura | Configuração Recomendada |
| :--- | :--- | :--- |
| **Desenvolvimento Local** | MacBook / Workstation + Docker (`pgvector`) + Ollama | `OLLAMA_CHAT_MODEL=hermes3:8b`, `MAX_CONCORRENCIA_LLM=1` |
| **Servidor Dedicado On-Premise** | Linux com 1–2× GPU NVIDIA (24–48 GB VRAM) + `vLLM` (ou Mac Studio 64–128 GB) + VPN corporativa | Modelos `qwen2.5:14b`/`32b`, embeddings `bge-m3` (ajustar `EMBEDDING_DIM=1024`), `MAX_CONCORRENCIA_LLM=8` |
| **Cloud Privada (AWS VPC Isolada)** | Amazon ECS (FastAPI/Streamlit) + Amazon RDS PostgreSQL (`pgvector`) + EC2 GPU (`g6.xlarge` / `g5.xlarge`) com `vLLM` | Auto-stop noturno/fins de semana para economia de GPU, `MAX_CONCORRENCIA_LLM=8..16` |
