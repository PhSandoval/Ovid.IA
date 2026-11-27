import re
from typing import Any, Dict

REGEX_CNJ = r"\b\d{7}[-]?\d{2}[.]?(\d{4})[.]?\d[.]?\d{2}[.]?\d{4}\b"

CATEGORIAS = {
    "Contencioso Cível e Tributário": [
        "ação", "acao", "processo", "impugnação", "notificação",
        "notificacao", "itbi", "monitória", "monitoria", "contestação",
    ],
    "Direito Societário e M&A": [
        "ata", "acordo de propriet", "acordo de sócio", "empresa",
        "permuta", "quotas", "empreendimentos", "locadora", "sociedade", "societário",
    ],
    "Direito Imobiliário e Rural": [
        "sítio", "sitio", "fazenda", "venda", "locação",
        "locacao", "imóvel", "imovel", "retificação", "iptu",
    ],
    "Planejamento Sucessório e Família": [
        "inventário", "inventario", "pacto", "doação",
        "doacao", "sucessório", "sucessorio",
    ],
    "Contratos e Consultivo": [
        "contrato", "compra e venda", "blindagem", "parecer", "aditivo",
    ],
    "Trabalhista": ["trabalhista", "rh", "reclamação"],
}

TIPOS_DOC = {
    "Ata": ["ata ", "ata_"],
    "Contrato Social": ["contrato social"],
    "Distrato": ["distrato"],
    "Acordo de Sócios/Proprietários": ["acordo de propriet", "acordo de sócio"],
    "Contrato/Instrumento": ["contrato", "instrumento", "aditivo"],
    "Petição Inicial": ["ação ", "acao ", "inicial", "petição"],
    "Contestação": ["contestação", "contestacao"],
    "Notificação": ["notificação", "notificacao", "pedido de explicações"],
    "Recurso": ["apelação", "agravo", "recurso", "embargos"],
    "Manifestação/Impugnação": ["manifestação", "impugnação", "manifestacao"],
    "Documento Pessoal/Procuração": ["procuração", "rg", "cnh", "cidadania", "certidão", "pessoal"],
}


def extrair_partes(nome_arquivo: str) -> str:
    """Extrai prováveis partes envolvidas a partir do padrão 'A x B' / 'A vs B'."""
    match = re.search(r"(.+?)\s+(x|vs|-)\s+(.+)", nome_arquivo or "", flags=re.IGNORECASE)
    if match:
        return f"{match.group(1).strip()} x {match.group(3).split('.')[0].strip()}"
    return "N/A"


def classificar_documento(caminho_relativo: str, nome_arquivo: str) -> Dict[str, Any]:
    """
    Classifica um documento jurídico a partir do caminho relativo (ou pasta) e nome do arquivo,
    retornando metadados padronizados para indexação e pré-filtro no PostgreSQL.
    """
    alvo_lower = f"{caminho_relativo or ''} {nome_arquivo or ''}".lower()

    match_cnj = re.search(REGEX_CNJ, alvo_lower)
    cnj = match_cnj.group(0) if match_cnj else "N/A"

    ano_doc = "N/A"
    if match_cnj:
        ano_doc = match_cnj.group(1)
    else:
        match_ano = re.search(r"\b(19\d{2}|20\d{2})\b", alvo_lower)
        if match_ano:
            ano_doc = match_ano.group(1)

    categoria = "Diversos / Pessoais"
    for cat, keywords in CATEGORIAS.items():
        if any(kw in alvo_lower for kw in keywords):
            categoria = cat
            break

    tipo_doc = "Outros"
    for tipo, keywords in TIPOS_DOC.items():
        if any(kw in alvo_lower for kw in keywords):
            tipo_doc = tipo
            break

    padrao_ouro = any(
        kw in alvo_lower
        for kw in ["assinado", "final", "protocolado", "homologado", "sentença", "padrao_ouro"]
    )

    return {
        "categoria": categoria,
        "tipo_documento": tipo_doc,
        "numero_cnj": cnj,
        "ano_documento": ano_doc,
        "status_padrao_ouro": padrao_ouro,
        "partes_envolvidas": extrair_partes(nome_arquivo),
    }
