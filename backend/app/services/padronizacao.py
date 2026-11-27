import gc
import logging
from typing import Any, Dict, List, Optional
import ollama

from app.config import settings
from app.services.onedrive_service import (
    baixar_arquivo_memoria,
    credenciais_onedrive_configuradas,
)
from app.services.parser import extrair_texto_bytes
from app.services.qa_circuit_breaker import executar_com_disjuntor
from app.services.vector_db import buscar_similaridade

logger = logging.getLogger(__name__)


def _obter_padrao_ouro(
    resultados_rag: List[Dict[str, Any]],
    usar_padrao_ouro: bool,
) -> tuple[str, str, Optional[str]]:
    """
    Aplica a etapa Small-to-Big: se o melhor precedente possuir onedrive_item_id
    e credenciais estiverem configuradas, baixa o documento completo em RAM.
    """
    if not resultados_rag:
        return (
            "Nenhum precedente específico encontrado na base. Utilize a estrutura processual padrão do CPC.",
            "sem_precedente",
            None,
        )

    melhor = resultados_rag[0]
    metadados = melhor.get("metadados") or {}
    item_id = metadados.get("onedrive_item_id")
    nome_arquivo = metadados.get("nome_arquivo") or item_id

    if usar_padrao_ouro and item_id and credenciais_onedrive_configuradas():
        buffer_memoria = None
        try:
            buffer_memoria = baixar_arquivo_memoria(item_id)
            texto_integral = extrair_texto_bytes(
                buffer_memoria,
                buffer_memoria.name,
                max_pages=settings.PADRAO_OURO_MAX_PAGES,
            )
            if texto_integral.strip():
                return texto_integral, "onedrive_full_document", nome_arquivo
        except Exception as exc:
            logger.warning(
                "Não foi possível baixar o Padrão Ouro completo (%s) do OneDrive; "
                "usando trechos do pgvector como fallback: %s",
                item_id,
                exc,
            )
        finally:
            if buffer_memoria is not None:
                buffer_memoria.close()
                del buffer_memoria
                gc.collect()

    trechos = "\n\n---\n\n".join(r.get("texto_recuperado", "") for r in resultados_rag)
    return trechos, "trechos_pgvector", nome_arquivo


def gerar_peca_padronizada(
    fatos_brutos: str,
    tipo_peca: str,
    tom_desejado: str = "Formal Jurídico",
    categoria: Optional[str] = None,
    usar_padrao_ouro: bool = True,
    max_tentativas: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Orquestra o RAG Small-to-Big + QA Circuit Breaker:
    1. Busca híbrida no pgvector (com pré-filtro opcional por categoria em JSONB).
    2. Download integral em RAM do Padrão Ouro via OneDrive Graph API (quando disponível).
    3. Geração da peça pelo Ollama local + validação determinística e semântica (máx 3x).
    """
    query_busca = f"{tipo_peca}: {fatos_brutos}"
    filtros = {"categoria": categoria} if categoria else None

    resultados = buscar_similaridade(
        query=query_busca,
        limite=3,
        filtros_metadados=filtros,
        hibrida=True,
    )
    if not resultados and filtros:
        resultados = buscar_similaridade(
            query=query_busca,
            limite=3,
            filtros_metadados=None,
            hibrida=True,
        )

    referencia_ouro, origem_padrao, documento_ref = _obter_padrao_ouro(
        resultados_rag=resultados,
        usar_padrao_ouro=usar_padrao_ouro,
    )

    def gerador_fn(feedback_anterior: Optional[str]) -> str:
        system_prompt = f"""
Você é um Advogado Sênior especialista em redação jurídica do escritório.
Sua tarefa é redigir uma peça jurídica completa do tipo "{tipo_peca}", utilizando o tom "{tom_desejado}".
Clone a estrutura formal, endereçamento, vocabulário técnico e organização do Padrão Ouro abaixo,
adaptando integralmente para os fatos informados pelo usuário.
NÃO deixe placeholders como [INSERIR], {{{{campo}}}} ou XXXX no texto; se algum dado não foi informado, use redação jurídica adequada sem inventar CPFs/CNPJs falsos.

PADRÃO OURO DE REFERÊNCIA ({origem_padrao}):
{referencia_ouro[:settings.PADRAO_OURO_MAX_CHARS]}
"""
        user_msg = f"FATOS DO CASO:\n{fatos_brutos}\n\nRedija a peça completa."
        if feedback_anterior:
            user_msg += (
                "\n\nATENÇÃO — A AUDITORIA DE QUALIDADE REPROVOU A VERSÃO ANTERIOR.\n"
                f"Corrija obrigatoriamente todos os apontamentos abaixo:\n{feedback_anterior}"
            )

        client = ollama.Client(host=settings.OLLAMA_BASE_URL, timeout=settings.OLLAMA_TIMEOUT)
        response = client.chat(
            model=settings.OLLAMA_CHAT_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_msg},
            ],
            options={"temperature": 0.1, "num_ctx": settings.OLLAMA_NUM_CTX},
        )
        return response["message"]["content"]

    relatorio_qa = executar_com_disjuntor(
        gerador_fn=gerador_fn,
        fatos_brutos=fatos_brutos,
        tipo_peca=tipo_peca,
        referencia_ouro=referencia_ouro,
        max_tentativas=max_tentativas,
    )

    return {
        "texto_gerado": relatorio_qa["texto_final"],
        "origem_padrao_ouro": origem_padrao,
        "documento_referencia": documento_ref,
        "relatorio_qa": {
            "status": relatorio_qa["status"],
            "tentativas": relatorio_qa["tentativas"],
            "pontuacao": relatorio_qa["pontuacao"],
            "alertas_pendentes": relatorio_qa["alertas_pendentes"],
            "historico_tentativas": relatorio_qa["historico_tentativas"],
        },
    }
