import io
import time
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient
from fpdf import FPDF

from app.config import settings
from app.main import app
from app.services import auth as auth_service
from app.services.parser import extrair_paginas_pdf_bytes
from app.services.playbooks import formatar_regras_para_prompt, listar_playbooks, salvar_playbook
from app.services.reranker import reranquear_resultados


def test_auth_jwt_rbac_bloqueia_e_autentica(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    with patch("app.main.inicializar_banco"), patch("app.main.inicializar_tabelas_auth"), patch(
        "app.main.inicializar_tabela_auditoria"
    ), patch("app.main.inicializar_tabela_playbooks"), patch("app.main.inicializar_tabela_jobs"):
        with TestClient(app) as client:
            # Sem token deve retornar 401 quando AUTH_ENABLED=True
            assert client.get("/playbooks").status_code == 401

            # Login com admin inicial
            r_login = client.post(
                "/auth/login",
                json={
                    "email": settings.ADMIN_INITIAL_EMAIL,
                    "senha": settings.ADMIN_INITIAL_PASSWORD,
                },
            )
            assert r_login.status_code == 200
            token_admin = r_login.json()["access_token"]
            headers_admin = {"Authorization": f"Bearer {token_admin}"}

            r_pb = client.get("/playbooks", headers=headers_admin)
            assert r_pb.status_code == 200
            assert r_pb.json()["total"] >= 4

            # Cria usuário advogado comum e testa bloqueio 403 em rota admin
            r_user = client.post(
                "/auth/usuarios",
                json={
                    "email": "advogado@ovidia.local",
                    "nome": "Dra. Ana",
                    "senha": "senha-segura-123",
                    "perfil": "advogado",
                },
                headers=headers_admin,
            )
            assert r_user.status_code == 200

            token_adv = auth_service.criar_token_acesso(
                {"email": "advogado@ovidia.local", "nome": "Dra. Ana", "perfil": "advogado"}
            )
            r_forbidden = client.post(
                "/auth/usuarios",
                json={"email": "x@y.com", "nome": "X", "senha": "123", "perfil": "advogado"},
                headers={"Authorization": f"Bearer {token_adv}"},
            )
            assert r_forbidden.status_code == 403


def test_playbooks_customizado_e_prompt():
    pb = salvar_playbook(
        nome="Playbook Bancário",
        area="Bancário e Financeiro",
        descricao="Cédulas de crédito e juros",
        regras=["Sinalizar capitalização diária sem pactuação expressa."],
    )
    assert pb["area"] == "Bancário e Financeiro"
    prompt_txt = formatar_regras_para_prompt(pb)
    assert "capitalização diária" in prompt_txt
    assert any(p["area"] == "Bancário e Financeiro" for p in listar_playbooks())


def test_reranker_prioriza_ancora_juridica_exata():
    candidatos = [
        {
            "id": "ruido",
            "texto_recuperado": "Contrato de locação comercial sem relação com negativação.",
            "score": 0.18,
            "score_rrf": 0.020,
        },
        {
            "id": "alvo",
            "texto_recuperado": "Aplicação da Súmula 385 do STJ em caso de anotação preexistente legítima.",
            "score": 0.22,
            "score_rrf": 0.015,
        },
    ]
    ordenados = reranquear_resultados("Súmula 385 STJ anotação preexistente", candidatos, limite=2)
    assert ordenados[0]["id"] == "alvo"
    assert ordenados[0]["score_rerank"] > ordenados[1]["score_rerank"]


def test_ocr_sob_demanda_em_pagina_escaneada():
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, "ok")  # < 30 chars dispara OCR sob demanda
    buf = io.BytesIO(bytes(pdf.output()))

    with patch("app.services.parser.ocr_disponivel", return_value=True), patch(
        "app.services.parser.extrair_texto_ocr_pagina",
        return_value="CLÁUSULA DE MULTA ESCANEADA NO CONTRATO COM TEXTO COMPLETO RECUPERADO VIA OCR.",
    ):
        info = extrair_paginas_pdf_bytes(buf)

    assert info["paginas_ocr_aplicado"] == [1]
    assert info["paginas_escaneadas"] == []
    assert "RECUPERADO VIA OCR" in info["texto_completo"]


def test_jobs_assincronos_e_audit_logs():
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, "CLÁUSULA 1: Contrato de prestação de serviços com multa de 50% no exterior.")
    pdf_bytes = bytes(pdf.output())

    fake_client = MagicMock()
    fake_client.chat.return_value = {
        "message": {
            "content": (
                '{"analise_passo_a_passo":"ok","nivel_risco_geral":"ALTO","total_alertas":1,'
                '"alertas":[{"nivel_risco":"ALTO","categoria":"RISCO JURÍDICO","clausula":"Cláusula 1",'
                '"pagina":1,"trecho_literal":"multa de 50% no exterior","descricao_risco":"Multa abusiva",'
                '"recomendacao":"Limitar a 10%"}]}'
            )
        }
    }

    with patch("app.main.inicializar_banco"), patch("app.main.inicializar_tabelas_auth"), patch(
        "app.main.inicializar_tabela_auditoria"
    ), patch("app.main.inicializar_tabela_playbooks"), patch("app.main.inicializar_tabela_jobs"), patch(
        "app.main._ollama_client", return_value=fake_client
    ):
        with TestClient(app) as client:
            r_job = client.post(
                "/jobs/contratos/analisar",
                files={"arquivo": ("contrato.pdf", pdf_bytes, "application/pdf")},
                data={"area_playbook": "Contratos e Consultivo"},
            )
            assert r_job.status_code == 202
            job_id = r_job.json()["id"]

            dados_job = {}
            for _ in range(40):
                r_get = client.get(f"/jobs/{job_id}")
                assert r_get.status_code == 200
                dados_job = r_get.json()
                if dados_job["status"] in ("concluido", "falhou"):
                    break
                time.sleep(0.05)

            assert dados_job["status"] == "concluido"
            assert dados_job["resultado"]["total_alertas"] == 1
            assert dados_job["resultado"]["alertas"][0]["verificado_no_texto"] is True

            r_logs = client.get("/auditoria/logs?modulo=jobs")
            assert r_logs.status_code == 200
            assert r_logs.json()["total"] >= 1
