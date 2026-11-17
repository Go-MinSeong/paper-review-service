"""Shared limits for user supplied PDF files."""

from fastapi import HTTPException, UploadFile

MAX_PDF_UPLOAD_BYTES = 100 * 1024 * 1024


def check_pdf_upload_size(file: UploadFile) -> int:
    """Reject oversized multipart uploads before copying them into the library."""
    try:
        file.file.seek(0, 2)
        size = file.file.tell()
        file.file.seek(0)
    except (AttributeError, OSError):
        raise HTTPException(400, "could not read uploaded PDF") from None
    if size > MAX_PDF_UPLOAD_BYTES:
        raise HTTPException(413, "PDF가 너무 큽니다 (최대 100 MB)")
    return size
