import io
from docx import Document
from app.services.parser import extrair_texto_bytes, fatiar_texto_semantico


def test_fatiamento_com_overlap_real_entre_lotes():
    paragrafos = [
        f"Cláusula {i}: O contratante obriga-se a cumprir integralmente os termos estabelecidos neste instrumento jurídico."
        for i in range(1, 10)
    ]
    texto = "\n\n".join(paragrafos)

    lotes = fatiar_texto_semantico(texto, limite_caracteres=260, overlap=60)
    assert len(lotes) >= 3

    for i in range(len(lotes) - 1):
        atual = lotes[i]
        proximo = lotes[i + 1]
        # Verifica que existe uma substring significativa da cauda do lote atual no próximo lote
        palavras_cauda = atual[-60:].split()
        assert any(p in proximo for p in palavras_cauda if len(p) >= 5)


def test_quebra_paragrafo_gigante():
    paragrafo_gigante = " ".join(["responsabilidade" for _ in range(120)])
    lotes = fatiar_texto_semantico(paragrafo_gigante, limite_caracteres=200, overlap=40)
    assert len(lotes) > 1
    assert all(len(l) <= 210 for l in lotes)


def test_extracao_docx_em_memoria():
    doc = Document()
    doc.add_paragraph("EXCELENTÍSSIMO SENHOR DOUTOR JUIZ DE DIREITO")
    tabela = doc.add_table(rows=1, cols=2)
    tabela.rows[0].cells[0].text = "Autor"
    tabela.rows[0].cells[1].text = "Empresa Exemplo"

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)

    texto = extrair_texto_bytes(buf, "peticao_teste.docx")
    assert "EXCELENTÍSSIMO SENHOR DOUTOR JUIZ DE DIREITO" in texto
    assert "Empresa Exemplo" in texto
