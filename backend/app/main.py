import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import gc
import io
import json
import logging
import time
from typing import Any, Dict, List, Optional
import uuid

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
import ollama
from pydantic import BaseModel
import requests

from app.config import settings
from app.schemas import (
    AlertaPrazo,
    DocumentoIndexacao,
    PublicacaoDO,
    QueryBusca,
    RequisicaoCriarUsuario,
    RequisicaoLogin,
    RequisicaoPadronizacao,
    RequisicaoPlaybook,
    RequisicaoRedacao,
    RespostaBuscaRAG,
    RespostaJob,
    RespostaLogin,
    RespostaPadronizacao,
    RespostaRedacao,
    ResultadoTriagem,
)
from app.services.audit import inicializar_tabela_auditoria, listar_auditoria, registrar_auditoria
from app.services.auth import (
    autenticar_usuario,
    criar_token_acesso,
    criar_usuario,
    exigir_admin,
    inicializar_tabelas_auth,
    obter_usuario_atual,
)
from app.services.datajud import consultar_processo_datajud
from app.services.grounding import (
    segmentar_autos_por_pecas,
    selecionar_paginas_intimacoes,
    verificar_grounding_alerta,
)
from app.services.jobs import (
    atualizar_job,
    criar_job,
    inicializar_tabela_jobs,
    listar_jobs,
    obter_job,
)
from app.services.ocr import ocr_disponivel
from app.services.padronizacao import gerar_peca_padronizada
from app.services.parser import (
    extrair_lotes_com_paginas,
    extrair_paginas_pdf,
    extrair_paginas_pdf_bytes,
)
from app.services.playbooks import (
    formatar_regras_para_prompt,
    inicializar_tabela_playbooks,
    listar_playbooks,
    obter_playbook_por_area,
    salvar_playbook,
)
from app.services.prazos import calcular_prazo_fatal_str
from app.services.vector_db import (
    adicionar_documento,
    buscar_similaridade,
    close_pool,
    inicializar_banco,
    verificar_saude_banco,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    for init_fn, nome in [
        (inicializar_banco, "pgvector"),
        (inicializar_tabelas_auth, "auth"),
        (inicializar_tabela_auditoria, "auditoria"),
        (inicializar_tabela_playbooks, "playbooks"),
        (inicializar_tabela_jobs, "jobs"),
    ]:
        try:
            await asyncio.to_thread(init_fn)
        except Exception as exc:
            logger.warning("Serviço %s indisponível no startup: %s", nome, exc)
    yield
    close_pool()


app = FastAPI(
    title="Ovid.IA Backend",
    description="API Enterprise Air-Gap (Auditoria, Playbooks, RAG PGVector, Reranker, Jobs Assíncronos, Auth e Datajud)",
    version="2.1.0",
    lifespan=lifespan,
)

cors_origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()] or ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=cors_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _ollama_client() -> ollama.Client:
    return ollama.Client(host=settings.OLLAMA_BASE_URL, timeout=settings.OLLAMA_TIMEOUT)


def _prompt_auditoria(area_playbook: Optional[str] = None) -> str:
    playbook = obter_playbook_por_area(area_playbook) if area_playbook else None
    bloco_playbook = formatar_regras_para_prompt(playbook)
    return f"""
Você é um Auditor Jurídico Sênior implacável. Analise o trecho do contrato fornecido (marcado com [PÁGINA N]).
Sua única tarefa é auditar e extrair Riscos Jurídicos de compliance e Ambiguidade Textual.
IGNORE ERROS ORTOGRÁFICOS E GRAMATICAIS. Concentre sua inteligência puramente no risco do negócio.

Classifique os apontamentos em:
1. RISCO JURÍDICO: Cláusulas abusivas, multas acima de 10%, juros abusivos, prazos irreais, falta de rescisão imotivada, renúncia de direitos (CDC) e ELEIÇÃO DE FORO fora do Estado de São Paulo ou no exterior (ex: Estados Unidos).
2. AMBIGUIDADE TEXTUAL: Frases confusas que geram brechas ou dupla interpretação (ex: prazos indefinidos).
{bloco_playbook}
Regras de Ouro:
- Se a cláusula não tem nome no trecho atual, chame-a de "Trecho Analisado". NÃO INVENTE nomes.
- Para cada alerta, informe obrigatoriamente a `pagina` (inteiro baseado em [PÁGINA N]) e um `trecho_literal` copiado exatamente do texto analisado.
- VOCÊ DEVE ESCREVER 100% DA SUA RESPOSTA EM PORTUGUÊS DO BRASIL (PT-BR).

Você deve responder ESTRITAMENTE em formato JSON, utilizando a seguinte estrutura:

{{
  "analise_passo_a_passo": "Escreva aqui um parágrafo longo detalhando cada abuso jurídico encontrado...",
  "nivel_risco_geral": "ALTO",
  "total_alertas": 2,
  "alertas": [
    {{
      "nivel_risco": "Risco Extremo",
      "categoria": "RISCO JURÍDICO",
      "clausula": "Nome ou número da Cláusula",
      "pagina": 1,
      "trecho_literal": "Citação literal copiada do trecho analisado",
      "descricao_risco": "Por que esta cláusula é abusiva ou ilegal?",
      "recomendacao": "Como reescrever a cláusula"
    }}
  ]
}}
"""


def _prompt_intake() -> str:
    return """
Você é um Auditor Jurídico sênior focado em Controladoria (Intake).
Leia os trechos dos autos fornecidos e extraia as informações ESTRITAMENTE em formato JSON.
Se o dado não existir, escreva "Não aplicável" ou "Não informado", mas não quebre a estrutura do JSON.

{
  "parte_autora": "Nome completo do Autor",
  "parte_re": "Nome completo do Réu",
  "valor_causa": "Ex: R$ 50.000,00 ou 50000.00",
  "natureza_acao": "Tipo de Ação (Ex: Ação de Indenização, Execução)",
  "tutela_antecipada": "Sim (resumir o que pedem) ou Não",
  "sintese_fatos": "Um resumo claro de 2 parágrafos sobre o que aconteceu e o que motivou o litígio",
  "pedidos_principais": ["Pedido 1", "Pedido 2"],
  "provas_listadas": ["Prova documental", "Testemunhal"],
  "proximo_prazo": "Qualquer prazo citado no texto ou 'Não identificado'"
}
"""


async def _executar_resumo_autos_info(info_pdf: Dict[str, Any]) -> Dict[str, Any]:
    seg = segmentar_autos_por_pecas(info_pdf["paginas"])
    lotes_contexto = seg["lotes_contexto"]
    if not lotes_contexto:
        raise ValueError("PDF vazio ou OCR não conseguiu extrair texto.")

    system_prompt = _prompt_intake()
    client = _ollama_client()
    semaforo = asyncio.Semaphore(max(1, settings.MAX_CONCORRENCIA_LLM))

    async def _extrair_lote(texto_lote: str) -> Dict[str, Any]:
        async with semaforo:
            resp = await asyncio.to_thread(
                client.chat,
                model=settings.OLLAMA_CHAT_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": texto_lote},
                ],
                format="json",
                options={"temperature": 0.0, "num_ctx": settings.OLLAMA_NUM_CTX},
            )
            return json.loads(resp["message"]["content"])

    if len(lotes_contexto) == 1:
        json_resp = await _extrair_lote(lotes_contexto[0])
    else:
        parciais = await asyncio.gather(*[_extrair_lote(l) for l in lotes_contexto])
        reduce_prompt = (
            "Você recebeu extrações parciais JSON de diferentes peças de um mesmo processo judicial.\n"
            "Consolide tudo em um único JSON final com exatamente as mesmas chaves, preservando "
            "partes, valor da causa, tutela, síntese completa dos fatos, pedidos unificados, provas e próximo prazo.\n\n"
            f"EXTRAÇÕES PARCIAIS:\n{json.dumps(parciais, ensure_ascii=False)}"
        )
        async with semaforo:
            resp_final = await asyncio.to_thread(
                client.chat,
                model=settings.OLLAMA_CHAT_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": reduce_prompt},
                ],
                format="json",
                options={"temperature": 0.0, "num_ctx": settings.OLLAMA_NUM_CTX},
            )
            json_resp = json.loads(resp_final["message"]["content"])

    json_resp["total_paginas"] = info_pdf["total_paginas"]
    json_resp["paginas_analisadas"] = len(seg["paginas_selecionadas"])
    json_resp["paginas_escaneadas"] = info_pdf["paginas_escaneadas"]
    json_resp["paginas_ocr_aplicado"] = info_pdf.get("paginas_ocr_aplicado", [])
    json_resp["indice_autos"] = seg["indice_autos"]
    return json_resp


# --- SAÚDE DO SISTEMA ---


@app.get("/health")
async def health_check() -> Dict[str, Any]:
    """Verifica conectividade com PostgreSQL + pgvector, Ollama, OCR, Reranker e Auth."""
    db_ok = await asyncio.to_thread(verificar_saude_banco)
    ollama_ok = False
    try:
        resp = await asyncio.to_thread(
            requests.get,
            f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/tags",
            timeout=3,
        )
        ollama_ok = resp.status_code == 200
    except Exception:
        ollama_ok = False

    status = "ok" if (db_ok and ollama_ok) else "degraded"
    return {
        "status": status,
        "postgres_pgvector": "online" if db_ok else "offline",
        "ollama": "online" if ollama_ok else "offline",
        "ocr_disponivel": ocr_disponivel(),
        "auth_habilitada": settings.AUTH_ENABLED,
        "reranker": settings.RERANKER_MODE if settings.RERANKER_ENABLED else "desativado",
        "modelos": {
            "chat": settings.OLLAMA_CHAT_MODEL,
            "rag": settings.OLLAMA_RAG_MODEL,
            "embedding": settings.OLLAMA_EMBEDDING_MODEL,
        },
    }


# --- AUTENTICAÇÃO & GOVERNANÇA ---


@app.post("/auth/login", response_model=RespostaLogin)
async def login(req: RequisicaoLogin):
    """Autentica usuário via bcrypt e retorna JWT Bearer."""
    usuario = await asyncio.to_thread(autenticar_usuario, req.email, req.senha)
    if not usuario:
        registrar_auditoria(req.email, "desconhecido", "auth", "login", status="negado")
        raise HTTPException(status_code=401, detail="E-mail ou senha inválidos.")

    token = criar_token_acesso(usuario)
    registrar_auditoria(usuario["email"], usuario["perfil"], "auth", "login", status="sucesso")
    return RespostaLogin(access_token=token, usuario=usuario)


@app.get("/auth/me")
async def auth_me(usuario: Dict[str, Any] = Depends(obter_usuario_atual)):
    """Retorna o usuário autenticado no token atual (ou operador local em dev)."""
    return {"usuario": usuario, "auth_habilitada": settings.AUTH_ENABLED}


@app.post("/auth/usuarios")
async def criar_novo_usuario(
    req: RequisicaoCriarUsuario,
    admin: Dict[str, Any] = Depends(exigir_admin),
):
    """Cria novo usuário (restrito a administradores)."""
    try:
        novo = await asyncio.to_thread(criar_usuario, req.email, req.nome, req.senha, req.perfil)
        registrar_auditoria(
            admin["email"],
            admin["perfil"],
            "auth",
            "criar_usuario",
            recurso=req.email,
        )
        return {"status": "sucesso", "usuario": novo}
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))


@app.get("/auditoria/logs")
async def obter_logs_auditoria(
    limite: int = Query(50, ge=1, le=500),
    modulo: Optional[str] = None,
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Retorna a trilha de auditoria LGPD."""
    email_filtro = None if usuario.get("perfil") == "admin" else usuario.get("email")
    logs = await asyncio.to_thread(listar_auditoria, limite, email_filtro, modulo)
    return {"total": len(logs), "logs": logs}


@app.get("/playbooks")
async def obter_playbooks(
    area: Optional[str] = None,
    _: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Lista playbooks jurídicos configurados pelo escritório."""
    itens = await asyncio.to_thread(listar_playbooks, area)
    return {"total": len(itens), "playbooks": itens}


@app.post("/playbooks")
async def criar_ou_atualizar_playbook(
    req: RequisicaoPlaybook,
    admin: Dict[str, Any] = Depends(exigir_admin),
):
    """Cria ou atualiza playbook jurídico por área (restrito a administradores)."""
    pb = await asyncio.to_thread(salvar_playbook, req.nome, req.area, req.descricao, req.regras)
    registrar_auditoria(admin["email"], admin["perfil"], "playbooks", "salvar", recurso=req.area)
    return {"status": "sucesso", "playbook": pb}


# --- MÓDULO 1: Auditoria de Contratos ---


@app.post("/contratos/analisar")
async def analisar_contrato(
    arquivo: UploadFile = File(...),
    area_playbook: Optional[str] = Form(None),
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """
    Analisa contratos em PDF com extração pypdfium2 (+ OCR sob demanda), chunking por cláusula,
    regras do Playbook do escritório, janela num_ctx explícita e grounding literal por página.
    """
    start_time = time.time()
    logger.info("Iniciando análise de contrato: %s (Playbook: %s)", arquivo.filename, area_playbook)

    if not arquivo.filename or not arquivo.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Apenas arquivos PDF são aceitos.")

    try:
        info_pdf = await extrair_paginas_pdf(arquivo)
        lotes_info = extrair_lotes_com_paginas(
            info_pdf["paginas"],
            limite_caracteres=settings.AUDITORIA_CHUNK_SIZE,
            overlap=settings.AUDITORIA_CHUNK_OVERLAP,
        )
    except Exception as e:
        logger.error("Erro extraindo texto: %s", e)
        raise HTTPException(status_code=500, detail=f"Erro ao processar PDF: {str(e)}")

    if not lotes_info:
        raise HTTPException(status_code=400, detail="O documento parece estar vazio ou não possui OCR legível.")

    system_prompt = _prompt_auditoria(area_playbook=area_playbook)

    async def stream_generator():
        todos_alertas: List[Dict[str, Any]] = []
        risco_final = "BAIXO"
        total_lotes = len(lotes_info)
        client = _ollama_client()
        semaforo = asyncio.Semaphore(max(1, settings.MAX_CONCORRENCIA_LLM))

        for i, lote_obj in enumerate(lotes_info):
            yield json.dumps({"status": "processando", "lote_atual": i + 1, "total_lotes": total_lotes}) + "\n"
            await asyncio.sleep(0.02)

            async with semaforo:
                response = await asyncio.to_thread(
                    client.chat,
                    model=settings.OLLAMA_CHAT_MODEL,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": lote_obj["texto"]},
                    ],
                    format="json",
                    options={"temperature": 0.0, "num_ctx": settings.OLLAMA_NUM_CTX},
                )

            try:
                json_resp = json.loads(response["message"]["content"])
                alertas_lote = json_resp.get("alertas", [])
                if isinstance(alertas_lote, list) and alertas_lote:
                    for alerta in alertas_lote:
                        if isinstance(alerta, dict):
                            todos_alertas.append(
                                verificar_grounding_alerta(
                                    alerta,
                                    lote_obj["texto"],
                                    pagina_padrao=lote_obj["pagina_inicio"],
                                )
                            )

                risco_lote = str(json_resp.get("nivel_risco_geral", "BAIXO")).upper()
                niveis_peso = {"BAIXO": 1, "MÉDIO": 2, "MEDIO": 2, "ALTO": 3, "EXTREMO": 4, "CRÍTICO": 4, "CRITICO": 4}
                if niveis_peso.get(risco_lote, 1) > niveis_peso.get(risco_final, 1):
                    risco_final = risco_lote
            except Exception as parse_e:
                logger.error("Erro de JSON no lote %s: %s", i + 1, parse_e)

            yield json.dumps({"status": "lote_concluido", "lote_atual": i + 1, "total_lotes": total_lotes}) + "\n"
            await asyncio.sleep(0.01)

        alertas_unicos = []
        descricoes_vistas = set()
        for alerta in todos_alertas:
            desc = str(alerta.get("descricao_risco", "")).strip().lower()
            if desc not in descricoes_vistas:
                descricoes_vistas.add(desc)
                alertas_unicos.append(alerta)

        resumo = {
            "nome_arquivo": arquivo.filename,
            "nivel_risco_geral": risco_final,
            "total_alertas": len(alertas_unicos),
            "alertas": alertas_unicos,
            "total_paginas": info_pdf["total_paginas"],
            "paginas_lidas": info_pdf["paginas_lidas"],
            "paginas_escaneadas": info_pdf["paginas_escaneadas"],
            "paginas_ocr_aplicado": info_pdf.get("paginas_ocr_aplicado", []),
            "area_playbook": area_playbook,
        }
        duracao_ms = int((time.time() - start_time) * 1000)
        registrar_auditoria(
            usuario["email"],
            usuario["perfil"],
            "auditoria",
            "analisar_contrato",
            recurso=arquivo.filename,
            duracao_ms=duracao_ms,
            detalhes={"total_paginas": info_pdf["total_paginas"], "total_alertas": len(alertas_unicos)},
        )
        yield json.dumps({"status": "concluido", "resultado": resumo}) + "\n"

    return StreamingResponse(stream_generator(), media_type="application/x-ndjson")


# --- MÓDULO 2: Busca de Jurisprudência (PostgreSQL + pgvector + Reranker) ---


@app.post("/jurisprudencia/indexar", response_model=Dict[str, Any])
async def indexar_jurisprudencia(
    doc: DocumentoIndexacao,
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Vetoriza e salva jurisprudência no PostgreSQL com extensão pgvector."""
    id_unico = str(uuid.uuid4())
    try:
        await asyncio.to_thread(
            adicionar_documento,
            texto=doc.texto,
            metadados=doc.metadados,
            id_doc=id_unico,
        )
        registrar_auditoria(usuario["email"], usuario["perfil"], "jurisprudencia", "indexar", recurso=id_unico)
        return {
            "status": "sucesso",
            "id_documento": id_unico,
            "mensagem": "Documento indexado com sucesso no PostgreSQL (pgvector).",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao indexar documento: {str(e)}")


@app.post("/jurisprudencia/buscar")
async def buscar_jurisprudencia(
    busca: QueryBusca,
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Busca híbrida + Reranker no PostgreSQL (pgvector + FTS) e streaming via Ollama."""
    inicio = time.time()

    async def stream_generator():
        try:
            resultados = await asyncio.to_thread(
                buscar_similaridade,
                query=busca.query,
                limite=busca.limite,
                filtros_metadados=busca.filtros_metadados,
                hibrida=busca.hibrida,
            )

            if not resultados:
                yield json.dumps({"status": "no_results"}) + "\n"
                return

            fontes_serializaveis = [
                {
                    "texto_recuperado": r["texto_recuperado"],
                    "score": r["score"],
                    "score_rerank": r.get("score_rerank"),
                    "metadados": r["metadados"],
                }
                for r in resultados
            ]
            yield json.dumps({"status": "fontes", "fontes": fontes_serializaveis}) + "\n"
            await asyncio.sleep(0.02)

            contexto_textos = "\n\n---\n\n".join(
                [f"Documento:\n{r['texto_recuperado']}" for r in resultados]
            )

            system_prompt = f"""
Você é o Ovid.IA, um assistente jurídico de pesquisa sênior.
Sua missão é redigir um parecer respondendo à dúvida do usuário com base ESTRITAMENTE nos parágrafos (precedentes) fornecidos abaixo.

DIRETRIZES CRÍTICAS:
1. NÃO INVENTE precedentes nem adicione doutrinas ou leis que não estejam no texto.
2. CUIDADO COM GENERALIZAÇÕES: Diferencie o que é uma "Tese Jurídica Geral" do que é o "Desfecho Factual" de um caso isolado.
3. Use um tom consultivo e profissional.
4. Se os parágrafos não abordarem o tema da pergunta, diga com educação que não há informações suficientes na base local.

PARÁGRAFOS ENCONTRADOS NO ACERVO INTERNO (PGVECTOR):
{contexto_textos}
"""
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue()
            client = _ollama_client()

            def _produzir_tokens():
                try:
                    response_stream = client.chat(
                        model=settings.OLLAMA_RAG_MODEL,
                        messages=[
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": busca.query},
                        ],
                        options={"temperature": 0.0, "num_ctx": settings.OLLAMA_NUM_CTX},
                        stream=True,
                    )
                    for chunk in response_stream:
                        token = chunk["message"]["content"]
                        if token:
                            loop.call_soon_threadsafe(queue.put_nowait, ("token", token))
                    loop.call_soon_threadsafe(queue.put_nowait, ("done", None))
                except Exception as exc:
                    loop.call_soon_threadsafe(queue.put_nowait, ("erro", str(exc)))

            produtor_task = asyncio.create_task(asyncio.to_thread(_produzir_tokens))

            while True:
                tipo, valor = await queue.get()
                if tipo == "token":
                    yield json.dumps({"status": "token", "token": valor}) + "\n"
                elif tipo == "erro":
                    yield json.dumps({"status": "erro", "erro": valor}) + "\n"
                    break
                elif tipo == "done":
                    break

            await produtor_task
            registrar_auditoria(
                usuario["email"],
                usuario["perfil"],
                "jurisprudencia",
                "buscar",
                recurso=busca.query[:120],
                duracao_ms=int((time.time() - inicio) * 1000),
            )
        except Exception as e:
            logger.error("Erro no RAG Stream: %s", e)
            yield json.dumps({"status": "erro", "erro": str(e)}) + "\n"

    return StreamingResponse(stream_generator(), media_type="application/x-ndjson")


@app.post("/jurisprudencia/buscar_externo", response_model=RespostaBuscaRAG)
async def buscar_jurisprudencia_externa(
    busca: QueryBusca,
    _: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Integração B2B com API Oficial do Escavador/Jusbrasil."""
    try:
        if settings.ESCAVADOR_API_KEY:
            return RespostaBuscaRAG(
                resposta_ia=f"Integração ativa para a consulta: '{busca.query}'.",
                fontes=[],
            )
        aviso_arquitetura = (
            "⚠️ **Acesso à Nuvem Pausado (Pendente de Orçamento API)**\n\n"
            "Basta inserir a variável `ESCAVADOR_API_KEY` no arquivo .env para ativar."
        )
        return RespostaBuscaRAG(resposta_ia=aviso_arquitetura, fontes=[])
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# --- MÓDULO 3: Resumo de Autos (Segmentação Estrutural + Map-Reduce) ---


@app.post("/autos/resumir")
async def resumir_autos(
    arquivo: UploadFile = File(...),
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Segmenta autos processuais (mesmo 1.000+ páginas), aplica Map-Reduce e retorna Ficha de Intake."""
    inicio = time.time()
    if not arquivo.filename or not arquivo.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Apenas arquivos PDF são aceitos.")

    try:
        info_pdf = await extrair_paginas_pdf(arquivo)
        resultado = await _executar_resumo_autos_info(info_pdf)
        registrar_auditoria(
            usuario["email"],
            usuario["perfil"],
            "intake",
            "resumir_autos",
            recurso=arquivo.filename,
            duracao_ms=int((time.time() - inicio) * 1000),
            detalhes={"total_paginas": info_pdf["total_paginas"]},
        )
        return resultado
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    except Exception as e:
        logger.error("Erro no módulo de Resumo de Autos: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


# --- MÓDULO 4: Padronização RAG Small-to-Big + QA Disjuntor ---


@app.post("/pecas/padronizar", response_model=RespostaPadronizacao)
@app.post("/pecas", response_model=RespostaPadronizacao)
async def padronizar_peca_endpoint(
    req: RequisicaoPadronizacao,
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Gera peça jurídica via RAG Small-to-Big + QA Disjuntor (máx 3x)."""
    inicio = time.time()
    try:
        res = await asyncio.to_thread(
            gerar_peca_padronizada,
            fatos_brutos=req.fatos_brutos,
            tipo_peca=req.tipo_peca,
            tom_desejado=req.tom_desejado,
            categoria=req.categoria,
            usar_padrao_ouro=req.usar_padrao_ouro,
        )
        registrar_auditoria(
            usuario["email"],
            usuario["perfil"],
            "padronizacao",
            "gerar_peca",
            recurso=req.tipo_peca,
            duracao_ms=int((time.time() - inicio) * 1000),
            detalhes={"status_qa": res["relatorio_qa"]["status"]},
        )
        return res
    except Exception as e:
        logger.error("Erro na padronização de peça: %s", e)
        raise HTTPException(status_code=500, detail=f"Erro ao padronizar peça: {str(e)}")


@app.post("/estilometria/gerar", response_model=RespostaRedacao)
async def gerar_redacao(
    req: RequisicaoRedacao,
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Endpoint legado compatível: delega para o motor RAG Small-to-Big + QA Disjuntor."""
    try:
        resultado = await asyncio.to_thread(
            gerar_peca_padronizada,
            fatos_brutos=req.fatos_brutos,
            tipo_peca=req.tipo_peca,
            tom_desejado=req.tom_desejado,
        )
        registrar_auditoria(usuario["email"], usuario["perfil"], "estilometria", "gerar", recurso=req.tipo_peca)
        return RespostaRedacao(texto_gerado=resultado["texto_gerado"])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao gerar redação: {str(e)}")


# --- MÓDULO 5: Diário Oficial, Revisão Gramatical e Prazos ---


class LLMExtracaoPrazo(BaseModel):
    numero_processo: str
    tipo_ato_judicial: str
    dias_prazo: int
    criticidade: str


@app.post("/diario-oficial/triar", response_model=ResultadoTriagem)
async def triar_publicacoes_do(
    pub: PublicacaoDO,
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Usa o Ollama para NER e calcula o prazo fatal deterministicamente conforme CPC."""
    system_prompt = """
Você é um leitor de Diário Oficial especializado em extração de entidades.
Leia a publicação e retorne ESTRITAMENTE um JSON com as entidades extraídas.
NÃO FAÇA CONTAS MATEMÁTICAS.
{
  "numero_processo": "0000000-00.0000.0.00.0000",
  "tipo_ato_judicial": "Ato identificado (ex: Intimação para Contestação)",
  "dias_prazo": 15,
  "criticidade": "ALTA"
}
"""
    try:
        client = _ollama_client()
        response = await asyncio.to_thread(
            client.chat,
            model=settings.OLLAMA_CHAT_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": pub.texto_publicacao},
            ],
            format="json",
            options={"temperature": 0.0, "num_ctx": settings.OLLAMA_NUM_CTX},
        )

        json_resp = json.loads(response["message"]["content"])
        dados_llm = LLMExtracaoPrazo(**json_resp)
        data_fatal_str = calcular_prazo_fatal_str(
            data_publicacao=pub.data_publicacao,
            dias_uteis=dados_llm.dias_prazo,
        )

        alerta = AlertaPrazo(
            numero_processo=dados_llm.numero_processo,
            tipo_ato_judicial=dados_llm.tipo_ato_judicial,
            dias_prazo=dados_llm.dias_prazo,
            data_fatal=data_fatal_str,
            criticidade=dados_llm.criticidade,
        )
        registrar_auditoria(
            usuario["email"],
            usuario["perfil"],
            "prazos",
            "triar_diario_oficial",
            recurso=dados_llm.numero_processo,
        )
        return ResultadoTriagem(alertas=[alerta])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro na triagem de prazo: {str(e)}")


@app.post("/contratos/revisar_gramatica")
async def revisar_gramatica_pdf(
    arquivo: UploadFile = File(...),
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Recebe um PDF e faz streaming da análise de Erros Ortográficos e Gramaticais por página."""
    inicio = time.time()
    if not arquivo.filename or not arquivo.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Apenas arquivos PDF são aceitos.")

    info_pdf = await extrair_paginas_pdf(arquivo)
    lotes_info = extrair_lotes_com_paginas(
        info_pdf["paginas"],
        limite_caracteres=settings.GRAMATICA_CHUNK_SIZE,
        overlap=settings.GRAMATICA_CHUNK_OVERLAP,
    )
    if not lotes_info:
        raise HTTPException(status_code=400, detail="O documento parece estar vazio ou não possui OCR legível.")

    system_prompt = """
Você é um Professor de Língua Portuguesa extremamente rigoroso. Analise o trecho do contrato fornecido (marcado com [PÁGINA N]).
Sua ÚNICA tarefa é caçar e apontar ERROS ORTOGRÁFICOS, GRAMATICAIS e DE CONCORDÂNCIA.
IGNORE qualquer aspecto jurídico, legal ou de compliance. Foque apenas na língua portuguesa do Brasil.

Regras de Ouro:
- SÓ APONTE erro se a palavra realmente estiver escrita errada (ex: "asinar", "servissos", "nós vai").
- NÃO sugira mudar o estilo do texto ou trocar sinônimos que já estão corretos.
- Informe a `pagina` (inteiro baseado em [PÁGINA N]) para cada erro encontrado.
- VOCÊ DEVE ESCREVER 100% DA SUA RESPOSTA EM PORTUGUÊS DO BRASIL (PT-BR).

Você deve responder ESTRITAMENTE em formato JSON, utilizando a seguinte estrutura:

{
  "analise_passo_a_passo": "Escreva aqui as palavras erradas encontradas na leitura...",
  "nivel_risco_geral": "BAIXO",
  "total_alertas": 2,
  "alertas": [
    {
      "nivel_risco": "Risco Baixo",
      "categoria": "ERRO ORTOGRÁFICO/GRAMATICAL",
      "clausula": "Nome ou número da Cláusula",
      "pagina": 1,
      "descricao_risco": "A palavra X foi escrita errada como Y",
      "recomendacao": "Corrigir para X"
    }
  ]
}
"""

    async def stream_generator():
        todos_alertas: List[Dict[str, Any]] = []
        total_lotes = len(lotes_info)
        client = _ollama_client()
        semaforo = asyncio.Semaphore(max(1, settings.MAX_CONCORRENCIA_LLM))

        for i, lote_obj in enumerate(lotes_info):
            yield json.dumps({"status": "processando", "lote_atual": i + 1, "total_lotes": total_lotes}) + "\n"
            await asyncio.sleep(0.02)

            async with semaforo:
                response = await asyncio.to_thread(
                    client.chat,
                    model=settings.OLLAMA_CHAT_MODEL,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": lote_obj["texto"]},
                    ],
                    format="json",
                    options={"temperature": 0.0, "num_ctx": settings.OLLAMA_NUM_CTX},
                )

            try:
                json_resp = json.loads(response["message"]["content"])
                alertas_lote = json_resp.get("alertas", [])
                if isinstance(alertas_lote, list) and alertas_lote:
                    for alerta in alertas_lote:
                        if isinstance(alerta, dict):
                            if not alerta.get("pagina"):
                                alerta["pagina"] = lote_obj["pagina_inicio"]
                            todos_alertas.append(alerta)
            except Exception as parse_e:
                logger.error("Erro de JSON no lote %s: %s", i + 1, parse_e)

            yield json.dumps({"status": "lote_concluido", "lote_atual": i + 1, "total_lotes": total_lotes}) + "\n"
            await asyncio.sleep(0.01)

        alertas_unicos = []
        descricoes_vistas = set()
        for alerta in todos_alertas:
            desc = str(alerta.get("descricao_risco", "")).strip().lower()
            if desc not in descricoes_vistas:
                descricoes_vistas.add(desc)
                alertas_unicos.append(alerta)

        resumo = {
            "nome_arquivo": arquivo.filename,
            "nivel_risco_geral": "BAIXO",
            "total_alertas": len(alertas_unicos),
            "alertas": alertas_unicos,
            "total_paginas": info_pdf["total_paginas"],
            "paginas_escaneadas": info_pdf["paginas_escaneadas"],
            "paginas_ocr_aplicado": info_pdf.get("paginas_ocr_aplicado", []),
        }
        registrar_auditoria(
            usuario["email"],
            usuario["perfil"],
            "gramatica",
            "revisar_gramatica",
            recurso=arquivo.filename,
            duracao_ms=int((time.time() - inicio) * 1000),
        )
        yield json.dumps({"status": "concluido", "resultado": resumo}) + "\n"

    return StreamingResponse(stream_generator(), media_type="application/x-ndjson")


@app.post("/prazos/extrair")
async def extrair_prazos(
    arquivo: UploadFile = File(...),
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Filtra páginas com atos/intimações em 100% do PDF e calcula prazos CPC."""
    start_time = time.time()
    info_pdf = await extrair_paginas_pdf(arquivo)
    sel = selecionar_paginas_intimacoes(info_pdf["paginas"])
    lotes = sel["lotes"]

    if not lotes:
        raise HTTPException(status_code=400, detail="O documento parece estar vazio ou não possui OCR legível.")

    system_prompt = """
Você é um Analista de Controladoria Jurídica.
Sua tarefa é ler publicações, intimações ou andamentos processuais (marcados com [PÁGINA N]) e extrair metadados crus.

Regras:
1. Identifique o NÚMERO DO PROCESSO.
2. Identifique o TIPO DE ATO JUDICIAL (ex: Apresentar Contestação, Interpor Recurso, Manifestar sobre laudo).
3. Identifique os DIAS DO PRAZO (ex: 15, 5). Responda apenas com o número inteiro.
4. Extraia a DATA DE DISPONIBILIZAÇÃO ou DATA DE PUBLICAÇÃO no formato "DD/MM/YYYY". NÃO tente calcular o fim do prazo.
5. Defina a CRITICIDADE: ALTA (recursos, contestações), MEDIA (manifestações), BAIXA (ciência).

Responda ESTRITAMENTE em JSON seguindo este modelo:
{
  "analise_passo_a_passo": "Pense passo a passo...",
  "alertas": [
    {
      "numero_processo": "0000000-00.0000.0.00.0000",
      "tipo_ato_judicial": "Apresentar Contestação",
      "dias_prazo": 15,
      "data_publicacao": "15/09/2026",
      "criticidade": "ALTA"
    }
  ]
}
"""
    client = _ollama_client()
    semaforo = asyncio.Semaphore(max(1, settings.MAX_CONCORRENCIA_LLM))
    alertas_brutos: List[Dict[str, Any]] = []

    for lote_texto in lotes:
        async with semaforo:
            response = await asyncio.to_thread(
                client.chat,
                model=settings.OLLAMA_CHAT_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": lote_texto},
                ],
                format="json",
                options={"temperature": 0.0, "num_ctx": settings.OLLAMA_NUM_CTX},
            )
        try:
            json_resp = json.loads(response["message"]["content"])
            alertas_lote = json_resp.get("alertas", [])
            if isinstance(alertas_lote, list):
                alertas_brutos.extend(a for a in alertas_lote if isinstance(a, dict))
        except Exception as e:
            logger.error("Erro no parse de prazos em lote: %s", e)

    alertas: List[Dict[str, Any]] = []
    vistos = set()
    for alerta in alertas_brutos:
        chave = (
            str(alerta.get("numero_processo", "")).strip(),
            str(alerta.get("tipo_ato_judicial", "")).strip().lower(),
            str(alerta.get("data_publicacao", "")).strip(),
        )
        if chave in vistos:
            continue
        vistos.add(chave)

        dias_prazo = alerta.get("dias_prazo")
        data_pub_str = alerta.get("data_publicacao")
        if dias_prazo is not None and data_pub_str:
            try:
                data_pub = datetime.strptime(data_pub_str, "%d/%m/%Y").date()
                alerta["data_fatal"] = calcular_prazo_fatal_str(
                    data_publicacao=data_pub,
                    dias_uteis=int(dias_prazo),
                )
            except (ValueError, TypeError):
                alerta["data_fatal"] = "Erro no formato da data"
        else:
            alerta["data_fatal"] = "Dados insuficientes para cálculo"
        alertas.append(alerta)

    duracao_s = time.time() - start_time
    registrar_auditoria(
        usuario["email"],
        usuario["perfil"],
        "prazos",
        "extrair_prazos",
        recurso=arquivo.filename,
        duracao_ms=int(duracao_s * 1000),
    )

    return {
        "status": "concluido",
        "tempo_processamento": duracao_s,
        "total_paginas": info_pdf["total_paginas"],
        "paginas_com_atos": sel["paginas_selecionadas"],
        "paginas_escaneadas": info_pdf["paginas_escaneadas"],
        "paginas_ocr_aplicado": info_pdf.get("paginas_ocr_aplicado", []),
        "resultados": alertas,
    }


@app.get("/datajud/consultar/{cnj}")
async def consultar_datajud_endpoint(
    cnj: str,
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Consulta metadados de capa de processo direto na API do Datajud."""
    inicio = time.time()
    try:
        res = await asyncio.to_thread(consultar_processo_datajud, cnj)
        registrar_auditoria(
            usuario["email"],
            usuario["perfil"],
            "datajud",
            "consultar",
            recurso=cnj,
            duracao_ms=int((time.time() - inicio) * 1000),
        )
        return res
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# --- FILA DE JOBS ASSÍNCRONOS (Para Documentos Massivos 1.000+ Páginas) ---


async def _worker_job_auditoria(
    job_id: str,
    raw_bytes: bytes,
    nome_arquivo: str,
    area_playbook: Optional[str],
    usuario: Dict[str, Any],
) -> None:
    inicio = time.time()
    buffer = io.BytesIO(raw_bytes)
    try:
        await asyncio.to_thread(atualizar_job, job_id, "processando", 5, "Extraindo páginas (pypdfium2/OCR)")
        info_pdf = await asyncio.to_thread(extrair_paginas_pdf_bytes, buffer)
        lotes_info = extrair_lotes_com_paginas(
            info_pdf["paginas"],
            limite_caracteres=settings.AUDITORIA_CHUNK_SIZE,
            overlap=settings.AUDITORIA_CHUNK_OVERLAP,
        )
        if not lotes_info:
            await asyncio.to_thread(
                atualizar_job,
                job_id,
                "falhou",
                100,
                "Falha na leitura",
                None,
                "Documento vazio ou sem texto extraível.",
            )
            return

        system_prompt = _prompt_auditoria(area_playbook=area_playbook)
        client = _ollama_client()
        semaforo = asyncio.Semaphore(max(1, settings.MAX_CONCORRENCIA_LLM))
        todos_alertas: List[Dict[str, Any]] = []
        risco_final = "BAIXO"
        total_lotes = len(lotes_info)

        for i, lote_obj in enumerate(lotes_info):
            progresso = 10 + int(((i + 1) / total_lotes) * 85)
            await asyncio.to_thread(
                atualizar_job,
                job_id,
                "processando",
                progresso,
                f"Auditando lote {i + 1}/{total_lotes}",
            )
            async with semaforo:
                response = await asyncio.to_thread(
                    client.chat,
                    model=settings.OLLAMA_CHAT_MODEL,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": lote_obj["texto"]},
                    ],
                    format="json",
                    options={"temperature": 0.0, "num_ctx": settings.OLLAMA_NUM_CTX},
                )
            try:
                json_resp = json.loads(response["message"]["content"])
                for alerta in json_resp.get("alertas", []) or []:
                    if isinstance(alerta, dict):
                        todos_alertas.append(
                            verificar_grounding_alerta(
                                alerta,
                                lote_obj["texto"],
                                pagina_padrao=lote_obj["pagina_inicio"],
                            )
                        )
                risco_lote = str(json_resp.get("nivel_risco_geral", "BAIXO")).upper()
                niveis_peso = {"BAIXO": 1, "MÉDIO": 2, "MEDIO": 2, "ALTO": 3, "EXTREMO": 4, "CRÍTICO": 4, "CRITICO": 4}
                if niveis_peso.get(risco_lote, 1) > niveis_peso.get(risco_final, 1):
                    risco_final = risco_lote
            except Exception as exc_lote:
                logger.warning("Erro JSON job %s lote %s: %s", job_id, i + 1, exc_lote)

        alertas_unicos = []
        vistos = set()
        for alerta in todos_alertas:
            desc = str(alerta.get("descricao_risco", "")).strip().lower()
            if desc not in vistos:
                vistos.add(desc)
                alertas_unicos.append(alerta)

        resumo = {
            "nome_arquivo": nome_arquivo,
            "nivel_risco_geral": risco_final,
            "total_alertas": len(alertas_unicos),
            "alertas": alertas_unicos,
            "total_paginas": info_pdf["total_paginas"],
            "paginas_lidas": info_pdf["paginas_lidas"],
            "paginas_escaneadas": info_pdf["paginas_escaneadas"],
            "paginas_ocr_aplicado": info_pdf.get("paginas_ocr_aplicado", []),
            "area_playbook": area_playbook,
        }
        await asyncio.to_thread(atualizar_job, job_id, "concluido", 100, "Concluído", resumo, None)
        registrar_auditoria(
            usuario["email"],
            usuario["perfil"],
            "jobs",
            "auditoria_assincrona",
            recurso=nome_arquivo,
            duracao_ms=int((time.time() - inicio) * 1000),
        )
    except Exception as exc:
        logger.error("Erro no job assíncrono %s: %s", job_id, exc)
        await asyncio.to_thread(atualizar_job, job_id, "falhou", 100, "Erro", None, str(exc))
    finally:
        buffer.close()
        del buffer
        del raw_bytes
        gc.collect()


async def _worker_job_autos(
    job_id: str,
    raw_bytes: bytes,
    nome_arquivo: str,
    usuario: Dict[str, Any],
) -> None:
    inicio = time.time()
    buffer = io.BytesIO(raw_bytes)
    try:
        await asyncio.to_thread(atualizar_job, job_id, "processando", 15, "Extraindo páginas e segmentando peças")
        info_pdf = await asyncio.to_thread(extrair_paginas_pdf_bytes, buffer)
        await asyncio.to_thread(atualizar_job, job_id, "processando", 45, "Executando Map-Reduce no Intake")
        resultado = await _executar_resumo_autos_info(info_pdf)
        await asyncio.to_thread(atualizar_job, job_id, "concluido", 100, "Concluído", resultado, None)
        registrar_auditoria(
            usuario["email"],
            usuario["perfil"],
            "jobs",
            "intake_assincrono",
            recurso=nome_arquivo,
            duracao_ms=int((time.time() - inicio) * 1000),
        )
    except Exception as exc:
        logger.error("Erro no job de autos %s: %s", job_id, exc)
        await asyncio.to_thread(atualizar_job, job_id, "falhou", 100, "Erro", None, str(exc))
    finally:
        buffer.close()
        del buffer
        del raw_bytes
        gc.collect()


@app.post("/jobs/contratos/analisar", status_code=202, response_model=RespostaJob)
async def enfileirar_auditoria_contrato(
    arquivo: UploadFile = File(...),
    area_playbook: Optional[str] = Form(None),
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Enfileira auditoria assíncrona de contrato (ideal para PDFs longos sem timeout HTTP)."""
    if not arquivo.filename or not arquivo.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Apenas arquivos PDF são aceitos.")

    raw_bytes = await arquivo.read()
    job = await asyncio.to_thread(criar_job, "auditoria_contrato", usuario["email"], arquivo.filename)
    asyncio.create_task(_worker_job_auditoria(job["id"], raw_bytes, arquivo.filename, area_playbook, usuario))
    return job


@app.post("/jobs/autos/resumir", status_code=202, response_model=RespostaJob)
async def enfileirar_resumo_autos(
    arquivo: UploadFile = File(...),
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Enfileira resumo assíncrono de autos processuais extensos."""
    if not arquivo.filename or not arquivo.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Apenas arquivos PDF são aceitos.")

    raw_bytes = await arquivo.read()
    job = await asyncio.to_thread(criar_job, "resumo_autos", usuario["email"], arquivo.filename)
    asyncio.create_task(_worker_job_autos(job["id"], raw_bytes, arquivo.filename, usuario))
    return job


@app.get("/jobs", response_model=List[RespostaJob])
async def listar_todos_jobs(
    limite: int = Query(30, ge=1, le=200),
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Lista o histórico de jobs de processamento."""
    email_filtro = None if usuario.get("perfil") == "admin" else usuario.get("email")
    return await asyncio.to_thread(listar_jobs, limite, email_filtro)


@app.get("/jobs/{job_id}", response_model=RespostaJob)
async def consultar_job(
    job_id: str,
    usuario: Dict[str, Any] = Depends(obter_usuario_atual),
):
    """Consulta o status, progresso e resultado de um job assíncrono."""
    job = await asyncio.to_thread(obter_job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    if usuario.get("perfil") != "admin" and job["usuario_email"] != usuario.get("email"):
        raise HTTPException(status_code=403, detail="Acesso negado a este job.")
    return job
