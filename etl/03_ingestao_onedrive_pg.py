import gc
import os
import sys
import uuid
from typing import Any, Dict, List

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(BASE_DIR, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.config import settings
from app.services.classificador import classificar_documento
from app.services.embeddings import gerar_embeddings_em_lote
from app.services.onedrive_service import baixar_arquivo_memoria, listar_arquivos_pasta
from app.services.parser import extrair_texto_bytes, fatiar_texto_semantico
from app.services.vector_db import (
    adicionar_documentos_em_lote,
    arquivo_ja_processado,
    close_pool,
    inicializar_banco,
)


def executar_pipeline(folder_id: str = settings.ONEDRIVE_FOLDER_ID) -> None:
    print(f"🚀 Iniciando Pipeline ETL Air-Gap (OneDrive -> PostgreSQL/pgvector). Pasta: {folder_id}")
    inicializar_banco()

    try:
        arquivos = listar_arquivos_pasta(folder_id=folder_id, recursivo=True)
        if not arquivos:
            print("Nenhum arquivo encontrado ou pasta vazia no OneDrive.")
            return

        print(f"📁 Encontrados {len(arquivos)} arquivo(s). Iniciando processamento em memória...")

        for arq in arquivos:
            item_id = arq["id"]
            nome = arq["nome"]
            caminho_rel = arq.get("caminho_relativo", nome)
            nome_lower = nome.lower()

            if not (nome_lower.endswith(".pdf") or nome_lower.endswith(".docx")):
                print(f"⏭️ Ignorando {nome} (formato não suportado)")
                continue

            if arquivo_ja_processado(item_id):
                print(f"✅ Arquivo já processado anteriormente: {caminho_rel}. Pulando...")
                continue

            print(f"⬇️ Baixando {caminho_rel} para a Memória RAM...")
            buffer_memoria = None
            try:
                buffer_memoria = baixar_arquivo_memoria(item_id)
                texto_completo = extrair_texto_bytes(buffer_memoria, nome)
            finally:
                if buffer_memoria is not None:
                    buffer_memoria.close()
                    del buffer_memoria
                gc.collect()

            if not texto_completo.strip():
                print(f"⚠️ Aviso: Nenhum texto legível encontrado em {caminho_rel}.")
                continue

            chunks = fatiar_texto_semantico(texto_completo, limite_caracteres=800, overlap=100)
            if not chunks:
                continue

            classificacao = classificar_documento(caminho_relativo=caminho_rel, nome_arquivo=nome)
            print(f"✂️ {len(chunks)} chunks extraídos. Gerando embeddings via Ollama...")
            vetores = gerar_embeddings_em_lote(chunks, batch_size=32)

            documentos_lote: List[Dict[str, Any]] = []
            for idx, (chunk, vetor) in enumerate(zip(chunks, vetores)):
                doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"onedrive://{item_id}#{idx}"))
                metadados = {
                    "onedrive_item_id": item_id,
                    "nome_arquivo": nome,
                    "caminho_relativo": caminho_rel,
                    "chunk_index": idx,
                    "origem": "onedrive",
                    **classificacao,
                }
                documentos_lote.append(
                    {
                        "id": doc_id,
                        "texto": chunk,
                        "metadados": metadados,
                        "vetor": vetor,
                    }
                )

            inseridos = adicionar_documentos_em_lote(documentos_lote)
            print(f"🎉 Sucesso! {caminho_rel}: {inseridos} chunk(s) ingerido(s) no PostgreSQL.")
    finally:
        close_pool()
        print("🏁 Pipeline ETL finalizado.")


if __name__ == "__main__":
    executar_pipeline()
