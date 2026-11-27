from datetime import date
import json
import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(BASE_DIR, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.services.grounding import segmentar_autos_por_pecas, verificar_grounding_alerta
from app.services.prazos import calcular_prazo_fatal
from app.services.qa_circuit_breaker import validar_deterministico
from app.services.reranker import reranquear_resultados


def executar_benchmark() -> int:
    dataset_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden_dataset.json")
    with open(dataset_path, "r", encoding="utf-8") as f:
        ds = json.load(f)

    total_casos = 0
    total_acertos = 0
    resultados_suites = []

    # 1. Prazos CPC
    acertos_prazos = 0
    for caso in ds["prazos_cpc"]:
        obtido = calcular_prazo_fatal(
            data_publicacao=date.fromisoformat(caso["data_publicacao"]),
            dias_uteis=caso["dias_uteis"],
            uf=caso["uf"],
            eh_disponibilizacao=caso["eh_disponibilizacao"],
        ).isoformat()
        if obtido == caso["esperado"]:
            acertos_prazos += 1
    total_casos += len(ds["prazos_cpc"])
    total_acertos += acertos_prazos
    resultados_suites.append(("Prazos CPC", acertos_prazos, len(ds["prazos_cpc"]), 0.0))

    # 2. Grounding Literal
    acertos_ground = 0
    for caso in ds["grounding_literal"]:
        res = verificar_grounding_alerta({"trecho_literal": caso["trecho_literal"]}, caso["texto_lote"], 4)
        if res["verificado_no_texto"] is caso["esperado"]:
            acertos_ground += 1
    total_casos += len(ds["grounding_literal"])
    total_acertos += acertos_ground
    resultados_suites.append(("Grounding Literal", acertos_ground, len(ds["grounding_literal"]), 0.0))

    # 3. QA Determinístico
    acertos_qa = 0
    for caso in ds["qa_deterministico"]:
        erros = validar_deterministico(caso["texto"])
        valido = len(erros) == 0
        if valido is caso["esperado_valido"]:
            acertos_qa += 1
    total_casos += len(ds["qa_deterministico"])
    total_acertos += acertos_qa
    resultados_suites.append(("QA Determinístico", acertos_qa, len(ds["qa_deterministico"]), 0.0))

    # 4. Reranker Jurídico (Precision@1)
    acertos_rerank = 0
    for caso in ds["reranker_juridico"]:
        candidatos = [
            {"id": "ruido-1", "texto_recuperado": caso["candidatos_ruido"][0], "score": 0.25, "score_rrf": 0.015},
            {"id": "alvo", "texto_recuperado": caso["candidato_relevante"], "score": 0.26, "score_rrf": 0.014},
            {"id": "ruido-2", "texto_recuperado": caso["candidatos_ruido"][1], "score": 0.29, "score_rrf": 0.012},
        ]
        top = reranquear_resultados(caso["query"], candidatos, limite=1)
        if top and top[0]["id"] == "alvo":
            acertos_rerank += 1
    total_casos += len(ds["reranker_juridico"])
    total_acertos += acertos_rerank
    resultados_suites.append(("Reranker Precision@1", acertos_rerank, len(ds["reranker_juridico"]), 0.0))

    # 5. Segmentação 1.000 páginas
    paginas_1000 = []
    for p in range(1, 1001):
        if 1 <= p <= 10:
            txt = f"PETIÇÃO INICIAL. Excelentíssimo Senhor Juiz. Página {p}."
        elif 11 <= p <= 810:
            txt = f"NOTA FISCAL DANFE {p} Boleto bancário."
        elif 850 <= p <= 870:
            txt = f"CONTESTAÇÃO com preliminares de mérito página {p}."
        elif 990 <= p <= 995:
            txt = f"SENTENÇA. Julgo procedente o pedido página {p}."
        else:
            txt = f"Certidão ordinatória página {p}."
        paginas_1000.append({"pagina": p, "texto": txt, "escaneada": False})

    t0 = time.perf_counter()
    seg = segmentar_autos_por_pecas(paginas_1000)
    ms_1000 = (time.perf_counter() - t0) * 1000
    tipos = {i["tipo"] for i in seg["indice_autos"]}
    ok_1000 = (
        {"Petição Inicial", "Contestação", "Sentença"}.issubset(tipos)
        and seg["paginas_ignoradas_anexos"] == 800
        and ms_1000 < 1000
    )
    total_casos += 1
    total_acertos += 1 if ok_1000 else 0
    resultados_suites.append(("Segmentação 1.000 págs", 1 if ok_1000 else 0, 1, ms_1000))

    taxa_global = (total_acertos / total_casos) * 100 if total_casos else 0.0

    print("\n================ OVID.IA GOLDEN BENCHMARK ================")
    for nome, ok, tot, ms in resultados_suites:
        extra = f" ({ms:.1f} ms)" if ms > 0 else ""
        print(f"- {nome:<26} {ok}/{tot} ({(ok / tot) * 100:5.1f}%){extra}")
    print("---------------------------------------------------------")
    print(f"ACURÁCIA GLOBAL: {total_acertos}/{total_casos} ({taxa_global:.1f}%)")
    print("=========================================================\n")

    return 0 if taxa_global >= 95.0 else 1


if __name__ == "__main__":
    raise SystemExit(executar_benchmark())
