from datetime import date
from app.services.prazos import calcular_prazo_fatal, calcular_prazo_fatal_str


def test_prazo_cpc_exclui_dia_comeco_e_pula_fim_de_semana():
    # Quinta-feira 03/09/2026 -> dia 1: sex 04/09; sab 05/09, dom 06/09, seg 07/09 (feriado); dia 2: ter 08/09
    resultado = calcular_prazo_fatal(date(2026, 9, 3), dias_uteis=2, uf="SP")
    assert resultado == date(2026, 9, 8)


def test_prazo_pula_feriado_nacional_e_recesso_forense():
    # Disponibilizado/publicado em 18/12/2026 (sexta-feira), prazo de 2 dias úteis:
    # Recesso forense Art. 220 CPC vai de 20/12 a 20/01 inclusive.
    # 19/12 é sábado; 20/12..20/01 é recesso; 21/01/2027 (quinta) = dia 1; 22/01/2027 (sexta) = dia 2.
    resultado = calcular_prazo_fatal(date(2026, 12, 18), dias_uteis=2, uf="SP", respeitar_recesso=True)
    assert resultado == date(2027, 1, 22)


def test_disponibilizacao_vs_publicacao_art_224_paragrafo_2():
    # Disponibilizado sexta 04/09/2026 -> publicado segunda 07/09? 07/09 é feriado!
    # Portanto, publicação efetiva ocorre terça 08/09/2026; dia 1 da contagem é quarta 09/09/2026.
    resultado = calcular_prazo_fatal(
        date(2026, 9, 4),
        dias_uteis=1,
        uf="SP",
        eh_disponibilizacao=True,
    )
    assert resultado == date(2026, 9, 9)


def test_prazo_fatal_str_formato_brasileiro():
    data_str = calcular_prazo_fatal_str(date(2026, 10, 5), dias_uteis=5, uf="SP")
    assert data_str == "13/10/2026"  # 12/10 é feriado (Nossa Senhora Aparecida)
