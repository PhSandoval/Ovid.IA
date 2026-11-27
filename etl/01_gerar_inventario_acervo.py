import csv
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(BASE_DIR, "backend")
TARGET_DIR = os.path.join(BASE_DIR, "Acervo_Clientes")
OUTPUT_CSV = os.path.join(BASE_DIR, "data", "inventario_acervo_interno.csv")

if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.services.classificador import classificar_documento


def rodar_indexacao() -> None:
    print("Atualizando ETL de inventário com classificação padronizada...")
    registros = []

    if not os.path.exists(TARGET_DIR):
        print(f"⚠️ Diretório {TARGET_DIR} não encontrado. Nada a inventariar.")
        return

    for root, _, files in os.walk(TARGET_DIR):
        rel_dir = os.path.relpath(root, TARGET_DIR)
        for file in files:
            if file.startswith(".") or file.startswith("~"):
                continue
            meta = classificar_documento(caminho_relativo=rel_dir, nome_arquivo=file)
            registros.append(
                {
                    "Nome_Arquivo": file,
                    "Caminho_Absoluto": os.path.join(root, file),
                    "Categoria": meta["categoria"],
                    "Tipo_Documento": meta["tipo_documento"],
                    "Numero_CNJ": meta["numero_cnj"],
                    "Ano_Documento": meta["ano_documento"],
                    "Status_Padrao_Ouro": meta["status_padrao_ouro"],
                    "Partes_Envolvidas": meta["partes_envolvidas"],
                }
            )

    os.makedirs(os.path.dirname(OUTPUT_CSV), exist_ok=True)
    colunas = [
        "Nome_Arquivo",
        "Caminho_Absoluto",
        "Categoria",
        "Tipo_Documento",
        "Numero_CNJ",
        "Ano_Documento",
        "Status_Padrao_Ouro",
        "Partes_Envolvidas",
    ]

    with open(OUTPUT_CSV, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=colunas)
        writer.writeheader()
        writer.writerows(registros)

    print(f"✅ Sucesso! Inventário salvo em {OUTPUT_CSV} ({len(registros)} arquivos).")


if __name__ == "__main__":
    rodar_indexacao()
