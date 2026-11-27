import json
import re
from typing import Any, Dict
import requests

from app.config import settings

ESTADOS_TRIBUNAIS = {
    "01": "ac", "02": "al", "03": "ap", "04": "am", "05": "ba",
    "06": "ce", "07": "dft", "08": "es", "09": "go", "10": "ma",
    "11": "mt", "12": "ms", "13": "mg", "14": "pa", "15": "pb",
    "16": "pr", "17": "pe", "18": "pi", "19": "rj", "20": "rn",
    "21": "rs", "22": "ro", "23": "rr", "24": "sc", "25": "se",
    "26": "sp", "27": "to",
}

TRIBUNAIS_MILITARES_ESTADUAIS = {
    "13": "tjmmg",
    "21": "tjmrs",
    "26": "tjmsp",
}


def descobrir_alias_tribunal(cnj: str) -> str:
    """
    Infere o alias do tribunal na API Pública do Datajud a partir dos 20 dígitos do CNJ.
    Formato CNJ: NNNNNNN-DD.AAAA.J.TR.OOOO
    """
    limpo = re.sub(r"\D", "", cnj or "")
    if len(limpo) != 20:
        raise ValueError("Número CNJ inválido: deve conter 20 dígitos.")

    j = limpo[13]
    tr = limpo[14:16]
    tr_int = int(tr)

    if j == "3" and tr == "00":
        return "api_publica_stj"
    if j == "4" and 1 <= tr_int <= 6:
        return f"api_publica_trf{tr_int}"
    if j == "5":
        if tr == "00":
            return "api_publica_tst"
        if 1 <= tr_int <= 24:
            return f"api_publica_trt{tr_int}"
    if j == "6":
        if tr == "00":
            return "api_publica_tse"
        if tr in ESTADOS_TRIBUNAIS:
            uf = "df" if tr == "07" else ESTADOS_TRIBUNAIS[tr]
            return f"api_publica_tre-{uf}"
    if j == "7" and tr == "00":
        return "api_publica_stm"
    if j == "8" and tr in ESTADOS_TRIBUNAIS:
        return f"api_publica_tj{ESTADOS_TRIBUNAIS[tr]}"
    if j == "9" and tr in TRIBUNAIS_MILITARES_ESTADUAIS:
        return f"api_publica_{TRIBUNAIS_MILITARES_ESTADUAIS[tr]}"

    raise ValueError(f"Tribunal não mapeado para o segmento J={j} TR={tr}.")


def consultar_processo_datajud(cnj: str) -> Dict[str, Any]:
    """
    Consulta a API Pública do Datajud (Elasticsearch _search) e retorna metadados de capa
    e últimas 5 movimentações do processo.
    """
    try:
        alias = descobrir_alias_tribunal(cnj)
    except ValueError as err:
        return {"erro": str(err)}

    url = f"{settings.DATAJUD_BASE_URL.rstrip('/')}/{alias}/_search"
    headers = {
        "Authorization": f"APIKey {settings.DATAJUD_API_KEY}",
        "Content-Type": "application/json",
    }

    cnj_limpo = re.sub(r"\D", "", cnj)
    payload = {"query": {"match": {"numeroProcesso": cnj_limpo}}}

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=15)
        response.raise_for_status()
        data = response.json()

        hits = data.get("hits", {}).get("hits", [])
        if not hits:
            return {"erro": "Processo não encontrado ou em segredo de justiça."}

        processo = hits[0].get("_source", {})
        capa: Dict[str, Any] = {
            "numero": processo.get("numeroProcesso"),
            "tribunal_alias": alias,
            "classe": processo.get("classe", {}).get("nome"),
            "assunto": [a.get("nome") for a in processo.get("assuntos", []) if a.get("nome")],
            "data_ajuizamento": processo.get("dataAjuizamento"),
            "orgao_julgador": processo.get("orgaoJulgador", {}).get("nome"),
            "movimentos": [],
        }

        movimentos_raw = processo.get("movimentos", [])
        for mov in sorted(movimentos_raw, key=lambda x: x.get("dataHora", ""), reverse=True)[:5]:
            capa["movimentos"].append(
                {
                    "data": mov.get("dataHora"),
                    "descricao": mov.get("nome"),
                }
            )

        return capa

    except requests.exceptions.RequestException as e:
        return {"erro": f"Falha na comunicação com Datajud: {str(e)}"}


if __name__ == "__main__":
    teste = consultar_processo_datajud("0010410-63.2012.8.26.0361")
    print(json.dumps(teste, indent=2, ensure_ascii=False))
