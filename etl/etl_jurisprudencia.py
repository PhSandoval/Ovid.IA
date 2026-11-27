import os
import sys
import uuid
import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(BASE_DIR, "backend")
DATA_DIR = os.path.join(BASE_DIR, "data")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

try:
    from datasets import load_dataset
except ImportError:
    load_dataset = None

from app.config import settings
from app.services.embeddings import gerar_embeddings_em_lote
from app.services.vector_db import adicionar_documentos_em_lote, close_pool, inicializar_banco


def padronizar_dados(fonte_nome, df, map_processo, map_tribunal, map_ementa):
    lista_unificada = []
    df = df.fillna("")

    for _, row in df.iterrows():
        ementa = str(row.get(map_ementa, "")).strip()
        if not ementa or len(ementa) < 50:
            continue

        processo = str(row.get(map_processo, "N/A"))
        tribunal = str(row.get(map_tribunal, "Desconhecido"))
        lista_unificada.append(
            {
                "id_unico": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{fonte_nome}:{processo}:{ementa[:120]}")),
                "fonte": fonte_nome,
                "processo": processo,
                "tribunal": tribunal,
                "texto": ementa,
            }
        )

    return lista_unificada


def extrair_repojus(tribunal: str, limit: int = 1000):
    if not load_dataset:
        parquet_path = os.path.join(DATA_DIR, f"{tribunal}_reserva.parquet")
        if os.path.exists(parquet_path):
            return padronizar_dados(
                f"Reserva_{tribunal.upper()}",
                pd.read_parquet(parquet_path),
                "processo",
                "tribunal",
                "ementa",
            )
        return []

    print(f"Baixando {limit} registros de {tribunal.upper()}...")
    try:
        dataset_hf = load_dataset(
            "andrebadini/repojus",
            name=f"tribunal-{tribunal}",
            split=f"train[:{limit}]",
            token=settings.HF_TOKEN,
        )
        df_hf = dataset_hf.to_pandas()
    except Exception as e:
        print(f"⚠️ Falha ({e}). Usando Reserva...")
        try:
            parquet_path = os.path.join(DATA_DIR, f"{tribunal}_reserva.parquet")
            df_hf = pd.read_parquet(parquet_path)
        except Exception:
            return []

    return padronizar_dados(f"HuggingFace_{tribunal.upper()}", df_hf, "processo", "tribunal", "ementa")


def chunker(seq, size):
    return (seq[pos : pos + size] for pos in range(0, len(seq), size))


def rodar_pipeline_etl(batch_limit: int = 2500) -> None:
    print(f"🚀 Iniciando Pipeline ETL de Jurisprudência para PostgreSQL + pgvector ({batch_limit}/tribunal)...")
    inicializar_banco()

    try:
        dados_stj = extrair_repojus("stj", limit=batch_limit)
        dados_tjsp = extrair_repojus("tjsp", limit=batch_limit)
        dados_unificados = dados_stj + dados_tjsp
        total = len(dados_unificados)
        print(f"📦 Total de registros unificados prontos para injeção: {total}")

        if not dados_unificados:
            return

        batch_size = 100
        for i, lote in enumerate(chunker(dados_unificados, batch_size)):
            print(f"Processando Bloco {i + 1}/{(total // batch_size) + 1}...")
            textos = [doc["texto"] for doc in lote]
            vetores = gerar_embeddings_em_lote(textos, batch_size=32)

            payload_pg = [
                {
                    "id": doc["id_unico"],
                    "texto": doc["texto"],
                    "metadados": {
                        "fonte_origem": doc["fonte"],
                        "processo": doc["processo"],
                        "tribunal": doc["tribunal"],
                    },
                    "vetor": vetor,
                }
                for doc, vetor in zip(lote, vetores)
            ]
            adicionar_documentos_em_lote(payload_pg)

        print("✅ ETL Batch concluído no PostgreSQL + pgvector!")
    finally:
        close_pool()


if __name__ == "__main__":
    rodar_pipeline_etl(batch_limit=2500)
