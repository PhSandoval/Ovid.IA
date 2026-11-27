import gc
import io
from typing import List
from docx import Document
from fastapi import UploadFile
import pdfplumber
from pypdf import PdfReader


def extrair_texto_pdf_bytes(buffer: io.BytesIO) -> str:
    """Extrai texto de um PDF em memória (io.BytesIO) usando pdfplumber com fallback para pypdf."""
    texto_paginas: List[str] = []
    buffer.seek(0)

    try:
        with pdfplumber.open(buffer) as pdf:
            for page in pdf.pages:
                extraido = page.extract_text()
                if extraido:
                    texto_paginas.append(extraido)
    except Exception:
        texto_paginas = []

    texto = "\n".join(texto_paginas).strip()
    if texto:
        return texto

    buffer.seek(0)
    leitor = PdfReader(buffer)
    texto_fallback = [p.extract_text() or "" for p in leitor.pages]
    return "\n".join(t for t in texto_fallback if t).strip()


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


def extrair_texto_bytes(buffer: io.BytesIO, nome_arquivo: str) -> str:
    """Despacha a extração de texto em memória de acordo com a extensão do arquivo."""
    nome_lower = (nome_arquivo or "").lower()
    if nome_lower.endswith(".pdf"):
        return extrair_texto_pdf_bytes(buffer)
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


def fatiar_texto_semantico(
    texto: str,
    limite_caracteres: int = 800,
    overlap: int = 200,
) -> List[str]:
    """
    Particiona o texto respeitando parágrafos, aplicando overlap real entre lotes
    consecutivos e quebrando parágrafos gigantes que ultrapassem limite_caracteres.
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


async def extrair_texto_pdf(arquivo: UploadFile) -> str:
    """Extrai o texto de um UploadFile PDF em memória (io.BytesIO) e limpa a RAM."""
    conteudo_bytes: bytes = await arquivo.read()
    buffer = io.BytesIO(conteudo_bytes)
    try:
        return extrair_texto_pdf_bytes(buffer)
    finally:
        buffer.close()
        del buffer
        del conteudo_bytes
        gc.collect()


async def extrair_texto_pdf_em_lotes(
    arquivo: UploadFile,
    limite_caracteres: int = 800,
    overlap: int = 200,
) -> List[str]:
    """Extrai texto de um PDF e particiona com sobreposição semântica real."""
    texto_completo = await extrair_texto_pdf(arquivo)
    return fatiar_texto_semantico(
        texto_completo,
        limite_caracteres=limite_caracteres,
        overlap=overlap,
    )
