import logging
import shutil

logger = logging.getLogger(__name__)


def ocr_disponivel() -> bool:
    """Retorna True se o binário Tesseract e pytesseract estiverem disponíveis no ambiente."""
    if not shutil.which("tesseract"):
        return False
    try:
        import pytesseract  # noqa: F401
        return True
    except ImportError:
        return False


def extrair_texto_ocr_pagina(
    pdf_doc,
    page_index: int,
    idioma: str = "por",
) -> str:
    """
    Renderiza uma página via pypdfium2 exclusivamente em memória RAM (PIL Image)
    e extrai o texto com Tesseract OCR.
    """
    import pytesseract

    bitmap = None
    pil_image = None
    try:
        page = pdf_doc[page_index]
        bitmap = page.render(scale=2.0)
        pil_image = bitmap.to_pil()
        texto = pytesseract.image_to_string(pil_image, lang=idioma)
        return (texto or "").strip()
    except Exception as exc:
        logger.warning("Falha ao aplicar OCR na página %s: %s", page_index + 1, exc)
        return ""
    finally:
        if pil_image is not None:
            pil_image.close()
        if bitmap is not None and hasattr(bitmap, "close"):
            bitmap.close()
