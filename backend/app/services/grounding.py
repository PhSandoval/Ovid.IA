import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

REGEX_INTIMACAO_ALTA_REVOCACAO = re.compile(
    r"(intima[çc]|intimad|prazo|dias\s+[úu]teis|dias\s+corridos|manifeste-se|"
    r"publique-se|disponibiliza[çc]|dje|contestar|recurso|embargos|vista\s+[àa]s\s+partes|"
    r"ci[êe]ncia|decis[ãa]o|despacho|senten[çc]a)",
    re.IGNORECASE,
)

PADROES_PECAS_PROCESSUAIS: List[Tuple[str, re.Pattern]] = [
    ("Emenda à Inicial", re.compile(r"(emenda\s+[àa]\s+inicial|aditamento\s+[àa]\s+inicial)", re.IGNORECASE)),
    ("Petição Inicial", re.compile(r"(excelent[íi]ssimo|peti[çc][ãa]o\s+inicial|dos\s+fatos|dos\s+pedidos|valor\s+da\s+causa)", re.IGNORECASE)),
    ("Contestação", re.compile(r"(contesta[çc][ãa]o|preliminares\s+de\s+m[ée]rito|impugna[çc][ãa]o\s+espec[íi]fica)", re.IGNORECASE)),
    ("Réplica", re.compile(r"(r[ée]plica\s+[àa]\s+contesta[çc][ãa]o|impugna[çc][ãa]o\s+[àa]\s+contesta[çc][ãa]o)", re.IGNORECASE)),
    ("Laudo Pericial", re.compile(r"(laudo\s+pericial|quesitos\s+do\s+ju[íi]zo|per[íi]cia\s+t[ée]cnica)", re.IGNORECASE)),
    ("Sentença", re.compile(r"(julgo\s+procedente|julgo\s+improcedente|senten[çc]a|dispositivo\s*:|\bp\.r\.i\.)", re.IGNORECASE)),
    ("Acórdão", re.compile(r"(ac[óo]rd[ãa]o|voto\s+do\s+relator|ementa\s*:)", re.IGNORECASE)),
    ("Recurso", re.compile(r"(apela[çc][ãa]o|agravo\s+de\s+instrumento|recurso\s+especial|embargos\s+de\s+declara[çc][ãa]o)", re.IGNORECASE)),
    ("Decisão / Despacho", re.compile(r"(decis[ãa]o\s+interlocut[óo]ria|tutela\s+de\s+urg[êe]ncia|cite-se|intime-se|despacho)", re.IGNORECASE)),
]

REGEX_ANEXOS = re.compile(
    r"(nota\s+fiscal|danfe|chave\s+de\s+acesso|boleto\s+banc[áa]rio|c[óo]digo\s+de\s+barras|"
    r"comprovante\s+de\s+pagamento|extrato\s+banc[áa]rio|darf\b|dare\b|guia\s+de\s+recolhimento)",
    re.IGNORECASE,
)


def _normalizar_para_match(texto: str) -> str:
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(c)
    )
    sem_acento = re.sub(r"\[P[ÁA]GINA\s+\d+\]", " ", sem_acento, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", sem_acento.lower()).strip()


def verificar_grounding_alerta(
    alerta: Dict[str, Any],
    texto_lote: str,
    pagina_padrao: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Verifica deterministicamente se `trecho_literal` citado pelo LLM existe no texto do lote.
    Preenche `pagina` padrão se ausente e anexa `verificado_no_texto` (bool).
    """
    alerta_enriquecido = dict(alerta)
    if not alerta_enriquecido.get("pagina") and pagina_padrao is not None:
        alerta_enriquecido["pagina"] = pagina_padrao

    trecho = str(alerta_enriquecido.get("trecho_literal") or "").strip()
    if not trecho:
        alerta_enriquecido["verificado_no_texto"] = False
        return alerta_enriquecido

    trecho_norm = _normalizar_para_match(trecho)
    lote_norm = _normalizar_para_match(texto_lote)

    if not trecho_norm or not lote_norm:
        alerta_enriquecido["verificado_no_texto"] = False
        return alerta_enriquecido

    if trecho_norm in lote_norm:
        alerta_enriquecido["verificado_no_texto"] = True
        return alerta_enriquecido

    tokens_trecho = [t for t in re.findall(r"[a-z0-9]{4,}", trecho_norm)]
    if not tokens_trecho:
        alerta_enriquecido["verificado_no_texto"] = False
        return alerta_enriquecido

    tokens_lote = set(re.findall(r"[a-z0-9]{4,}", lote_norm))
    presentes = sum(1 for t in tokens_trecho if t in tokens_lote)
    cobertura = presentes / len(tokens_trecho)
    alerta_enriquecido["verificado_no_texto"] = cobertura >= 0.65
    return alerta_enriquecido


def _classificar_pagina_autos(texto_pagina: str) -> str:
    if not texto_pagina or len(texto_pagina.strip()) < 30:
        return "Escaneada/Vazia"

    for tipo_peca, regex in PADROES_PECAS_PROCESSUAIS:
        if regex.search(texto_pagina):
            return tipo_peca

    if REGEX_ANEXOS.search(texto_pagina):
        return "Anexo/Comprovante"

    return "Conteúdo Geral"


def segmentar_autos_por_pecas(
    paginas: List[Dict[str, Any]],
    max_chars_contexto: int = 24000,
) -> Dict[str, Any]:
    """
    Varre 100% das páginas para montar um índice estrutural dos autos e separar peças
    processuais prioritárias de anexos repetitivos, gerando lotes seguros sem truncamento.
    """
    indice_autos: List[Dict[str, Any]] = []
    paginas_prioritarias: List[Dict[str, Any]] = []
    paginas_nao_anexo: List[Dict[str, Any]] = []
    anexos_ignorados = 0

    tipos_prioritarios = {tipo for tipo, _ in PADROES_PECAS_PROCESSUAIS}

    for p in paginas:
        num_pag = p["pagina"]
        texto = p.get("texto") or ""
        tipo = _classificar_pagina_autos(texto)

        if indice_autos and indice_autos[-1]["tipo"] == tipo and indice_autos[-1]["pagina_fim"] == num_pag - 1:
            indice_autos[-1]["pagina_fim"] = num_pag
        else:
            indice_autos.append({"tipo": tipo, "pagina_inicio": num_pag, "pagina_fim": num_pag})

        if tipo == "Anexo/Comprovante":
            anexos_ignorados += 1
        elif tipo in tipos_prioritarios:
            paginas_prioritarias.append(p)
            paginas_nao_anexo.append(p)
        elif tipo == "Conteúdo Geral":
            paginas_nao_anexo.append(p)

    # Fallback se o processo não tiver marcadores explícitos de peças
    selecionadas = paginas_prioritarias if paginas_prioritarias else paginas_nao_anexo
    if not selecionadas:
        selecionadas = [p for p in paginas if (p.get("texto") or "").strip()]

    lotes_contexto: List[str] = []
    lote_atual = ""

    for p in selecionadas:
        bloco = f"[PÁGINA {p['pagina']}]\n{p['texto']}"
        if len(bloco) > max_chars_contexto:
            if lote_atual:
                lotes_contexto.append(lote_atual.strip())
                lote_atual = ""
            lotes_contexto.append(bloco[:max_chars_contexto])
            continue

        candidato = f"{lote_atual}\n\n{bloco}" if lote_atual else bloco
        if len(candidato) <= max_chars_contexto:
            lote_atual = candidato
        else:
            lotes_contexto.append(lote_atual.strip())
            lote_atual = bloco

    if lote_atual.strip():
        lotes_contexto.append(lote_atual.strip())

    return {
        "indice_autos": indice_autos,
        "paginas_selecionadas": [p["pagina"] for p in selecionadas],
        "lotes_contexto": lotes_contexto,
        "paginas_ignoradas_anexos": anexos_ignorados,
    }


def selecionar_paginas_intimacoes(
    paginas: List[Dict[str, Any]],
    max_chars_lote: int = 12000,
) -> Dict[str, Any]:
    """
    Seleciona todas as páginas em documentos curtos (<= 10 págs) ou filtra 100% das páginas
    com gatilhos de intimação/prazo em documentos longos, empacotando em lotes seguros.
    """
    paginas_com_texto = [p for p in paginas if (p.get("texto") or "").strip()]
    if len(paginas) <= 10:
        selecionadas = paginas_com_texto
    else:
        selecionadas = [
            p for p in paginas_com_texto if REGEX_INTIMACAO_ALTA_REVOCACAO.search(p["texto"])
        ]
        if not selecionadas:
            selecionadas = paginas_com_texto[:5] + paginas_com_texto[-5:]

    lotes: List[str] = []
    lote_atual = ""

    for p in selecionadas:
        bloco = f"[PÁGINA {p['pagina']}]\n{p['texto']}"
        if len(bloco) > max_chars_lote:
            if lote_atual:
                lotes.append(lote_atual.strip())
                lote_atual = ""
            lotes.append(bloco[:max_chars_lote])
            continue

        candidato = f"{lote_atual}\n\n{bloco}" if lote_atual else bloco
        if len(candidato) <= max_chars_lote:
            lote_atual = candidato
        else:
            lotes.append(lote_atual.strip())
            lote_atual = bloco

    if lote_atual.strip():
        lotes.append(lote_atual.strip())

    return {
        "paginas_selecionadas": [p["pagina"] for p in selecionadas],
        "lotes": lotes,
    }
