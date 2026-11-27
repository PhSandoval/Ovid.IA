import io
import os
import time
from fpdf import FPDF

from app.services.grounding import (
    segmentar_autos_por_pecas,
    selecionar_paginas_intimacoes,
    verificar_grounding_alerta,
)
from app.services.parser import extrair_paginas_pdf_bytes, fatiar_texto_semantico


def test_extracao_real_pypdfium2_contrato_amostra():
    caminho = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "testes_e_arquivos",
        "PDFs",
        "contrato_teste_erros_riscos.pdf",
    )
    with open(caminho, "rb") as f:
        buf = io.BytesIO(f.read())

    info = extrair_paginas_pdf_bytes(buf)
    assert info["total_paginas"] >= 1
    assert info["paginas_lidas"] == info["total_paginas"]
    assert "CONTRATO" in info["texto_completo"].upper()


def test_deteccao_paginas_escaneadas_e_max_pages():
    pdf = FPDF()
    for idx in range(1, 6):
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        if idx in (2, 4):
            pdf.cell(0, 10, "ok")  # < 30 chars simula página escaneada/vazia
        else:
            pdf.cell(0, 10, f"Página {idx} com conteúdo jurídico suficientemente longo para OCR válido.")

    buf = io.BytesIO(bytes(pdf.output()))

    info_completo = extrair_paginas_pdf_bytes(buf)
    assert info_completo["total_paginas"] == 5
    assert info_completo["paginas_lidas"] == 5
    assert info_completo["paginas_escaneadas"] == [2, 4]

    info_limitado = extrair_paginas_pdf_bytes(buf, max_pages=3)
    assert info_limitado["total_paginas"] == 5
    assert info_limitado["paginas_lidas"] == 3
    assert info_limitado["paginas_escaneadas"] == [2]


def test_chunking_respeita_fronteiras_de_clausula():
    c1 = "CLÁUSULA 1 - DO OBJETO\n" + ("O objeto contratual compreende assessoria societária contínua. " * 12)
    c2 = "CLÁUSULA 2 - DA MULTA\n" + ("Em caso de rescisão imotivada aplica-se multa contratual de vinte por cento. " * 10)
    c3 = "CLÁUSULA 3 - DO FORO\n" + ("Fica eleito o foro da comarca da Capital para dirimir controvérsias. " * 8)
    texto = f"{c1}\n\n{c2}\n\n{c3}"

    lotes = fatiar_texto_semantico(texto, limite_caracteres=1050, overlap=120)
    assert len(lotes) >= 2
    assert any(lote.lstrip().startswith("CLÁUSULA 2") or "\n\nCLÁUSULA 2" in lote for lote in lotes)


def test_verificar_grounding_alerta_real_vs_alucinado():
    texto_lote = (
        "[PÁGINA 3]\nCLÁUSULA 5 - DA MULTA RESCISÓRIA\n"
        "O descumprimento acarretará multa compensatória\nirredutível de 50% (cinquenta por cento) "
        "sobre o valor global do contrato."
    )

    alerta_real = {
        "clausula": "Cláusula 5",
        "trecho_literal": "multa compensatória irredutível de 50% (cinquenta por cento) sobre o valor global",
        "descricao_risco": "Multa excessiva.",
    }
    res_real = verificar_grounding_alerta(alerta_real, texto_lote, pagina_padrao=3)
    assert res_real["pagina"] == 3
    assert res_real["verificado_no_texto"] is True

    alerta_falso = {
        "clausula": "Cláusula 99",
        "trecho_literal": "renúncia irrevogável ao código de defesa do consumidor em arbitragem estrangeira",
        "descricao_risco": "Cláusula inventada.",
    }
    res_falso = verificar_grounding_alerta(alerta_falso, texto_lote, pagina_padrao=3)
    assert res_falso["verificado_no_texto"] is False


def test_segmentar_autos_1000_paginas_velocidade_e_cobertura():
    paginas = []
    for p in range(1, 1001):
        if 1 <= p <= 15:
            txt = f"PETIÇÃO INICIAL. Excelentíssimo Senhor Juiz. Dos Fatos da página {p}. Valor da causa R$ 500.000,00."
        elif 16 <= p <= 815:
            txt = f"NOTA FISCAL ELETRÔNICA DANFE Nº {p} - Chave de acesso 352601000000000000005500100000{p} - Boleto bancário."
        elif 820 <= p <= 840:
            txt = f"CONTESTAÇÃO apresentada pelo Réu. Preliminares de mérito e impugnação específica na folha {p}."
        elif 985 <= p <= 995:
            txt = f"SENTENÇA. Ante o exposto, julgo procedente em parte o pedido na página {p}. P.R.I."
        else:
            txt = f"Certidão ordinatória simples de juntada nos autos folha {p}."
        paginas.append({"pagina": p, "texto": txt, "escaneada": False})

    inicio = time.perf_counter()
    seg = segmentar_autos_por_pecas(paginas, max_chars_contexto=24000)
    duracao = time.perf_counter() - inicio

    assert duracao < 1.0
    assert seg["paginas_ignoradas_anexos"] == 800
    tipos_indice = {item["tipo"] for item in seg["indice_autos"]}
    assert {"Petição Inicial", "Contestação", "Sentença"}.issubset(tipos_indice)
    assert 1 in seg["paginas_selecionadas"]
    assert 825 in seg["paginas_selecionadas"]
    assert 990 in seg["paginas_selecionadas"]
    assert 100 not in seg["paginas_selecionadas"]
    assert len(seg["lotes_contexto"]) >= 1


def test_selecionar_paginas_intimacoes_1000_paginas():
    paginas = []
    for p in range(1, 1001):
        if p == 412:
            txt = "DJE: Fica intimado o patrono do réu para manifeste-se no prazo de 15 dias úteis sobre o laudo."
        elif p == 998:
            txt = "Despacho: Intime-se a parte autora para ciência e eventual recurso no prazo legal."
        else:
            txt = f"Comprovante de pagamento e guia de custas processuais página {p}."
        paginas.append({"pagina": p, "texto": txt, "escaneada": False})

    sel = selecionar_paginas_intimacoes(paginas, max_chars_lote=12000)
    assert sel["paginas_selecionadas"] == [412, 998]
    assert len(sel["lotes"]) == 1
    assert "[PÁGINA 412]" in sel["lotes"][0]
    assert "[PÁGINA 998]" in sel["lotes"][0]
