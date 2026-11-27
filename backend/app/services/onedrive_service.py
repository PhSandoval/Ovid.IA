import io
import threading
from typing import Dict, List, Optional
import msal
import requests

from app.config import settings

SCOPES = ["https://graph.microsoft.com/.default"]
GRAPH_TIMEOUT_META = 30
GRAPH_TIMEOUT_DOWNLOAD = 60

_msal_lock = threading.Lock()
_msal_app: Optional[msal.ConfidentialClientApplication] = None


def credenciais_onedrive_configuradas() -> bool:
    """Retorna True se as credenciais MSAL e o identificador de drive/usuário estiverem definidos."""
    return bool(
        settings.ONEDRIVE_TENANT_ID
        and settings.ONEDRIVE_CLIENT_ID
        and settings.ONEDRIVE_CLIENT_SECRET
        and (settings.ONEDRIVE_DRIVE_ID or settings.ONEDRIVE_USER_ID)
    )


def _obter_msal_app() -> msal.ConfidentialClientApplication:
    """Singleton thread-safe do ConfidentialClientApplication para preservar o cache de tokens."""
    global _msal_app
    if not all(
        [
            settings.ONEDRIVE_TENANT_ID,
            settings.ONEDRIVE_CLIENT_ID,
            settings.ONEDRIVE_CLIENT_SECRET,
        ]
    ):
        raise ValueError(
            "Variáveis de ambiente do OneDrive ausentes no .env "
            "(ONEDRIVE_TENANT_ID, ONEDRIVE_CLIENT_ID, ONEDRIVE_CLIENT_SECRET)."
        )

    if _msal_app is None:
        with _msal_lock:
            if _msal_app is None:
                authority = f"https://login.microsoftonline.com/{settings.ONEDRIVE_TENANT_ID}"
                _msal_app = msal.ConfidentialClientApplication(
                    settings.ONEDRIVE_CLIENT_ID,
                    authority=authority,
                    client_credential=settings.ONEDRIVE_CLIENT_SECRET,
                )
    return _msal_app


def resetar_msal_app() -> None:
    """Reseta o singleton MSAL (útil em testes ou rotação de credenciais)."""
    global _msal_app
    with _msal_lock:
        _msal_app = None


def _obter_token_graph() -> str:
    """Autentica via Client Credentials Flow reutilizando token em cache quando válido."""
    app = _obter_msal_app()
    token_response = app.acquire_token_silent(SCOPES, account=None)
    if not token_response:
        token_response = app.acquire_token_for_client(scopes=SCOPES)

    if "access_token" in token_response:
        return token_response["access_token"]

    erro = token_response.get("error_description", str(token_response))
    raise RuntimeError(f"Falha ao autenticar no MS Graph: {erro}")


def _obter_drive_base_url(
    user_id: Optional[str] = None,
    drive_id: Optional[str] = None,
) -> str:
    """Constrói a URL base do Drive via ONEDRIVE_DRIVE_ID ou ONEDRIVE_USER_ID."""
    resolved_drive = drive_id or settings.ONEDRIVE_DRIVE_ID
    if resolved_drive:
        return f"https://graph.microsoft.com/v1.0/drives/{resolved_drive}"

    resolved_user = user_id or settings.ONEDRIVE_USER_ID
    if resolved_user:
        return f"https://graph.microsoft.com/v1.0/users/{resolved_user}/drive"

    raise ValueError(
        "Defina ONEDRIVE_USER_ID ou ONEDRIVE_DRIVE_ID no .env para acessar o OneDrive."
    )


def listar_arquivos_pasta(
    folder_id: Optional[str] = None,
    recursivo: bool = True,
    caminho_relativo: str = "",
    user_id: Optional[str] = None,
    drive_id: Optional[str] = None,
) -> List[Dict]:
    """
    Lista todos os arquivos de uma pasta no OneDrive corporativo seguindo paginação
    (@odata.nextLink) e, opcionalmente, percorrendo subpastas de forma recursiva.
    """
    target_folder = folder_id or settings.ONEDRIVE_FOLDER_ID or "root"
    token = _obter_token_graph()
    headers = {"Authorization": f"Bearer {token}"}
    base_url = _obter_drive_base_url(user_id=user_id, drive_id=drive_id)

    url: Optional[str] = f"{base_url}/items/{target_folder}/children"
    arquivos: List[Dict] = []

    while url:
        response = requests.get(url, headers=headers, timeout=GRAPH_TIMEOUT_META)
        response.raise_for_status()
        data = response.json()

        for item in data.get("value", []):
            nome = item.get("name", "")
            caminho_item = f"{caminho_relativo}/{nome}" if caminho_relativo else nome

            if "file" in item:
                arquivos.append(
                    {
                        "id": item["id"],
                        "nome": nome,
                        "mime_type": item["file"].get("mimeType", ""),
                        "tamanho_bytes": item.get("size", 0),
                        "caminho_relativo": caminho_item,
                    }
                )
            elif "folder" in item and recursivo:
                sub_arquivos = listar_arquivos_pasta(
                    folder_id=item["id"],
                    recursivo=True,
                    caminho_relativo=caminho_item,
                    user_id=user_id,
                    drive_id=drive_id,
                )
                arquivos.extend(sub_arquivos)

        url = data.get("@odata.nextLink")

    return arquivos


def baixar_arquivo_memoria(
    item_id: str,
    user_id: Optional[str] = None,
    drive_id: Optional[str] = None,
) -> io.BytesIO:
    """
    Faz o download do arquivo diretamente para io.BytesIO na RAM,
    sem gravar nenhum arquivo físico no disco local (Air-Gap / LGPD).
    """
    token = _obter_token_graph()
    headers = {"Authorization": f"Bearer {token}"}
    base_url = _obter_drive_base_url(user_id=user_id, drive_id=drive_id)
    url_metadados = f"{base_url}/items/{item_id}"

    resp_meta = requests.get(url_metadados, headers=headers, timeout=GRAPH_TIMEOUT_META)
    resp_meta.raise_for_status()
    meta = resp_meta.json()

    download_url = meta.get("@microsoft.graph.downloadUrl")
    if download_url:
        resp_download = requests.get(download_url, timeout=GRAPH_TIMEOUT_DOWNLOAD)
    else:
        resp_download = requests.get(
            f"{url_metadados}/content",
            headers=headers,
            timeout=GRAPH_TIMEOUT_DOWNLOAD,
        )

    resp_download.raise_for_status()

    buffer_memoria = io.BytesIO(resp_download.content)
    buffer_memoria.name = meta.get("name", f"{item_id}.pdf")
    buffer_memoria.seek(0)
    return buffer_memoria
