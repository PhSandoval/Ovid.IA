import gc
import io
import logging
import re
from typing import Any, Dict, List, Optional
from docx import Document
from fastapi import UploadFile
import pdfplumber
from pypdf import PdfReader
import pypdfium2 as pdfium

from app.config import settings
from app.services.ocr import extrair_texto_ocr_pagina, ocr_disponivel

logger = logging.getLogger(__name__)

REGEX_TITULO_ESTRUTURAL = re.compile(
    r"^\s*(?:CL[ÁA]USULA\b|SE[ÇC][ÃA]O\b|CAP[ÍI]TULO\b|ART\.\s*\d+|DOS\s+FATOS\b|DO\s+DIREITO\b|DOS\s+PEDIDOS\b)",
    re.IGNORECASE,
)


def _normalizar_texto_pagina(texto: Optional[str]) -> str:
    if not texto:
        return ""
    return texto.replace("\r\n", "\n").replace("\r", "\n").strip()


def extrair_paginas_pdf_bytes(
    buffer: io.BytesIO,
    max_pages: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Extrai texto página a página de um PDF em memória usando pypdfium2 (alta performance),
    com fallback para pdfplumber e pypdf. Rastreia páginas escaneadas (< 30 caracteres).
    """
    buffer.seek(0)
    raw_bytes = buffer.read()
    paginas: List[Dict[str, Any]] = []
    total_paginas = 0

    try:
        doc = pdfium.PdfDocument(raw_bytes)
        ocr_ativo = settings.OCR_SOB_DEMANDA_ENABLED and ocr_disponivel()
        ocr_usado_count = 0
        try:
            total_paginas = len(doc)
            limite = min(total_paginas, max_pages) if max_pages else total_paginas
            for i in range(limite):
                textpage = doc[i].get_textpage()
                try:
                    texto_limpo = _normalizar_texto_pagina(textpage.get_text_bounded())
                finally:
                    textpage.close()

                ocr_aplicado = False
                if len(texto_limpo) < 30 and ocr_ativo and ocr_usado_count < settings.OCR_MAX_PAGINAS:
                    texto_ocr = _normalizar_texto_pagina(
                        extrair_texto_ocr_pagina(doc, i, idioma=settings.OCR_IDIOMA)
                    )
                    ocr_usado_count += 1
                    if len(texto_ocr) >= 30:
                        texto_limpo = texto_ocr
                        ocr_aplicado = True

                paginas.append(
                    {
                        "pagina": i + 1,
                        "texto": texto_limpo,
                        "escaneada": len(texto_limpo) < 30,
                        "ocr_aplicado": ocr_aplicado,
                    }
                )
        finally:
            doc.close()
    except Exception as exc_pdfium:
        logger.warning("Fallback para pdfplumber após erro no pypdfium2: %s", exc_pdfium)
        paginas = []
        try:
            with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
                total_paginas = len(pdf.pages)
                limite = min(total_paginas, max_pages) if max_pages else total_paginas
                for i in range(limite):
                    texto_limpo = _normalizar_texto_pagina(pdf.pages[i].extract_text())
                    paginas.append(
                        {
                            "pagina": i + 1,
                            "texto": texto_limpo,
                            "escaneada": len(texto_limpo) < 30,
                        }
                    )
        except Exception as exc_plumber:
            logger.warning("Fallback para pypdf após erro no pdfplumber: %s", exc_plumber)
            leitor = PdfReader(io.BytesIO(raw_bytes))
            total_paginas = len(leitor.pages)
            limite = min(total_paginas, max_pages) if max_pages else total_paginas
            for i in range(limite):
                texto_limpo = _normalizar_texto_pagina(leitor.pages[i].extract_text())
                paginas.append(
                    {
                        "pagina": i + 1,
                        "texto": texto_limpo,
                        "escaneada": len(texto_limpo) < 30,
                    }
                )

    paginas_escaneadas = [p["pagina"] for p in paginas if p["escaneada"]]
    paginas_ocr_aplicado = [p["pagina"] for p in paginas if p.get("ocr_aplicado")]
    texto_completo = "\n\n".join(p["texto"] for p in paginas if p["texto"]).strip()

    return {
        "total_paginas": total_paginas,
        "paginas_lidas": len(paginas),
        "paginas": paginas,
        "paginas_escaneadas": paginas_escaneadas,
        "paginas_ocr_aplicado": paginas_ocr_aplicado,
        "texto_completo": texto_completo,
    }


def extrair_texto_pdf_bytes(buffer: io.BytesIO, max_pages: Optional[int] = None) -> str:
    """Extrai texto consolidado de um PDF em memória (io.BytesIO)."""
    return extrair_paginas_pdf_bytes(buffer, max_pages=max_pages)["texto_completo"]


def extrair_texto_docx_bytes(buffer: io.BytesIO) -> str:
    """Extrai texto de um arquivo DOCX em memória (parágrafos e tabelas)."""
    buffer.seek(0)
    doc = Document(buffer)
    partes: List[str] = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]

    for table in doc.tables:
        for row in table.rows:
            celulas = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
            if celulas:
                partes.append(" | ".join(celulas))

    return "\n".join(partes).strip()


def extrair_texto_bytes(
    buffer: io.BytesIO,
    nome_arquivo: str,
    max_pages: Optional[int] = None,
) -> str:
    """Despacha a extração de texto em memória de acordo com a extensão do arquivo."""
    nome_lower = (nome_arquivo or "").lower()
    if nome_lower.endswith(".pdf"):
        return extrair_texto_pdf_bytes(buffer, max_pages=max_pages)
    if nome_lower.endswith(".docx"):
        return extrair_texto_docx_bytes(buffer)
    if nome_lower.endswith(".txt"):
        buffer.seek(0)
        return buffer.read().decode("utf-8", errors="ignore").strip()
    return ""


def _sufixo_overlap(texto: str, overlap: int) -> str:
    """Recorta os últimos `overlap` caracteres preservando fronteira de palavra."""
    if overlap <= 0 or not texto:
        return ""
    if len(texto) <= overlap:
        return texto
    trecho = texto[-overlap:]
    primeiro_espaco = trecho.find(" ")
    if 0 < primeiro_espaco < len(trecho) - 1:
        return trecho[primeiro_espaco + 1 :].strip()
    return trecho.strip()


def _quebrar_bloco_grande(bloco: str, limite_caracteres: int, overlap: int) -> List[str]:
    """Divide um parágrafo que excede limite_caracteres em sub-lotes com overlap."""
    partes: List[str] = []
    inicio = 0
    tamanho = len(bloco)
    passo = max(1, limite_caracteres - overlap)

    while inicio < tamanho:
        fim = min(inicio + limite_caracteres, tamanho)
        if fim < tamanho:
            ultimo_espaco = bloco.rfind(" ", inicio, fim)
            if ultimo_espaco > inicio + (limite_caracteres // 2):
                fim = ultimo_espaco
        trecho = bloco[inicio:fim].strip()
        if trecho:
            partes.append(trecho)
        if fim >= tamanho:
            break
        inicio = max(inicio + 1, fim - overlap)
        if inicio >= fim:
            inicio += passo

    return partes


def _eh_inicio_estrutural(paragrafo: str) -> bool:
    return bool(REGEX_TITULO_ESTRUTURAL.match(paragrafo or ""))


def fatiar_texto_semantico(
    texto: str,
    limite_caracteres: int = 4000,
    overlap: int = 400,
) -> List[str]:
    """
    Particiona o texto respeitando títulos jurídicos (Cláusulas/Artigos/Seções) e parágrafos,
    aplicando overlap real entre lotes consecutivos e quebrando blocos gigantes.
    """
    texto_limpo = (texto or "").strip()
    if not texto_limpo:
        return []
    if limite_caracteres <= 0:
        raise ValueError("limite_caracteres deve ser maior que zero.")
    if overlap < 0 or overlap >= limite_caracteres:
        raise ValueError("overlap deve ser >= 0 e menor que limite_caracteres.")
    if len(texto_limpo) <= limite_caracteres:
        return [texto_limpo]

    paragrafos = [p.strip() for p in texto_limpo.split("\n\n") if p.strip()]
    if len(paragrafos) <= 1:
        paragrafos = [p.strip() for p in texto_limpo.split("\n") if p.strip()]

    lotes: List[str] = []
    lote_atual = ""

    for paragrafo in paragrafos:
        if len(paragrafo) > limite_caracteres:
            if lote_atual.strip():
                lotes.append(lote_atual.strip())
                lote_atual = ""
            sub_blocos = _quebrar_bloco_grande(paragrafo, limite_caracteres, overlap)
            lotes.extend(sub_blocos[:-1])
            lote_atual = sub_blocos[-1]
            continue

        # Quebra preferencialmente antes de nova cláusula quando o lote já está bem preenchido
        if (
            lote_atual
            and _eh_inicio_estrutural(paragrafo)
            and len(lote_atual) >= int(limite_caracteres * 0.55)
        ):
            lotes.append(lote_atual.strip())
            cauda = _sufixo_overlap(lote_atual, overlap)
            if cauda and len(cauda) + 2 + len(paragrafo) <= limite_caracteres:
                lote_atual = f"{cauda}\n\n{paragrafo}"
            else:
                lote_atual = paragrafo
            continue

        candidato = f"{lote_atual}\n\n{paragrafo}" if lote_atual else paragrafo
        if len(candidato) <= limite_caracteres:
            lote_atual = candidato
        else:
            lotes.append(lote_atual.strip())
            cauda = _sufixo_overlap(lote_atual, overlap)
            if cauda and len(cauda) + 2 + len(paragrafo) <= limite_caracteres:
                lote_atual = f"{cauda}\n\n{paragrafo}"
            else:
                lote_atual = paragrafo

    if lote_atual.strip():
        lotes.append(lote_atual.strip())

    return lotes


def extrair_lotes_com_paginas(
    paginas: List[Dict[str, Any]],
    limite_caracteres: int = 4000,
    overlap: int = 400,
) -> List[Dict[str, Any]]:
    """
    Agrupa páginas com marcador [PÁGINA N] em lotes semânticos preservando
    a faixa de páginas (pagina_inicio, pagina_fim) de cada lote.
    """
    paginas_validas = [p for p in paginas if (p.get("texto") or "").strip()]
    if not paginas_validas:
        return []

    marcador_re = re.compile(r"\[PÁGINA\s+(\d+)\]")
    texto_marcado = "\n\n".join(
        f"[PÁGINA {p['pagina']}]\n{p['texto']}" for p in paginas_validas
    )
    chunks = fatiar_texto_semantico(
        texto_marcado,
        limite_caracteres=limite_caracteres,
        overlap=overlap,
    )

    lotes_estruturados: List[Dict[str, Any]] = []
    ultima_pagina = paginas_validas[0]["pagina"]

    for chunk in chunks:
        encontradas = [int(n) for n in marcador_re.findall(chunk)]
        if encontradas:
            pagina_inicio = encontradas[0]
            pagina_fim = encontradas[-1]
            ultima_pagina = pagina_fim
        else:
            pagina_inicio = ultima_pagina
            pagina_fim = ultima_pagina

        lotes_estruturados.append(
            {
                "texto": chunk,
                "pagina_inicio": pagina_inicio,
                "pagina_fim": pagina_fim,
            }
        )

    return lotes_estruturados


async def extrair_paginas_pdf(
    arquivo: UploadFile,
    max_pages: Optional[int] = None,
) -> Dict[str, Any]:
    """Lê UploadFile PDF em io.BytesIO, extrai páginas via pypdfium2 e libera RAM."""
    conteudo_bytes: bytes = await arquivo.read()
    buffer = io.BytesIO(conteudo_bytes)
    try:
        return extrair_paginas_pdf_bytes(buffer, max_pages=max_pages)
    finally:
        buffer.close()
        del buffer
        del conteudo_bytes
        gc.collect()


async def extrair_texto_pdf(arquivo: UploadFile, max_pages: Optional[int] = None) -> str:
    """Extrai texto consolidado de um UploadFile PDF em memória e limpa a RAM."""
    info = await extrair_paginas_pdf(arquivo, max_pages=max_pages)
    return info["texto_completo"]


async def extrair_texto_pdf_em_lotes(
    arquivo: UploadFile,
    limite_caracteres: int = 4000,
    overlap: int = 400,
) -> List[str]:
    """Extrai texto de um PDF e particiona com sobreposição semântica real."""
    texto_completo = await extrair_texto_pdf(arquivo)
    return fatiar_texto_semantico(
        texto_completo,
        limite_caracteres=limite_caracteres,
        overlap=overlap,
    )
