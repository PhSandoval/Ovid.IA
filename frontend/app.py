import json
import os
import time
import requests
import streamlit as st
from export_utils import gerar_docx_intake, gerar_docx_parecer, gerar_docx_peca

st.set_page_config(layout="wide", page_title="Ovid.IA")

# --- Gestão de Estado (Session State) ---
for key, default in [
    ("rag_resultado", None),
    ("rag_pergunta", None),
    ("intake_resultado", None),
    ("auditoria_resultado", None),
    ("gramatica_resultado", None),
    ("prazos_resultado", None),
    ("peca_resultado", None),
    ("auth_token", None),
    ("auth_usuario", None),
    ("ultimo_job_id", None),
]:
    if key not in st.session_state:
        st.session_state[key] = default

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000")


def _auth_headers():
    if st.session_state.auth_token:
        return {"Authorization": f"Bearer {st.session_state.auth_token}"}
    return {}


def _exibir_aviso_escaneadas(paginas_escaneadas, paginas_ocr=None):
    if paginas_ocr:
        st.info(f"🔍 OCR automático aplicado com sucesso em {len(paginas_ocr)} página(s) escaneada(s).")
    if paginas_escaneadas:
        amostra = ", ".join(str(p) for p in paginas_escaneadas[:10])
        sufixo = "..." if len(paginas_escaneadas) > 10 else ""
        st.warning(
            f"⚠️ {len(paginas_escaneadas)} página(s) parecem escaneadas (imagem sem OCR legível): "
            f"pág(s). {amostra}{sufixo}."
        )


def _renderizar_resultado_auditoria(dados):
    _exibir_aviso_escaneadas(dados.get("paginas_escaneadas"), dados.get("paginas_ocr_aplicado"))

    if dados.get("total_paginas"):
        st.caption(
            f"📄 Páginas lidas: {dados.get('paginas_lidas', dados['total_paginas'])} "
            f"de {dados['total_paginas']}"
        )

    if dados["total_alertas"] > 0:
        st.success(f"Foram encontrados {dados['total_alertas']} alerta(s).")
    else:
        st.success("Nenhum risco de compliance encontrado neste documento.")

    st.subheader(f"Nível de Risco Geral: {dados['nivel_risco_geral']}")

    for alerta in dados["alertas"]:
        nivel = alerta.get("nivel_risco", "BAIXO").upper()
        categoria = alerta.get("categoria", "RISCO JURÍDICO")
        pagina_info = f" | Pág. {alerta['pagina']}" if alerta.get("pagina") else ""
        titulo_alerta = f"[{categoria}] **{nivel}** | {alerta.get('clausula', 'Sem Cláusula')}{pagina_info}"

        if "EXTREMO" in nivel or "CRÍTICO" in nivel:
            st.error(f"🚩 {titulo_alerta}")
        elif categoria == "ERRO ORTOGRÁFICO/GRAMATICAL":
            st.info(f"✍️ {titulo_alerta}")
        elif categoria == "AMBIGUIDADE TEXTUAL":
            st.warning(f"🤔 {titulo_alerta}")
        else:
            st.warning(f"⚠️ {titulo_alerta}")

        if alerta.get("trecho_literal"):
            selo = "✅ Citação verificada no PDF" if alerta.get("verificado_no_texto") else "⚠️ Conferir trecho no original"
            st.caption(f"{selo}: \"{alerta['trecho_literal']}\"")

        st.write(f"**Descrição:** {alerta.get('descricao_risco', '')}")
        st.write(f"**Recomendação:** {alerta.get('recomendacao', '')}")
        st.markdown("---")


st.sidebar.title("⚖️ Ovid.IA")

# --- Painel discreto de Autenticação Corporativa ---
with st.sidebar.expander("🔐 Acesso Corporativo", expanded=bool(st.session_state.auth_token is None and False)):
    if st.session_state.auth_usuario:
        u = st.session_state.auth_usuario
        st.success(f"Conectado: **{u.get('nome')}** ({u.get('perfil')})")
        if st.button("Sair", key="btn_logout"):
            st.session_state.auth_token = None
            st.session_state.auth_usuario = None
            st.rerun()
    else:
        email_login = st.text_input("E-mail", key="login_email")
        senha_login = st.text_input("Senha", type="password", key="login_senha")
        if st.button("Entrar", key="btn_login"):
            try:
                r = requests.post(
                    f"{API_URL}/auth/login",
                    json={"email": email_login, "senha": senha_login},
                    timeout=15,
                )
                if r.status_code == 200:
                    data = r.json()
                    st.session_state.auth_token = data["access_token"]
                    st.session_state.auth_usuario = data["usuario"]
                    st.rerun()
                else:
                    st.error("Credenciais inválidas.")
            except Exception as exc:
                st.error(f"Erro ao autenticar: {exc}")

st.sidebar.markdown("---")
menu = st.sidebar.radio(
    "Módulos",
    [
        "Auditoria de Contratos",
        "Revisão Gramatical",
        "Busca de Jurisprudência",
        "Padronização de Peças (RAG)",
        "Resumo de Autos",
        "Gestão de Prazos",
        "Consulta Datajud CNJ",
        "Histórico & Governança",
    ],
)

if menu == "Auditoria de Contratos":
    st.header("📄 Auditoria de Contratos (Classificador de Risco)")
    st.write("Faça o upload de uma minuta ou contrato em PDF para análise com Playbook do escritório.")

    area_playbook = st.selectbox(
        "Playbook Jurídico (Diretrizes do Escritório)",
        [
            "Padrão Geral",
            "Contratos e Consultivo",
            "Direito Societário e M&A",
            "Direito Imobiliário e Rural",
            "Trabalhista",
        ],
    )
    arquivo_upload = st.file_uploader("Arraste seu PDF aqui", type=["pdf"])

    col_btn1, col_btn2 = st.columns(2)
    executar_stream = col_btn1.button("Analisar Conformidade (Tempo Real)")
    executar_job = col_btn2.button("🚀 Processar em Segundo Plano (Job Assíncrono)")

    if executar_job and arquivo_upload:
        try:
            files = {"arquivo": (arquivo_upload.name, arquivo_upload.getvalue(), "application/pdf")}
            data_form = {} if area_playbook == "Padrão Geral" else {"area_playbook": area_playbook}
            resp = requests.post(
                f"{API_URL}/jobs/contratos/analisar",
                files=files,
                data=data_form,
                headers=_auth_headers(),
                timeout=60,
            )
            if resp.status_code == 202:
                job = resp.json()
                st.session_state.ultimo_job_id = job["id"]
                st.success(f"Job enfileirado! ID: `{job['id']}`. Acompanhe na aba **Histórico & Governança**.")
            else:
                st.error(f"Erro ao enfileirar job: {resp.text}")
        except Exception as e:
            st.error(f"Erro inesperado: {e}")

    if executar_stream and arquivo_upload:
        progress_text = st.empty()
        progress_bar = st.progress(0)

        try:
            st.session_state.inicio_processamento = time.time()
            files = {"arquivo": (arquivo_upload.name, arquivo_upload.getvalue(), "application/pdf")}
            data_form = {} if area_playbook == "Padrão Geral" else {"area_playbook": area_playbook}
            with requests.post(
                f"{API_URL}/contratos/analisar",
                files=files,
                data=data_form,
                headers=_auth_headers(),
                stream=True,
                timeout=300,
            ) as response:
                if response.status_code != 200:
                    st.error(f"Erro na API: {response.text}")
                else:
                    for line in response.iter_lines():
                        if not line:
                            continue
                        data = json.loads(line)

                        if data.get("status") == "processando":
                            lote = data["lote_atual"]
                            total = data["total_lotes"]
                            lotes_concluidos = lote - 1
                            percentual = int((lotes_concluidos / total) * 100)

                            if lotes_concluidos > 0:
                                tempo_passado = time.time() - st.session_state.inicio_processamento
                                tempo_medio_por_lote = tempo_passado / lotes_concluidos
                            else:
                                tempo_medio_por_lote = 55

                            tempo_restante = int((total - lotes_concluidos) * tempo_medio_por_lote)
                            minutos = tempo_restante // 60
                            segundos = tempo_restante % 60

                            progress_text.info(
                                f"⏳ Ovid.IA está lendo o trecho {lote} de {total}... ({percentual}%) | "
                                f"🕒 Tempo restante: ~{minutos}m {segundos}s"
                            )
                            progress_bar.progress(percentual)

                        elif data.get("status") == "lote_concluido":
                            lote = data["lote_atual"]
                            total = data["total_lotes"]
                            percentual = int((lote / total) * 100)
                            progress_text.info(f"✅ Lote {lote} analisado! ({percentual}%)")
                            progress_bar.progress(percentual)

                        elif data.get("status") == "concluido":
                            progress_text.success("🎯 Análise Completa Finalizada!")
                            progress_bar.progress(100)
                            st.session_state.auditoria_resultado = data["resultado"]

        except requests.exceptions.ConnectionError:
            st.error("Falha de conexão: O Backend (FastAPI) não está rodando na porta 8000.")
        except Exception as e:
            st.error(f"Ocorreu um erro inesperado: {str(e)}")

    if st.session_state.auditoria_resultado:
        _renderizar_resultado_auditoria(st.session_state.auditoria_resultado)


elif menu == "Revisão Gramatical":
    st.header("✍️ Revisão Gramatical e Ortográfica")
    st.write("Faça o upload de uma minuta para o Ovid.IA caçar erros de português, digitação e concordância.")

    arquivo_upload = st.file_uploader("Arraste seu PDF aqui", type=["pdf"], key="gramatica")

    if st.button("Corrigir Gramática") and arquivo_upload:
        progress_text = st.empty()
        progress_bar = st.progress(0)

        try:
            st.session_state.inicio_processamento = time.time()
            files = {"arquivo": (arquivo_upload.name, arquivo_upload.getvalue(), "application/pdf")}
            with requests.post(
                f"{API_URL}/contratos/revisar_gramatica",
                files=files,
                headers=_auth_headers(),
                stream=True,
                timeout=300,
            ) as response:
                if response.status_code != 200:
                    st.error(f"Erro na API: {response.text}")
                else:
                    for line in response.iter_lines():
                        if not line:
                            continue
                        data = json.loads(line)

                        if data.get("status") == "processando":
                            lote = data["lote_atual"]
                            total = data["total_lotes"]
                            lotes_concluidos = lote - 1
                            percentual = int((lotes_concluidos / total) * 100)
                            progress_text.info(f"⏳ Ovid.IA lendo trecho {lote} de {total}... ({percentual}%)")
                            progress_bar.progress(percentual)
                        elif data.get("status") == "lote_concluido":
                            lote = data["lote_atual"]
                            total = data["total_lotes"]
                            percentual = int((lote / total) * 100)
                            progress_text.info(f"✅ Lote {lote} analisado! ({percentual}%)")
                            progress_bar.progress(percentual)
                        elif data.get("status") == "concluido":
                            progress_text.success("🎯 Revisão Completa Finalizada!")
                            progress_bar.progress(100)
                            st.session_state.gramatica_resultado = data["resultado"]
        except requests.exceptions.ConnectionError:
            st.error("Falha de conexão: O Backend (FastAPI) não está rodando na porta 8000.")
        except Exception as e:
            st.error(f"Erro inesperado: {str(e)}")

    if st.session_state.gramatica_resultado:
        dados = st.session_state.gramatica_resultado
        _exibir_aviso_escaneadas(dados.get("paginas_escaneadas"), dados.get("paginas_ocr_aplicado"))
        if dados["total_alertas"] > 0:
            st.success(f"Foram encontrados {dados['total_alertas']} erro(s) ortográfico(s).")
        else:
            st.success("Nenhum erro ortográfico ou de concordância encontrado!")

        for alerta in dados["alertas"]:
            pagina_info = f" | Pág. {alerta['pagina']}" if alerta.get("pagina") else ""
            titulo_alerta = f"[ERRO ORTOGRÁFICO] **BAIXO** | {alerta.get('clausula', 'Sem Cláusula')}{pagina_info}"
            st.info(f"✍️ {titulo_alerta}")
            st.write(f"**O que está errado:** {alerta.get('descricao_risco', '')}")
            st.write(f"**Como corrigir:** {alerta.get('recomendacao', '')}")
            st.markdown("---")


elif menu == "Busca de Jurisprudência":
    st.header("📚 Busca Semântica, Híbrida e Reranking (RAG)")
    st.write("Pesquise no acervo interno armazenado em PostgreSQL + pgvector (Air-Gap Local).")

    aba_buscar, aba_indexar = st.tabs(["🔍 Buscar Tese", "📥 Alimentar Acervo"])

    with aba_indexar:
        st.subheader("Adicionar nova Jurisprudência")
        texto_ementa = st.text_area("Cole aqui o texto da Ementa ou Acórdão:", height=200)
        tribunal = st.text_input("Tribunal (Ex: TJSP, STJ, TST):")

        if st.button("Indexar no Banco Vetorial"):
            if texto_ementa and tribunal:
                with st.spinner("Vetorizando o texto no PostgreSQL + pgvector..."):
                    payload = {"texto": texto_ementa, "metadados": {"tribunal": tribunal}}
                    resp = requests.post(
                        f"{API_URL}/jurisprudencia/indexar",
                        json=payload,
                        headers=_auth_headers(),
                        timeout=120,
                    )
                    if resp.status_code == 200:
                        st.success("✅ Ementa salva e vetorizada com sucesso!")
                    else:
                        st.error(f"Falha ao salvar no banco: {resp.text}")
            else:
                st.warning("Preencha o texto e o tribunal.")

    with aba_buscar:
        st.subheader("Consultar o Acervo")
        query_busca = st.text_input("Qual é a sua tese jurídica ou dúvida?")
        fonte_busca = st.radio(
            "Selecione a base de dados:",
            ["🔒 Acervo Local (PostgreSQL + pgvector + Reranker)", "☁️ API Externa (Escavador)"],
        )

        streaming_executado = False

        if st.button("Pesquisar com IA"):
            if query_busca:
                with st.spinner("O Ovid.IA está pesquisando as ementas e redigindo a resposta..."):
                    payload = {"query": query_busca}

                    if "Externa" in fonte_busca:
                        endpoint = f"{API_URL}/jurisprudencia/buscar_externo"
                        resp = requests.post(endpoint, json=payload, headers=_auth_headers(), timeout=60)
                        if resp.status_code == 200:
                            resultado = resp.json()
                            st.session_state.rag_resultado = {
                                "texto_acumulado": resultado.get("resposta_ia", "Sem resposta."),
                                "fontes": resultado.get("fontes", []),
                            }
                            st.session_state.rag_pergunta = query_busca
                        else:
                            st.error(f"Erro na busca: {resp.text}")
                    else:
                        endpoint = f"{API_URL}/jurisprudencia/buscar"
                        st.markdown("### 🤖 Parecer da IA")
                        parecer_placeholder = st.empty()
                        texto_acumulado = ""
                        fontes_recuperadas = []
                        streaming_executado = True

                        try:
                            with requests.post(
                                endpoint,
                                json=payload,
                                headers=_auth_headers(),
                                stream=True,
                                timeout=180,
                            ) as resp:
                                if resp.status_code != 200:
                                    st.error(f"Erro na busca: {resp.text}")
                                else:
                                    for line in resp.iter_lines():
                                        if not line:
                                            continue
                                        data = json.loads(line)
                                        status = data.get("status")

                                        if status == "no_results":
                                            parecer_placeholder.info(
                                                "Nenhum precedente encontrado na base de dados para esta busca."
                                            )
                                            st.session_state.rag_resultado = None
                                        elif status == "fontes":
                                            fontes_recuperadas = data.get("fontes", [])
                                        elif status == "token":
                                            texto_acumulado += data.get("token", "")
                                            parecer_placeholder.info(texto_acumulado + "▌")
                                        elif status == "erro":
                                            st.error(data.get("erro"))

                                    if texto_acumulado:
                                        parecer_placeholder.info(texto_acumulado)
                                        st.session_state.rag_resultado = {
                                            "texto_acumulado": texto_acumulado,
                                            "fontes": fontes_recuperadas,
                                        }
                                        st.session_state.rag_pergunta = query_busca
                        except Exception as e:
                            st.error(f"Erro ao conectar com a API de Streaming: {e}")

        if st.session_state.rag_resultado:
            if not streaming_executado:
                st.markdown("### 🤖 Parecer da IA")
                st.info(st.session_state.rag_resultado["texto_acumulado"])

            docx_buffer = gerar_docx_parecer(
                st.session_state.rag_pergunta,
                st.session_state.rag_resultado["texto_acumulado"],
            )
            st.download_button(
                label="📄 Exportar Parecer para Word (.docx)",
                data=docx_buffer,
                file_name="parecer_rag_ovid_ia.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                type="primary",
            )

            if st.session_state.rag_resultado["fontes"]:
                st.markdown("### 📄 Precedentes Utilizados (Acervo Interno)")
                for i, fonte in enumerate(st.session_state.rag_resultado["fontes"]):
                    trib = fonte.get("metadados", {}).get("tribunal") or fonte.get("metadados", {}).get("categoria", "N/A")
                    rerank_txt = (
                        f" | Rerank: {fonte['score_rerank']:.4f}"
                        if fonte.get("score_rerank") is not None
                        else ""
                    )
                    st.write(f"**Fonte {i + 1} ({trib}) - Distância: {fonte.get('score', 0):.4f}{rerank_txt}**")
                    st.write(f"> {fonte.get('texto_recuperado', '')}")
                    st.markdown("---")


elif menu == "Padronização de Peças (RAG)":
    st.header("🏛️ Padronização de Peças (RAG Small-to-Big + QA Disjuntor)")
    st.write(
        "Gere minutas clonando o Padrão Ouro do escritório no OneDrive/PostgreSQL, "
        "com auditoria automática determinística e LLM-as-a-Judge (máximo 3 tentativas)."
    )

    col_cfg1, col_cfg2, col_cfg3 = st.columns(3)
    with col_cfg1:
        tipo_peca = st.text_input("Tipo de Peça", value="Petição Inicial")
    with col_cfg2:
        categoria = st.selectbox(
            "Categoria (Pré-Filtro SQL/JSONB)",
            [
                "Todas",
                "Contencioso Cível e Tributário",
                "Direito Societário e M&A",
                "Direito Imobiliário e Rural",
                "Planejamento Sucessório e Família",
                "Contratos e Consultivo",
                "Trabalhista",
            ],
        )
    with col_cfg3:
        tom_desejado = st.selectbox(
            "Tom da Redação",
            ["Formal Jurídico", "Combativo / Contencioso", "Conciliatório / Consultivo"],
        )

    usar_padrao_ouro = st.checkbox("Baixar documento completo do OneDrive (Small-to-Big)", value=True)
    fatos_brutos = st.text_area("Descreva os fatos e pedidos do caso:", height=180)

    if st.button("Gerar Peça Padronizada"):
        if not fatos_brutos.strip():
            st.warning("Informe os fatos do caso antes de gerar a peça.")
        else:
            with st.spinner("Buscando Padrão Ouro, redigindo peça e executando Disjuntor de QA..."):
                try:
                    payload = {
                        "fatos_brutos": fatos_brutos,
                        "tipo_peca": tipo_peca,
                        "tom_desejado": tom_desejado,
                        "categoria": None if categoria == "Todas" else categoria,
                        "usar_padrao_ouro": usar_padrao_ouro,
                    }
                    resp = requests.post(
                        f"{API_URL}/pecas/padronizar",
                        json=payload,
                        headers=_auth_headers(),
                        timeout=300,
                    )
                    if resp.status_code == 200:
                        st.session_state.peca_resultado = {
                            "tipo_peca": tipo_peca,
                            "dados": resp.json(),
                        }
                    else:
                        st.error(f"Erro na API: {resp.text}")
                except requests.exceptions.ConnectionError:
                    st.error("Falha de conexão com o Backend na porta 8000.")
                except Exception as e:
                    st.error(f"Erro inesperado: {str(e)}")

    if st.session_state.peca_resultado:
        res = st.session_state.peca_resultado["dados"]
        qa = res.get("relatorio_qa", {})
        status_qa = qa.get("status", "desconhecido")

        col_m1, col_m2, col_m3, col_m4 = st.columns(4)
        with col_m1:
            if status_qa == "aprovado":
                st.success("✅ QA Aprovado")
            else:
                st.warning("⚠️ Revisão Humana Necessária")
        with col_m2:
            st.metric("Tentativas QA", f"{qa.get('tentativas', 1)}/3")
        with col_m3:
            st.metric("Pontuação Juiz LLM", f"{qa.get('pontuacao', 0)}/100")
        with col_m4:
            st.metric("Origem Padrão Ouro", res.get("origem_padrao_ouro", "N/A"))

        if res.get("documento_referencia"):
            st.caption(f"📄 Documento de Referência: `{res['documento_referencia']}`")

        alertas_qa = qa.get("alertas_pendentes") or []
        if alertas_qa:
            with st.expander("Alertas Pendentes do QA Disjuntor"):
                for alerta in alertas_qa:
                    st.warning(alerta)

        st.markdown("### 📝 Minuta Gerada")
        st.text_area("Texto da Peça", value=res.get("texto_gerado", ""), height=420, key="peca_texto_preview")

        docx_peca = gerar_docx_peca(
            tipo_peca=st.session_state.peca_resultado["tipo_peca"],
            texto_peca=res.get("texto_gerado", ""),
            documento_referencia=res.get("documento_referencia"),
        )
        st.download_button(
            label="📄 Exportar Peça para Word (.docx)",
            data=docx_peca,
            file_name="peca_padronizada_ovid_ia.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            type="primary",
        )


elif menu == "Resumo de Autos":
    st.header("📑 Intake: Resumo de Autos Processuais")
    st.write("Faça o upload de uma Petição Inicial ou autos completos para gerar a Ficha de Intake.")

    arquivo_autos = st.file_uploader("Arraste a Petição Inicial / Autos (PDF)", type=["pdf"], key="autos_upload")

    if arquivo_autos and st.button("Gerar Ficha de Intake"):
        with st.spinner("O Ovid.IA está segmentando os autos e estruturando a Ficha de Intake..."):
            files = {"arquivo": (arquivo_autos.name, arquivo_autos.getvalue(), "application/pdf")}
            resp = requests.post(
                f"{API_URL}/autos/resumir",
                files=files,
                headers=_auth_headers(),
                timeout=300,
            )
            if resp.status_code == 200:
                st.session_state.intake_resultado = resp.json()
            else:
                st.error(f"Erro ao processar PDF: {resp.text}")

    if st.session_state.intake_resultado:
        dados = st.session_state.intake_resultado
        st.success("Ficha de Intake gerada com sucesso!")
        _exibir_aviso_escaneadas(dados.get("paginas_escaneadas"), dados.get("paginas_ocr_aplicado"))

        if dados.get("total_paginas"):
            st.caption(
                f"📊 Cobertura: {dados.get('paginas_analisadas', dados['total_paginas'])} "
                f"de {dados['total_paginas']} página(s) analisadas (peças processuais priorizadas)."
            )

        if dados.get("indice_autos"):
            with st.expander("📑 Índice Estrutural dos Autos"):
                for bloco in dados["indice_autos"]:
                    st.write(f"- **{bloco.get('tipo')}**: págs. {bloco.get('pagina_inicio')}–{bloco.get('pagina_fim')}")

        col1, col2 = st.columns(2)
        with col1:
            st.markdown("### 🧑‍⚖️ Partes")
            st.write(f"**Parte Autora:** {dados.get('parte_autora', 'N/A')}")
            st.write(f"**Parte Ré:** {dados.get('parte_re', 'N/A')}")
        with col2:
            st.markdown("### 🏷️ Natureza da Ação")
            st.write(f"**Ação:** {dados.get('natureza_acao', 'N/A')}")
            st.metric(label="Valor da Causa", value=str(dados.get("valor_causa", "N/A")))

        st.markdown("---")
        st.markdown("### 📝 Síntese dos Fatos")
        st.info(dados.get("sintese_fatos", "N/A"))

        st.markdown("### 🎯 Pedidos Principais")
        for pedido in dados.get("pedidos_principais", []):
            st.markdown(f"- {pedido}")

        col_extra1, col_extra2 = st.columns(2)
        with col_extra1:
            with st.expander("Provas Listadas"):
                for prova in dados.get("provas_listadas", []):
                    st.write(f"- {prova}")
        with col_extra2:
            with st.expander("Tutela Antecipada (Liminar)"):
                st.write(dados.get("tutela_antecipada", "N/A"))

        st.markdown("---")
        docx_buffer = gerar_docx_intake(dados)
        st.download_button(
            label="📄 Exportar para Microsoft Word (.docx)",
            data=docx_buffer,
            file_name="ficha_intake_ovid_ia.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            type="primary",
        )


elif menu == "Gestão de Prazos":
    st.header("📅 Extração de Prazos Processuais")
    st.write("Faça o upload de uma intimação judicial (PDF) para extrair metadados e calcular o prazo fatal (CPC).")

    arquivo_upload = st.file_uploader("Arraste a Intimação/Publicação (PDF)", type=["pdf"], key="prazos")

    if st.button("Extrair Prazos") and arquivo_upload:
        with st.spinner("⏳ Lendo a intimação e calculando regras do CPC (feriados e recesso)..."):
            try:
                files = {"arquivo": (arquivo_upload.name, arquivo_upload.getvalue(), "application/pdf")}
                response = requests.post(
                    f"{API_URL}/prazos/extrair",
                    files=files,
                    headers=_auth_headers(),
                    timeout=180,
                )
                if response.status_code == 200:
                    st.session_state.prazos_resultado = response.json()
                else:
                    st.error(f"Erro na API: {response.text}")
            except requests.exceptions.ConnectionError:
                st.error("Falha de conexão com o Backend.")

    if st.session_state.prazos_resultado:
        dados = st.session_state.prazos_resultado
        _exibir_aviso_escaneadas(dados.get("paginas_escaneadas"), dados.get("paginas_ocr_aplicado"))
        alertas = dados.get("resultados", [])
        st.success(f"🎯 Extração Concluída em {dados.get('tempo_processamento', 0):.1f} segundos!")

        if not alertas:
            st.info("Nenhum prazo claro foi encontrado neste documento.")

        for alerta in alertas:
            criticidade = (alerta.get("criticidade") or "MEDIA").upper()
            cor = "🔴" if criticidade == "ALTA" else ("🟡" if criticidade == "MEDIA" else "🟢")
            st.subheader(f"{cor} {alerta.get('tipo_ato_judicial', 'Ato Indefinido')}")
            st.write(f"**Número do Processo:** {alerta.get('numero_processo', 'Não encontrado')}")
            st.write(f"**Dias de Prazo:** {alerta.get('dias_prazo', 'N/A')} dias úteis")
            st.write(f"**Data Fatal Estimada:** {alerta.get('data_fatal', 'Não calculado')}")
            st.markdown("---")


elif menu == "Consulta Datajud CNJ":
    st.header("⚖️ Consulta Pública do Datajud (CNJ)")
    st.write("Digite o número do processo (padrão CNJ) para consultar diretamente a API oficial do CNJ (Datajud).")

    cnj_input = st.text_input("Número do Processo (Ex: 0010410-63.2012.8.26.0361)")

    if st.button("Consultar no CNJ"):
        if not cnj_input:
            st.warning("Por favor, digite o número do processo.")
        else:
            with st.spinner("Consultando metadados na API Oficial do CNJ (Datajud)..."):
                try:
                    resp = requests.get(
                        f"{API_URL}/datajud/consultar/{cnj_input}",
                        headers=_auth_headers(),
                        timeout=30,
                    )
                    if resp.status_code == 200:
                        dados = resp.json()
                        if "erro" in dados:
                            st.error(dados["erro"])
                        else:
                            st.success("✅ Processo encontrado com sucesso!")
                            col1, col2 = st.columns(2)
                            with col1:
                                st.metric("Número CNJ", dados.get("numero", cnj_input))
                                st.write(f"**Classe:** {dados.get('classe', 'N/A')}")
                            with col2:
                                data_ajuiz = dados.get("data_ajuizamento", "N/A")
                                if data_ajuiz != "N/A" and "T" in data_ajuiz:
                                    data_ajuiz = data_ajuiz.split("T")[0]
                                st.metric("Data de Ajuizamento", data_ajuiz)
                                st.write(f"**Órgão Julgador:** {dados.get('orgao_julgador', 'N/A')}")

                            assuntos = dados.get("assunto", [])
                            if assuntos:
                                st.markdown("### 📌 Assuntos Principais")
                                for a in assuntos:
                                    st.write(f"- {a}")

                            movimentos = dados.get("movimentos", [])
                            if movimentos:
                                st.markdown("### 📜 Últimas 5 Movimentações")
                                for mov in movimentos:
                                    data_mov = mov.get("data", "")
                                    if "T" in data_mov:
                                        data_mov = data_mov.replace("T", " ")[:16]
                                    st.info(f"**{data_mov}** - {mov.get('descricao', '')}")
                    else:
                        st.error(f"Erro do Servidor: {resp.status_code}")
                except Exception as e:
                    st.error(f"Falha de conexão com o Backend: {e}")


elif menu == "Histórico & Governança":
    st.header("🏛️ Histórico, Playbooks & Governança LGPD")
    tab_jobs, tab_pb, tab_audit, tab_health = st.tabs(
        ["📋 Jobs & Histórico", "📖 Playbooks Jurídicos", "🛡️ Trilha de Auditoria", "🩺 Saúde do Sistema"]
    )

    with tab_jobs:
        if st.button("🔄 Atualizar Fila de Jobs"):
            st.rerun()
        try:
            r_jobs = requests.get(f"{API_URL}/jobs", headers=_auth_headers(), timeout=15)
            if r_jobs.status_code == 200:
                jobs = r_jobs.json()
                if not jobs:
                    st.info("Nenhum job assíncrono registrado ainda.")
                for job in jobs:
                    with st.expander(
                        f"[{job['status'].upper()}] {job['tipo']} — {job.get('nome_arquivo') or job['id']} ({job['progresso']}%)"
                    ):
                        st.progress(job["progresso"])
                        st.write(f"**Etapa:** {job['etapa_atual']} | **ID:** `{job['id']}`")
                        if job.get("erro"):
                            st.error(job["erro"])
                        if job.get("resultado") and job["tipo"] == "auditoria_contrato":
                            _renderizar_resultado_auditoria(job["resultado"])
                        elif job.get("resultado"):
                            st.json(job["resultado"])
            else:
                st.error(f"Erro ao carregar jobs: {r_jobs.text}")
        except Exception as e:
            st.error(f"Falha ao consultar jobs: {e}")

    with tab_pb:
        try:
            r_pb = requests.get(f"{API_URL}/playbooks", headers=_auth_headers(), timeout=15)
            if r_pb.status_code == 200:
                for pb in r_pb.json().get("playbooks", []):
                    st.subheader(f"📘 {pb['nome']} ({pb['area']})")
                    st.caption(pb.get("descricao", ""))
                    for regra in pb.get("regras", []):
                        st.write(f"- {regra}")
                    st.markdown("---")
        except Exception as e:
            st.error(f"Erro ao carregar playbooks: {e}")

        with st.expander("➕ Cadastrar / Atualizar Playbook (Admin)"):
            pb_nome = st.text_input("Nome do Playbook")
            pb_area = st.text_input("Área Jurídica")
            pb_desc = st.text_input("Descrição")
            pb_regras_txt = st.text_area("Regras (uma por linha)")
            if st.button("Salvar Playbook"):
                regras_lista = [l.strip() for l in pb_regras_txt.splitlines() if l.strip()]
                r_save = requests.post(
                    f"{API_URL}/playbooks",
                    json={"nome": pb_nome, "area": pb_area, "descricao": pb_desc, "regras": regras_lista},
                    headers=_auth_headers(),
                    timeout=15,
                )
                if r_save.status_code == 200:
                    st.success("Playbook salvo com sucesso!")
                    st.rerun()
                else:
                    st.error(f"Erro: {r_save.text}")

    with tab_audit:
        try:
            r_aud = requests.get(f"{API_URL}/auditoria/logs?limite=50", headers=_auth_headers(), timeout=15)
            if r_aud.status_code == 200:
                logs = r_aud.json().get("logs", [])
                if logs:
                    st.dataframe(logs, use_container_width=True)
                else:
                    st.info("Nenhum evento de auditoria registrado.")
            else:
                st.error(f"Erro ao consultar auditoria: {r_aud.text}")
        except Exception as e:
            st.error(f"Falha ao consultar auditoria: {e}")

    with tab_health:
        try:
            r_h = requests.get(f"{API_URL}/health", timeout=10)
            if r_h.status_code == 200:
                st.json(r_h.json())
            else:
                st.error(f"Status HTTP {r_h.status_code}")
        except Exception as e:
            st.error(f"Backend inacessível: {e}")
