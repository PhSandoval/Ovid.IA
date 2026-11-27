from datetime import datetime
import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional
import ollama

from app.config import settings

logger = logging.getLogger(__name__)

REGEX_CNPJ = re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b")
REGEX_CPF = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
REGEX_CNJ_FORMATADO = re.compile(r"\b\d{7}-\d{2}\.\d{4}\.(\d)\.\d{2}\.\d{4}\b")
REGEX_DATA = re.compile(r"\b\d{2}/\d{2}/\d{4}\b")
REGEX_PLACEHOLDERS = re.compile(
    r"(\[(?:INSERIR|PREENCHER|COMPLETAR|SEU|NOME)[^\]]*\]|\{\{[^}]+\}\}|\bXXXX+\b|\bTODO\b)",
    re.IGNORECASE,
)


def validar_cpf(cpf: str) -> bool:
    """Valida CPF pelos dígitos verificadores (Mod-11)."""
    digitos = re.sub(r"\D", "", cpf or "")
    if len(digitos) != 11 or len(set(digitos)) == 1:
        return False

    soma1 = sum(int(digitos[i]) * (10 - i) for i in range(9))
    dv1 = (soma1 * 10) % 11
    dv1 = 0 if dv1 == 10 else dv1

    soma2 = sum(int(digitos[i]) * (11 - i) for i in range(10))
    dv2 = (soma2 * 10) % 11
    dv2 = 0 if dv2 == 10 else dv2

    return digitos[-2:] == f"{dv1}{dv2}"


def validar_cnpj(cnpj: str) -> bool:
    """Valida CNPJ pelos dígitos verificadores (Mod-11)."""
    digitos = re.sub(r"\D", "", cnpj or "")
    if len(digitos) != 14 or len(set(digitos)) == 1:
        return False

    pesos1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    pesos2 = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]

    resto1 = sum(int(digitos[i]) * pesos1[i] for i in range(12)) % 11
    dv1 = 0 if resto1 < 2 else 11 - resto1

    resto2 = sum(int(digitos[i]) * pesos2[i] for i in range(13)) % 11
    dv2 = 0 if resto2 < 2 else 11 - resto2

    return digitos[-2:] == f"{dv1}{dv2}"


def validar_deterministico(texto: str) -> List[str]:
    """
    Executa validações determinísticas (hard rules) sobre a peça gerada:
    tamanho mínimo, dígitos verificadores de CPF/CNPJ, segmento CNJ, datas válidas e placeholders.
    """
    erros: List[str] = []
    conteudo = (texto or "").strip()

    if len(conteudo) < 100:
        erros.append("Texto gerado vazio ou muito curto (menos de 100 caracteres).")
        return erros

    for cnpj in REGEX_CNPJ.findall(conteudo):
        if not validar_cnpj(cnpj):
            erros.append(f"CNPJ com dígito verificador inválido: {cnpj}")

    for cpf in REGEX_CPF.findall(conteudo):
        if not validar_cpf(cpf):
            erros.append(f"CPF com dígito verificador inválido: {cpf}")

    for match in REGEX_CNJ_FORMATADO.finditer(conteudo):
        segmento_j = match.group(1)
        if segmento_j not in {"1", "2", "3", "4", "5", "6", "7", "8", "9"}:
            erros.append(f"Número CNJ com segmento de justiça inválido: {match.group(0)}")

    for data_str in REGEX_DATA.findall(conteudo):
        try:
            datetime.strptime(data_str, "%d/%m/%Y")
        except ValueError:
            erros.append(f"Data inválida detectada no texto: {data_str}")

    placeholders = REGEX_PLACEHOLDERS.findall(conteudo)
    if placeholders:
        unicos = sorted(set(placeholders))
        erros.append(f"Placeholders não preenchidos detectados: {', '.join(unicos)}")

    return erros


def avaliar_semantico_llm(
    rascunho: str,
    fatos_brutos: str,
    tipo_peca: str,
    referencia_ouro: str,
) -> Dict[str, Any]:
    """
    Avaliação semântica (LLM-as-a-Judge) executada localmente no Ollama.
    """
    system_prompt = """
Você é um Revisor Jurídico Sênior (LLM-as-a-Judge) responsável pelo Controle de Qualidade do Ovid.IA.
Avalie se a peça jurídica gerada:
1. É coerente com os fatos informados pelo usuário (sem inventar partes, valores ou provas inexistentes).
2. Segue a estrutura formal esperada para o tipo de peça solicitado e o padrão de referência.
3. Está redigida em português jurídico culto e completo.

Responda ESTRITAMENTE em JSON com esta estrutura:
{
  "aprovado": true,
  "pontuacao": 90,
  "problemas": [],
  "sugestoes_correcao": ""
}
"""
    user_prompt = (
        f"TIPO DE PEÇA: {tipo_peca}\n\n"
        f"FATOS ORIGINAIS:\n{fatos_brutos}\n\n"
        f"REFERÊNCIA DE ESTILO (RESUMO):\n{(referencia_ouro or '')[:2500]}\n\n"
        f"RASCUNHO GERADO PARA AUDITORIA:\n{rascunho}"
    )

    try:
        client = ollama.Client(host=settings.OLLAMA_BASE_URL, timeout=settings.OLLAMA_TIMEOUT)
        resp = client.chat(
            model=settings.OLLAMA_JUDGE_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            format="json",
            options={"temperature": 0.0, "num_ctx": settings.OLLAMA_NUM_CTX},
        )
        dados = json.loads(resp["message"]["content"])
        problemas = dados.get("problemas") or []
        if not isinstance(problemas, list):
            problemas = [str(problemas)]
        pontuacao_raw = dados.get("pontuacao", 0)
        try:
            pontuacao = int(pontuacao_raw)
        except (TypeError, ValueError):
            pontuacao = 0
        return {
            "aprovado": bool(dados.get("aprovado", False)),
            "pontuacao": max(0, min(100, pontuacao)),
            "problemas": [str(p) for p in problemas if str(p).strip()],
            "sugestoes_correcao": str(dados.get("sugestoes_correcao") or ""),
        }
    except Exception as exc:
        logger.warning("Falha na avaliação semântica do LLM-as-a-Judge: %s", exc)
        return {
            "aprovado": False,
            "pontuacao": 0,
            "problemas": [f"Falha ao executar avaliador semântico: {exc}"],
            "sugestoes_correcao": "Regerar a peça garantindo completude estrutural e JSON válido no QA.",
        }


def executar_com_disjuntor(
    gerador_fn: Callable[[Optional[str]], str],
    fatos_brutos: str,
    tipo_peca: str,
    referencia_ouro: str,
    max_tentativas: Optional[int] = None,
    avaliar_llm_fn: Optional[Callable[[str, str, str, str], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Executa geração com loop de autocorreção e Circuit Breaker (máximo de N tentativas).
    """
    limite = max_tentativas if max_tentativas is not None else settings.QA_MAX_RETRIES
    limite = max(1, limite)
    juiz_fn = avaliar_llm_fn or avaliar_semantico_llm

    feedback_anterior: Optional[str] = None
    historico: List[Dict[str, Any]] = []
    ultimo_rascunho = ""
    ultima_pontuacao = 0
    ultimos_alertas: List[str] = []

    for tentativa in range(1, limite + 1):
        rascunho = gerador_fn(feedback_anterior)
        ultimo_rascunho = rascunho

        erros_det = validar_deterministico(rascunho)
        avaliacao_sem = juiz_fn(rascunho, fatos_brutos, tipo_peca, referencia_ouro)

        problemas_sem = avaliacao_sem.get("problemas") or []
        pontuacao = int(avaliacao_sem.get("pontuacao", 0))
        aprovado_sem = bool(avaliacao_sem.get("aprovado", False))
        sugestoes = str(avaliacao_sem.get("sugestoes_correcao") or "").strip()

        todos_alertas = list(erros_det) + [str(p) for p in problemas_sem]
        aprovado_geral = (len(erros_det) == 0) and aprovado_sem

        historico.append(
            {
                "tentativa": tentativa,
                "aprovado": aprovado_geral,
                "pontuacao": pontuacao,
                "erros_deterministicos": erros_det,
                "problemas_semanticos": problemas_sem,
                "sugestoes_correcao": sugestoes,
            }
        )

        ultima_pontuacao = pontuacao
        ultimos_alertas = todos_alertas

        if aprovado_geral:
            return {
                "status": "aprovado",
                "texto_final": rascunho,
                "tentativas": tentativa,
                "pontuacao": pontuacao,
                "alertas_pendentes": [],
                "historico_tentativas": historico,
            }

        partes_feedback = []
        if todos_alertas:
            partes_feedback.append("Erros encontrados:\n- " + "\n- ".join(todos_alertas))
        if sugestoes:
            partes_feedback.append(f"Sugestões de correção:\n{sugestoes}")
        feedback_anterior = "\n\n".join(partes_feedback) or "Corrija estrutura e consistência factual."

    return {
        "status": "revisao_humana_necessaria",
        "texto_final": ultimo_rascunho,
        "tentativas": limite,
        "pontuacao": ultima_pontuacao,
        "alertas_pendentes": ultimos_alertas,
        "historico_tentativas": historico,
    }
