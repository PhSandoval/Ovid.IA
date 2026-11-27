from unittest.mock import MagicMock, patch
import pytest
from app.services.datajud import consultar_processo_datajud, descobrir_alias_tribunal


@pytest.mark.parametrize(
    "cnj,esperado",
    [
        ("0010410-63.2012.8.26.0361", "api_publica_tjsp"),
        ("5000123-45.2024.4.03.6100", "api_publica_trf3"),
        ("1000456-12.2023.5.02.0001", "api_publica_trt2"),
        ("0000001-00.2024.3.00.0000", "api_publica_stj"),
        ("0600123-11.2024.6.26.0001", "api_publica_tre-sp"),
        ("0000123-11.2024.5.00.0000", "api_publica_tst"),
    ],
)
def test_descobrir_alias_tribunal_todos_ramos(cnj, esperado):
    assert descobrir_alias_tribunal(cnj) == esperado


def test_descobrir_alias_rejeita_cnj_invalido():
    with pytest.raises(ValueError, match="20 dígitos"):
        descobrir_alias_tribunal("12345-67")


def test_consultar_processo_datajud_mock():
    fake_response = MagicMock()
    fake_response.raise_for_status.return_value = None
    fake_response.json.return_value = {
        "hits": {
            "hits": [
                {
                    "_source": {
                        "numeroProcesso": "00104106320128260361",
                        "classe": {"nome": "Procedimento Comum Cível"},
                        "assuntos": [{"nome": "Indenização por Dano Moral"}],
                        "dataAjuizamento": "2012-08-10T00:00:00.000Z",
                        "orgaoJulgador": {"nome": "1ª Vara Cível"},
                        "movimentos": [
                            {"dataHora": "2024-05-01T10:00:00", "nome": "Juntada de Petição"},
                            {"dataHora": "2024-06-01T10:00:00", "nome": "Conclusos para Decisão"},
                        ],
                    }
                }
            ]
        }
    }

    with patch("app.services.datajud.requests.post", return_value=fake_response) as mock_post:
        res = consultar_processo_datajud("0010410-63.2012.8.26.0361")
        assert res["tribunal_alias"] == "api_publica_tjsp"
        assert res["classe"] == "Procedimento Comum Cível"
        assert res["movimentos"][0]["descricao"] == "Conclusos para Decisão"
        assert "api_publica_tjsp/_search" in mock_post.call_args.args[0]
