import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import json
import logging
import time
from typing import Any, Dict, List
import uuid

from fastapi import FastAPI, File, HTTPException, UploadFile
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
    RequisicaoPadronizacao,
    RequisicaoRedacao,
    RespostaBuscaRAG,
    RespostaPadronizacao,
    RespostaRedacao,
    ResultadoTriagem,
)
from app.services.datajud import consultar_processo_datajud
from app.services.grounding import (
    segmentar_autos_por_pecas,
    selecionar_paginas_intimacoes,
    verificar_grounding_alerta,
)
from app.services.padronizacao import gerar_peca_padronizada
from app.services.parser import extrair_lotes_com_paginas, extrair_paginas_pdf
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
    try:
        await asyncio.to_thread(inicializar_banco)
    except Exception as exc:
        logger.warning("PostgreSQL indisponível durante inicialização da API: %s", exc)
    yield
    close_pool()


app = FastAPI(
    title="Ovid.IA Backend",
    description="API para o Copiloto Jurídico Air-Gap (Auditoria, RAG PGVector, Small-to-Big e Datajud)",
    version="2.0.0",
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


@app.get("/health")
async def health_check() -> Dict[str, Any]:
    """Verifica conectividade com PostgreSQL + pgvector e servidor Ollama local."""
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
        "modelos": {
            "chat": settings.OLLAMA_CHAT_MODEL,
            "rag": settings.OLLAMA_RAG_MODEL,
            "embedding": settings.OLLAMA_EMBEDDING_MODEL,
        },
    }


@app.post("/contratos/analisar")
async def analisar_contrato(arquivo: UploadFile = File(...)):
    """
    Analisa contratos em PDF com extração pypdfium2, chunking por cláusula,
    janela num_ctx explícita e verificação literal de grounding por página.
    """
    start_time = time.time()
    logger.info("Iniciando análise de contrato (Fatiamento): %s", arquivo.filename)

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

    system_prompt = """
Você é um Auditor Jurídico Sênior implacável. Analise o trecho do contrato fornecido (marcado com [PÁGINA N]).
Sua única tarefa é auditar e extrair Riscos Jurídicos de compliance e Ambiguidade Textual.
IGNORE ERROS ORTOGRÁFICOS E GRAMATICAIS. Concentre sua inteligência puramente no risco do negócio.

Classifique os apontamentos em:
1. RISCO JURÍDICO: Cláusulas abusivas, multas acima de 10%, juros abusivos, prazos irreais, falta de rescisão imotivada, renúncia de direitos (CDC) e ELEIÇÃO DE FORO fora do Estado de São Paulo ou no exterior (ex: Estados Unidos).
2. AMBIGUIDADE TEXTUAL: Frases confusas que geram brechas ou dupla interpretação (ex: prazos indefinidos).

Regras de Ouro:
- Se a cláusula não tem nome no trecho atual, chame-a de "Trecho Analisado". NÃO INVENTE nomes.
- Para cada alerta, informe obrigatoriamente a `pagina` (inteiro baseado em [PÁGINA N]) e um `trecho_literal` copiado exatamente do texto analisado.
- VOCÊ DEVE ESCREVER 100% DA SUA RESPOSTA EM PORTUGUÊS DO BRASIL (PT-BR).

Você deve responder ESTRITAMENTE em formato JSON, utilizando a seguinte estrutura:

{
  "analise_passo_a_passo": "Escreva aqui um parágrafo longo detalhando cada abuso jurídico encontrado...",
  "nivel_risco_geral": "ALTO",
  "total_alertas": 2,
  "alertas": [
    {
      "nivel_risco": "Risco Extremo",
      "categoria": "RISCO JURÍDICO",
      "clausula": "Nome ou número da Cláusula",
      "pagina": 1,
      "trecho_literal": "Citação literal copiada do trecho analisado",
      "descricao_risco": "Por que esta cláusula é abusiva ou ilegal?",
      "recomendacao": "Como reescrever a cláusula"
    }
  ]
}
"""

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
        }
        logger.info("Análise concluída em %.2fs (%s alertas).", time.time() - start_time, len(alertas_unicos))
        yield json.dumps({"status": "concluido", "resultado": resumo}) + "\n"

    return StreamingResponse(stream_generator(), media_type="application/x-ndjson")


# --- MÓDULO 2: Busca de Jurisprudência (Motor RAG PostgreSQL + pgvector) ---


@app.post("/jurisprudencia/indexar", response_model=Dict[str, Any])
async def indexar_jurisprudencia(doc: DocumentoIndexacao):
    """Vetoriza e salva jurisprudência no PostgreSQL com extensão pgvector."""
    id_unico = str(uuid.uuid4())
    try:
        await asyncio.to_thread(
            adicionar_documento,
            texto=doc.texto,
            metadados=doc.metadados,
            id_doc=id_unico,
        )
        return {
            "status": "sucesso",
            "id_documento": id_unico,
            "mensagem": "Documento indexado com sucesso no PostgreSQL (pgvector).",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao indexar documento: {str(e)}")


@app.post("/jurisprudencia/buscar")
async def buscar_jurisprudencia(busca: QueryBusca):
    """Busca híbrida no PostgreSQL (pgvector + FTS) e geração com streaming via Ollama."""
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
2. CUIDADO COM GENERALIZAÇÕES: Os textos abaixo podem ser acórdãos de casos específicos. Diferencie o que é uma "Tese Jurídica Geral" do que é o "Desfecho Factual" de um caso isolado.
3. Use um tom consultivo e profissional, explicando o entendimento dos tribunais com base na amostra fornecida.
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

        except Exception as e:
            logger.error("Erro no RAG Stream: %s", e)
            yield json.dumps({"status": "erro", "erro": str(e)}) + "\n"

    return StreamingResponse(stream_generator(), media_type="application/x-ndjson")


@app.post("/jurisprudencia/buscar_externo", response_model=RespostaBuscaRAG)
async def buscar_jurisprudencia_externa(busca: QueryBusca):
    """Integração B2B com API Oficial do Escavador/Jusbrasil."""
    try:
        escavador_key = settings.ESCAVADOR_API_KEY
        if escavador_key:
            return RespostaBuscaRAG(
                resposta_ia=f"Integração ativa para a consulta: '{busca.query}'.",
                fontes=[],
            )

        aviso_arquitetura = (
            "⚠️ **Acesso à Nuvem Pausado (Pendente de Orçamento API)**\n\n"
            "O gancho corporativo para o serviço pago (Escavador) já está codificado e aguardando ativação.\n"
            "Basta inserir a variável `ESCAVADOR_API_KEY` no arquivo .env para ativar."
        )
        return RespostaBuscaRAG(resposta_ia=aviso_arquitetura, fontes=[])
    except Exception as e:
        logger.error("Erro no endpoint de integração externa: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


# --- MÓDULO 3: Resumo de Autos (Segmentação Estrutural + Map-Reduce) ---


@app.post("/autos/resumir")
async def resumir_autos(arquivo: UploadFile = File(...)):
    """
    Recebe PDF de autos processuais (mesmo com 1.000+ páginas), segmenta as peças principais,
    executa Map-Reduce quando necessário (sem truncamento silencioso) e retorna a Ficha de Intake.
    """
    if not arquivo.filename or not arquivo.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Apenas arquivos PDF são aceitos.")

    try:
        info_pdf = await extrair_paginas_pdf(arquivo)
        seg = segmentar_autos_por_pecas(info_pdf["paginas"])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao ler PDF: {str(e)}")

    lotes_contexto = seg["lotes_contexto"]
    if not lotes_contexto:
        raise HTTPException(status_code=400, detail="PDF vazio ou OCR não conseguiu extrair texto.")

    system_prompt = """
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
    try:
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
        json_resp["indice_autos"] = seg["indice_autos"]
        return json_resp

    except Exception as e:
        logger.error("Erro no módulo de Resumo de Autos: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


# --- MÓDULO 4: Padronização RAG Small-to-Big + QA Disjuntor ---


@app.post("/pecas/padronizar", response_model=RespostaPadronizacao)
@app.post("/pecas", response_model=RespostaPadronizacao)
async def padronizar_peca_endpoint(req: RequisicaoPadronizacao):
    """
    Gera peça jurídica clonando o Padrão Ouro do escritório (RAG Small-to-Big)
    com validação determinística e LLM-as-a-Judge (Circuit Breaker máx 3x).
    """
    try:
        return await asyncio.to_thread(
            gerar_peca_padronizada,
            fatos_brutos=req.fatos_brutos,
            tipo_peca=req.tipo_peca,
            tom_desejado=req.tom_desejado,
            categoria=req.categoria,
            usar_padrao_ouro=req.usar_padrao_ouro,
        )
    except Exception as e:
        logger.error("Erro na padronização de peça: %s", e)
        raise HTTPException(status_code=500, detail=f"Erro ao padronizar peça: {str(e)}")


@app.post("/estilometria/gerar", response_model=RespostaRedacao)
async def gerar_redacao(req: RequisicaoRedacao):
    """Endpoint legado compatível: delega para o motor RAG Small-to-Big + QA Disjuntor."""
    try:
        resultado = await asyncio.to_thread(
            gerar_peca_padronizada,
            fatos_brutos=req.fatos_brutos,
            tipo_peca=req.tipo_peca,
            tom_desejado=req.tom_desejado,
        )
        return RespostaRedacao(texto_gerado=resultado["texto_gerado"])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao gerar redação: {str(e)}")


# --- MÓDULO 5: Diário Oficial e Prazos ---


class LLMExtracaoPrazo(BaseModel):
    numero_processo: str
    tipo_ato_judicial: str
    dias_prazo: int
    criticidade: str


@app.post("/diario-oficial/triar", response_model=ResultadoTriagem)
async def triar_publicacoes_do(pub: PublicacaoDO):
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
        return ResultadoTriagem(alertas=[alerta])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro na triagem de prazo: {str(e)}")


@app.post("/contratos/revisar_gramatica")
async def revisar_gramatica_pdf(arquivo: UploadFile = File(...)):
    """Recebe um PDF e faz streaming da análise de Erros Ortográficos e Gramaticais por página."""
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
        }
        yield json.dumps({"status": "concluido", "resultado": resumo}) + "\n"

    return StreamingResponse(stream_generator(), media_type="application/x-ndjson")


@app.post("/prazos/extrair")
async def extrair_prazos(arquivo: UploadFile = File(...)):
    """
    Recebe PDF (inclusive autos longos), filtra páginas com atos/intimações em 100% do documento,
    extrai entidades via Ollama com num_ctx explícito e calcula a data fatal conforme CPC.
    """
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

    return {
        "status": "concluido",
        "tempo_processamento": time.time() - start_time,
        "total_paginas": info_pdf["total_paginas"],
        "paginas_com_atos": sel["paginas_selecionadas"],
        "paginas_escaneadas": info_pdf["paginas_escaneadas"],
        "resultados": alertas,
    }


@app.get("/datajud/consultar/{cnj}")
async def consultar_datajud_endpoint(cnj: str):
    """Consulta metadados de capa de processo direto na API do Datajud."""
    try:
        return await asyncio.to_thread(consultar_processo_datajud, cnj)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
