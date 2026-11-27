import io
from typing import Optional
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor


def gerar_docx_parecer(pergunta, parecer_texto):
    """Gera um arquivo .docx formatado para um parecer de RAG."""
    doc = Document()

    titulo = doc.add_heading("Parecer Jurídico - Ovid.IA", 0)
    titulo.alignment = WD_ALIGN_PARAGRAPH.CENTER

    doc.add_heading("1. Tese / Pergunta Formulada", level=1)
    p_perg = doc.add_paragraph(pergunta or "")
    p_perg.style.font.name = "Arial"

    doc.add_heading("2. Análise Jurisprudencial", level=1)
    p_resp = doc.add_paragraph(parecer_texto or "")
    p_resp.style.font.name = "Arial"

    doc.add_paragraph("\n")
    rodape = doc.add_paragraph("Gerado por Ovid.IA - Pesquisa Assistida por Inteligência Artificial")
    rodape.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rodape.runs[0].font.size = Pt(9)
    rodape.runs[0].font.color.rgb = RGBColor(128, 128, 128)

    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer


def gerar_docx_intake(dados):
    """Gera um arquivo .docx formatado para Ficha de Intake."""
    doc = Document()

    titulo = doc.add_heading("Ficha de Intake (Resumo de Autos)", 0)
    titulo.alignment = WD_ALIGN_PARAGRAPH.CENTER

    doc.add_heading("Partes", level=1)
    doc.add_paragraph(f"Autor: {dados.get('parte_autora', 'N/A')}")
    doc.add_paragraph(f"Réu: {dados.get('parte_re', 'N/A')}")

    doc.add_heading("Informações da Ação", level=1)
    doc.add_paragraph(f"Natureza da Ação: {dados.get('natureza_acao', 'N/A')}")
    doc.add_paragraph(f"Valor da Causa: {dados.get('valor_causa', 'N/A')}")

    doc.add_heading("Síntese dos Fatos", level=1)
    doc.add_paragraph(dados.get("sintese_fatos", "N/A"))

    doc.add_heading("Pedidos Principais", level=1)
    for p in dados.get("pedidos_principais", []):
        doc.add_paragraph(f"• {p}")

    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer


def gerar_docx_peca(
    tipo_peca: str,
    texto_peca: str,
    documento_referencia: Optional[str] = None,
) -> io.BytesIO:
    """Gera um arquivo .docx formatado para peça jurídica padronizada pelo Ovid.IA."""
    doc = Document()

    titulo = doc.add_heading(tipo_peca or "Peça Jurídica - Ovid.IA", 0)
    titulo.alignment = WD_ALIGN_PARAGRAPH.CENTER

    if documento_referencia:
        sub = doc.add_paragraph(f"Padrão Ouro de Referência: {documento_referencia}")
        sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
        sub.runs[0].font.size = Pt(9)
        sub.runs[0].font.color.rgb = RGBColor(100, 100, 100)

    for paragrafo in (texto_peca or "").split("\n"):
        if paragrafo.strip():
            p = doc.add_paragraph(paragrafo.strip())
            p.style.font.name = "Arial"

    doc.add_paragraph("\n")
    rodape = doc.add_paragraph("Minuta gerada por Ovid.IA (RAG Small-to-Big + QA Disjuntor Air-Gap)")
    rodape.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rodape.runs[0].font.size = Pt(9)
    rodape.runs[0].font.color.rgb = RGBColor(128, 128, 128)

    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer
