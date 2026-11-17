from io import BytesIO

import pytest
from fastapi import HTTPException, UploadFile

from paper_review.server import uploads


@pytest.mark.parametrize("handler", ["ingest", "save"])
def test_pdf_uploads_reject_over_limit_before_creating_files(
    handler, tmp_path, monkeypatch
):
    from paper_review.server import ingest, save

    monkeypatch.setattr(uploads, "MAX_PDF_UPLOAD_BYTES", 3)
    upload = UploadFile(filename="large.pdf", file=BytesIO(b"%PDF"))
    if handler == "ingest":
        monkeypatch.setattr(ingest, "_TMP_UPLOADS", tmp_path / "uploads")
        call = ingest.start_pdf_job(upload)
        expected_empty_dir = tmp_path / "uploads"
    else:
        import paper_review

        monkeypatch.setattr(paper_review, "SERVICE_ROOT", tmp_path)
        call = save.save_pdf_paper(upload, [], None)
        expected_empty_dir = tmp_path / "papers"

    with pytest.raises(HTTPException) as exc:
        import asyncio

        asyncio.run(call)
    assert exc.value.status_code == 413
    assert not expected_empty_dir.exists()


def test_pdf_upload_limit_accepts_exact_boundary(tmp_path, monkeypatch):
    from paper_review.server import uploads

    monkeypatch.setattr(uploads, "MAX_PDF_UPLOAD_BYTES", 4)
    upload = UploadFile(filename="ok.pdf", file=BytesIO(b"%PDF"))
    assert uploads.check_pdf_upload_size(upload) == 4


def test_reading_list_upload_rejects_bad_pdf_without_leaving_a_paper(
    tmp_path, monkeypatch
):
    import asyncio
    import paper_review
    from paper_review.server.save import save_pdf_paper

    monkeypatch.setattr(paper_review, "SERVICE_ROOT", tmp_path)
    upload = UploadFile(filename="bad.pdf", file=BytesIO(b"not a pdf"))
    with pytest.raises(HTTPException, match="not a valid PDF"):
        asyncio.run(save_pdf_paper(upload, [], None))
    assert not list(tmp_path.rglob("workbench.md"))


def test_reading_list_upload_streams_valid_pdf_to_library(tmp_path, monkeypatch):
    import asyncio
    import paper_review
    from paper_review.server.save import save_pdf_paper

    monkeypatch.setattr(paper_review, "SERVICE_ROOT", tmp_path)
    data = b"%PDF-1.4\nminimal test document"
    upload = UploadFile(filename="notes.pdf", file=BytesIO(data))
    result = asyncio.run(save_pdf_paper(upload, [], None))
    paper_dir = tmp_path / "papers" / "to_read" / result["slug"]
    assert result["pdf_ok"] is True
    assert (paper_dir / "original.pdf").read_bytes() == data
    assert (paper_dir / "workbench.md").exists()
