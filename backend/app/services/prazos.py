from datetime import date, timedelta
import holidays


def _eh_recesso_forense(data: date) -> bool:
    """Art. 220 do CPC: suspende prazos processuais de 20 de dezembro a 20 de janeiro."""
    return (data.month == 12 and data.day >= 20) or (data.month == 1 and data.day <= 20)


def _obter_feriados_br(ano_base: int, uf: str = "SP"):
    anos = range(ano_base - 1, ano_base + 3)
    try:
        return holidays.country_holidays("BR", subdiv=uf.upper(), years=anos)
    except Exception:
        return holidays.country_holidays("BR", years=anos)


def eh_dia_util(
    data: date,
    feriados_br=None,
    respeitar_recesso: bool = True,
) -> bool:
    """Retorna True se a data for dia útil forense (não fds, não feriado e fora do recesso CPC)."""
    if data.weekday() >= 5:
        return False
    if feriados_br is not None and data in feriados_br:
        return False
    if respeitar_recesso and _eh_recesso_forense(data):
        return False
    return True


def calcular_prazo_fatal(
    data_publicacao: date,
    dias_uteis: int,
    uf: str = "SP",
    eh_disponibilizacao: bool = False,
    respeitar_recesso: bool = True,
) -> date:
    """
    Calcula o prazo fatal conforme o CPC (Art. 219, Art. 220 e Art. 224):
    - Se eh_disponibilizacao=True, considera a publicação no 1º dia útil seguinte (Art. 224 §2º).
    - Exclui o dia da publicação e inicia a contagem no 1º dia útil subsequente (Art. 224).
    - Salta fins de semana, feriados nacionais/estaduais (via `holidays`) e recesso (20/12 a 20/01).
    """
    feriados_br = _obter_feriados_br(data_publicacao.year, uf=uf)
    data_ref = data_publicacao

    if eh_disponibilizacao:
        data_ref += timedelta(days=1)
        while not eh_dia_util(data_ref, feriados_br, respeitar_recesso):
            data_ref += timedelta(days=1)

    if dias_uteis <= 0:
        while not eh_dia_util(data_ref, feriados_br, respeitar_recesso):
            data_ref += timedelta(days=1)
        return data_ref

    # Exclui o dia do começo e encontra o primeiro dia útil da contagem
    data_atual = data_ref + timedelta(days=1)
    while not eh_dia_util(data_atual, feriados_br, respeitar_recesso):
        data_atual += timedelta(days=1)

    dias_contados = 1
    while dias_contados < dias_uteis:
        data_atual += timedelta(days=1)
        if eh_dia_util(data_atual, feriados_br, respeitar_recesso):
            dias_contados += 1

    return data_atual


def calcular_prazo_fatal_str(
    data_publicacao: date,
    dias_uteis: int,
    uf: str = "SP",
    eh_disponibilizacao: bool = False,
    respeitar_recesso: bool = True,
) -> str:
    """Versão formatada em DD/MM/YYYY compatível com os schemas da API."""
    return calcular_prazo_fatal(
        data_publicacao=data_publicacao,
        dias_uteis=dias_uteis,
        uf=uf,
        eh_disponibilizacao=eh_disponibilizacao,
        respeitar_recesso=respeitar_recesso,
    ).strftime("%d/%m/%Y")
