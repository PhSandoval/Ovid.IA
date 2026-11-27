from app.services.qa_circuit_breaker import (
    executar_com_disjuntor,
    validar_cnpj,
    validar_cpf,
    validar_deterministico,
)


def test_validadores_cpf_e_cnpj_mod11():
    assert validar_cpf("529.982.247-25") is True
    assert validar_cpf("529.982.247-00") is False
    assert validar_cpf("111.111.111-11") is False

    assert validar_cnpj("11.222.333/0001-81") is True
    assert validar_cnpj("11.222.333/0001-99") is False
    assert validar_cnpj("00.000.000/0000-00") is False


def test_validar_deterministico_detecta_datas_cpf_cnpj_e_placeholders():
    texto_ruim = (
        "EXCELENTÍSSIMO SENHOR JUIZ. A empresa CNPJ 11.222.333/0001-99 e o autor "
        "CPF 529.982.247-00 informam que o fato ocorreu em 31/02/2026 conforme [INSERIR DOC] e {{valor}}."
    )
    erros = validar_deterministico(texto_ruim)
    assert any("CNPJ" in e for e in erros)
    assert any("CPF" in e for e in erros)
    assert any("Data inválida" in e for e in erros)
    assert any("Placeholders" in e for e in erros)


def test_disjuntor_autocorrige_na_segunda_tentativa():
    chamadas = []

    def gerador_mock(feedback):
        chamadas.append(feedback)
        if len(chamadas) == 1:
            return (
                "Minuta inicial com placeholder [INSERIR NOME] e tamanho suficiente para "
                "passar da checagem de tamanho mínimo da petição inicial completa."
            )
        return (
            "EXCELENTÍSSIMO SENHOR DOUTOR JUIZ DE DIREITO. O autor João da Silva, "
            "inscrito no CPF 529.982.247-25, propõe a presente ação em 10/10/2026."
        )

    def juiz_mock(rascunho, fatos, tipo, ref):
        return {"aprovado": True, "pontuacao": 95, "problemas": [], "sugestoes_correcao": ""}

    res = executar_com_disjuntor(
        gerador_fn=gerador_mock,
        fatos_brutos="Fatos teste",
        tipo_peca="Petição Inicial",
        referencia_ouro="Molde",
        max_tentativas=3,
        avaliar_llm_fn=juiz_mock,
    )

    assert res["status"] == "aprovado"
    assert res["tentativas"] == 2
    assert chamadas[0] is None
    assert "Placeholders" in chamadas[1]


def test_disjuntor_abre_apos_3_falhas():
    def gerador_sempre_ruim(_):
        return "Texto longo suficiente mas ainda com [INSERIR VALOR] no meio da cláusula contratual."

    def juiz_reprova(*_):
        return {"aprovado": False, "pontuacao": 40, "problemas": ["Falta pedido"], "sugestoes_correcao": "Incluir pedidos"}

    res = executar_com_disjuntor(
        gerador_fn=gerador_sempre_ruim,
        fatos_brutos="Fatos teste",
        tipo_peca="Contrato",
        referencia_ouro="Molde",
        max_tentativas=3,
        avaliar_llm_fn=juiz_reprova,
    )

    assert res["status"] == "revisao_humana_necessaria"
    assert res["tentativas"] == 3
    assert len(res["alertas_pendentes"]) >= 2
