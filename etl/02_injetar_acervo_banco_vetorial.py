import csv
import os
import sys
import uuid
import docx
import pdfplumber
from tqdm import tqdm

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(BASE_DIR, "backend")
CSV_PATH = os.path.join(BASE_DIR, "data", "inventario_acervo_interno.csv")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.services.embeddings import gerar_embeddings_em_lote
from app.services.vector_db import adicionar_documentos_em_lote, close_pool, inicializar_banco


def extrair_texto_pdf(caminho: str) -> str:
    texto = ""
    try:
        with pdfplumber.open(caminho) as pdf:
            for page in pdf.pages[:10]:
                page_text = page.extract_text()
                if page_text:
                    texto += page_text + "\n"
    except Exception as e:
        print(f"Erro ao ler PDF {caminho}: {e}")
    return texto


def extrair_texto_docx(caminho: str) -> str:
    texto = ""
    try:
        doc = docx.Document(caminho)
        for para in doc.paragraphs[:50]:
            texto += para.text + "\n"
    except Exception as e:
        print(f"Erro ao ler DOCX {caminho}: {e}")
    return texto


def extrair_texto(caminho: str) -> str:
    ext = caminho.lower().split(".")[-1]
    if ext == "pdf":
        return extrair_texto_pdf(caminho)
    if ext in ["doc", "docx"]:
        return extrair_texto_docx(caminho)
    return ""


def chunker(seq, size):
    return (seq[pos : pos + size] for pos in range(0, len(seq), size))


def rodar_injecao() -> None:
    print("Iniciando leitura e injeção do acervo local no PostgreSQL + pgvector...")
    inicializar_banco()

    try:
        if not os.path.exists(CSV_PATH):
            print(f"⚠️ Arquivo {CSV_PATH} não encontrado. Rode 01_gerar_inventario_acervo.py primeiro.")
            return

        with open(CSV_PATH, mode="r", encoding="utf-8") as f:
            registros = list(csv.DictReader(f))

        documentos_validos = []
        for row in tqdm(registros, desc="Lendo PDFs e DOCXs"):
            caminho = row["Caminho_Absoluto"]
            if not os.path.exists(caminho):
                continue

            texto = extrair_texto(caminho).strip()
            if not texto or len(texto) < 100:
                continue

            texto_limpo = " ".join(texto.split()[:1000])
            documentos_validos.append(
                {
                    "id": str(uuid.uuid5(uuid.NAMESPACE_URL, caminho)),
                    "texto": texto_limpo,
                    "metadados": {
                        "fonte_origem": "Acervo Interno do Escritório",
                        "nome_arquivo": row.get("Nome_Arquivo", ""),
                        "categoria": row.get("Categoria", ""),
                        "tipo_documento": row.get("Tipo_Documento", ""),
                        "ano_documento": row.get("Ano_Documento", ""),
                        "status_padrao_ouro": str(row.get("Status_Padrao_Ouro", "")).lower() == "true",
                        "partes_envolvidas": row.get("Partes_Envolvidas", ""),
                        "numero_cnj": row.get("Numero_CNJ", ""),
                    },
                }
            )

        total = len(documentos_validos)
        print(f"Extraídos com sucesso: {total} documentos. Gerando embeddings via Ollama...")

        batch_size = 50
        for i, lote in enumerate(chunker(documentos_validos, batch_size)):
            print(f"Injetando lote {i + 1}/{(total // batch_size) + 1}...")
            textos = [doc["texto"] for doc in lote]
            vetores = gerar_embeddings_em_lote(textos, batch_size=32)

            payload_pg = [
                {
                    "id": doc["id"],
                    "texto": doc["texto"],
                    "metadados": doc["metadados"],
                    "vetor": vetor,
                }
                for doc, vetor in zip(lote, vetores)
            ]
            adicionar_documentos_em_lote(payload_pg)

        print("✅ Acervo injetado com sucesso no PostgreSQL + pgvector!")
    finally:
        close_pool()


if __name__ == "__main__":
    rodar_injecao()
