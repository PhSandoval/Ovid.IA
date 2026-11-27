from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

from app.main import app


def test_health_endpoint():
    fake_tags = MagicMock(status_code=200)
    with patch("app.main.verificar_saude_banco", return_value=True), patch(
        "app.main.requests.get", return_value=fake_tags
    ):
        with TestClient(app) as client:
            resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["postgres_pgvector"] == "online"
    assert body["ollama"] == "online"


def test_indexar_e_buscar_jurisprudencia():
    with patch("app.main.inicializar_banco"), patch(
        "app.main.adicionar_documento", return_value="doc-123"
    ) as mock_add, patch(
        "app.main.buscar_similaridade",
        return_value=[
            {
                "id": "doc-123",
                "texto_recuperado": "Ementa: cabe dano moral em atraso injustificado.",
                "score": 0.15,
                "score_rrf": 0.032,
                "metadados": {"tribunal": "TJSP"},
            }
        ],
    ):
        fake_client = MagicMock()
        fake_client.chat.return_value = iter([{"message": {"content": "Parecer "}}, {"message": {"content": "consolidado."}}])
        with patch("app.main._ollama_client", return_value=fake_client):
            with TestClient(app) as client:
                r_idx = client.post(
                    "/jurisprudencia/indexar",
                    json={"texto": "Ementa teste", "metadados": {"tribunal": "TJSP"}},
                )
                assert r_idx.status_code == 200
                assert "PostgreSQL" in r_idx.json()["mensagem"]
                assert mock_add.called

                r_busca = client.post("/jurisprudencia/buscar", json={"query": "dano moral"})
                assert r_busca.status_code == 200
                linhas = r_busca.text.strip().splitlines()
                assert any('"status": "fontes"' in l for l in linhas)
                assert any('"status": "token"' in l for l in linhas)


def test_padronizar_pecas_endpoint():
    retorno_mock = {
        "texto_gerado": "Peça padronizada completa.",
        "origem_padrao_ouro": "onedrive_full_document",
        "documento_referencia": "molde.pdf",
        "relatorio_qa": {
            "status": "aprovado",
            "tentativas": 1,
            "pontuacao": 96,
            "alertas_pendentes": [],
            "historico_tentativas": [],
        },
    }
    with patch("app.main.inicializar_banco"), patch(
        "app.main.gerar_peca_padronizada", return_value=retorno_mock
    ):
        with TestClient(app) as client:
            resp = client.post(
                "/pecas/padronizar",
                json={
                    "fatos_brutos": "Inadimplemento contratual de prestação de serviços.",
                    "tipo_peca": "Petição Inicial",
                    "categoria": "Contratos e Consultivo",
                },
            )
    assert resp.status_code == 200
    assert resp.json()["relatorio_qa"]["status"] == "aprovado"


def test_triar_diario_oficial_e_datajud():
    fake_client = MagicMock()
    fake_client.chat.return_value = {
        "message": {
            "content": '{"numero_processo": "0010410-63.2012.8.26.0361", "tipo_ato_judicial": "Contestação", "dias_prazo": 5, "criticidade": "ALTA"}'
        }
    }
    with patch("app.main.inicializar_banco"), patch("app.main._ollama_client", return_value=fake_client), patch(
        "app.main.consultar_processo_datajud",
        return_value={"numero": "00104106320128260361", "classe": "Procedimento Comum"},
    ):
        with TestClient(app) as client:
            r_do = client.post(
                "/diario-oficial/triar",
                json={"texto_publicacao": "Fica intimado para contestar em 5 dias.", "data_publicacao": "2026-10-05"},
            )
            assert r_do.status_code == 200
            assert r_do.json()["alertas"][0]["data_fatal"] == "13/10/2026"

            r_dj = client.get("/datajud/consultar/0010410-63.2012.8.26.0361")
            assert r_dj.status_code == 200
            assert r_dj.json()["classe"] == "Procedimento Comum"
