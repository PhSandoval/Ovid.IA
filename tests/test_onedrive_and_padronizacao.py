import io
from unittest.mock import MagicMock, patch
from docx import Document

from app.services import onedrive_service
from app.services.padronizacao import gerar_peca_padronizada


def test_onedrive_singleton_msal_e_urls(monkeypatch):
    onedrive_service.resetar_msal_app()
    monkeypatch.setattr(onedrive_service.settings, "ONEDRIVE_TENANT_ID", "tenant-1")
    monkeypatch.setattr(onedrive_service.settings, "ONEDRIVE_CLIENT_ID", "client-1")
    monkeypatch.setattr(onedrive_service.settings, "ONEDRIVE_CLIENT_SECRET", "secret-1")
    monkeypatch.setattr(onedrive_service.settings, "ONEDRIVE_DRIVE_ID", None)
    monkeypatch.setattr(onedrive_service.settings, "ONEDRIVE_USER_ID", "juridico@empresa.com")

    assert onedrive_service._obter_drive_base_url() == "https://graph.microsoft.com/v1.0/users/juridico@empresa.com/drive"

    monkeypatch.setattr(onedrive_service.settings, "ONEDRIVE_DRIVE_ID", "drv-999")
    assert onedrive_service._obter_drive_base_url() == "https://graph.microsoft.com/v1.0/drives/drv-999"

    fake_msal_instance = MagicMock()
    fake_msal_instance.acquire_token_silent.side_effect = [None, {"access_token": "tok-cached"}]
    fake_msal_instance.acquire_token_for_client.return_value = {"access_token": "tok-new"}

    with patch("app.services.onedrive_service.msal.ConfidentialClientApplication", return_value=fake_msal_instance) as ctor:
        t1 = onedrive_service._obter_token_graph()
        t2 = onedrive_service._obter_token_graph()
        assert t1 == "tok-new"
        assert t2 == "tok-cached"
        assert ctor.call_count == 1  # Singleton preservado


def test_onedrive_paginacao_e_subpastas(monkeypatch):
    monkeypatch.setattr(onedrive_service.settings, "ONEDRIVE_DRIVE_ID", "drv-123")

    resp_root_1 = MagicMock()
    resp_root_1.raise_for_status.return_value = None
    resp_root_1.json.return_value = {
        "value": [
            {"id": "f1", "name": "contrato.pdf", "file": {"mimeType": "application/pdf"}, "size": 100},
            {"id": "dir1", "name": "Societario", "folder": {"childCount": 1}},
        ],
        "@odata.nextLink": "https://graph.microsoft.com/v1.0/drives/drv-123/items/root/children?$skiptoken=abc",
    }

    resp_root_2 = MagicMock()
    resp_root_2.raise_for_status.return_value = None
    resp_root_2.json.return_value = {
        "value": [
            {"id": "f2", "name": "ata.docx", "file": {"mimeType": "application/vnd.openxmlformats"}, "size": 200},
        ]
    }

    resp_sub = MagicMock()
    resp_sub.raise_for_status.return_value = None
    resp_sub.json.return_value = {
        "value": [
            {"id": "f3", "name": "acordo_socios.pdf", "file": {"mimeType": "application/pdf"}, "size": 300},
        ]
    }

    def fake_get(url, **_kwargs):
        if "skiptoken=abc" in url:
            return resp_root_2
        if "/items/dir1/children" in url:
            return resp_sub
        return resp_root_1

    with patch("app.services.onedrive_service._obter_token_graph", return_value="tok"), patch(
        "app.services.onedrive_service.requests.get", side_effect=fake_get
    ):
        arquivos = onedrive_service.listar_arquivos_pasta(folder_id="root", recursivo=True)

    nomes = [a["caminho_relativo"] for a in arquivos]
    assert nomes == ["contrato.pdf", "Societario/acordo_socios.pdf", "ata.docx"]


def test_padronizacao_small_to_big_com_onedrive_e_qa():
    # Monta um DOCX real em memória para simular o documento completo baixado do OneDrive
    doc = Document()
    doc.add_paragraph("EXCELENTÍSSIMO SENHOR DOUTOR JUIZ DE DIREITO DA VARA EMPRESARIAL — PADRÃO OURO COMPLETO.")
    buf_docx = io.BytesIO()
    doc.save(buf_docx)
    buf_docx.name = "modelo_societario.docx"
    buf_docx.seek(0)

    resultados_pg = [
        {
            "id": "uuid-1",
            "texto_recuperado": "Trecho resumido...",
            "score": 0.12,
            "score_rrf": 0.03,
            "metadados": {
                "onedrive_item_id": "item-gold-1",
                "nome_arquivo": "modelo_societario.docx",
                "categoria": "Direito Societário e M&A",
            },
        }
    ]

    texto_peca_gerada = (
        "EXCELENTÍSSIMO SENHOR DOUTOR JUIZ DE DIREITO DA VARA EMPRESARIAL. "
        "O requerente, inscrito no CPF 529.982.247-25, apresenta a ação societária em 15/10/2026."
    )
    fake_client = MagicMock()
    fake_client.chat.side_effect = [
        {"message": {"content": texto_peca_gerada}},
        {
            "message": {
                "content": '{"aprovado": true, "pontuacao": 94, "problemas": [], "sugestoes_correcao": ""}'
            }
        },
    ]

    with patch("app.services.padronizacao.buscar_similaridade", return_value=resultados_pg) as mock_busca, patch(
        "app.services.padronizacao.credenciais_onedrive_configuradas", return_value=True
    ), patch("app.services.padronizacao.baixar_arquivo_memoria", return_value=buf_docx), patch(
        "app.services.padronizacao.ollama.Client", return_value=fake_client
    ), patch("app.services.qa_circuit_breaker.ollama.Client", return_value=fake_client):
        res = gerar_peca_padronizada(
            fatos_brutos="Dissolução parcial de sociedade limitada por quebra de affectio societatis.",
            tipo_peca="Petição Inicial",
            categoria="Direito Societário e M&A",
        )

    assert mock_busca.call_args.kwargs["filtros_metadados"] == {"categoria": "Direito Societário e M&A"}
    assert res["origem_padrao_ouro"] == "onedrive_full_document"
    assert res["documento_referencia"] == "modelo_societario.docx"
    assert res["relatorio_qa"]["status"] == "aprovado"
    assert res["relatorio_qa"]["tentativas"] == 1
