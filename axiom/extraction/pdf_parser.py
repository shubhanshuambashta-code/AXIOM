"""Extract page-addressable evidence from the PDF text layer."""

from io import BytesIO
from time import monotonic
from urllib.parse import unquote, urlsplit

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from axiom.browser.http_fetcher import FetchBlockedError
from axiom.extraction.document_parser import DocumentBlock, ParsedDocument
from axiom.extraction.pdf_ocr import transcribe

_MAX_PAGES = 100
_MAX_TEXT = 1_000_000


def parse_pdf(
    url: str, raw: bytes | None, deadline: float, *, enable_ocr: bool = False
) -> tuple[ParsedDocument, list[dict[str, str]]]:
    title = unquote(urlsplit(url).path.rsplit("/", 1)[-1])[:300] or "PDF document"
    if raw is None:
        return ParsedDocument(url, title, (), ()), []

    blocks: list[DocumentBlock] = []
    warnings: list[dict[str, str]] = []
    remaining_text = _MAX_TEXT
    pages: dict[int, str] = {}
    if monotonic() >= deadline:
        raise TimeoutError("PDF extraction exceeded deadline.")
    try:
        with PdfReader(BytesIO(raw), strict=True) as reader:
            if reader.is_encrypted:
                raise FetchBlockedError("Encrypted PDF.", code="unsupported", status=400)
            for number, page in enumerate(reader.pages, start=1):
                if number > _MAX_PAGES or remaining_text <= 0:
                    warnings.append({"code": "truncated"})
                    break
                if monotonic() >= deadline:
                    raise TimeoutError("PDF extraction exceeded deadline.")
                text = (page.extract_text() or "").strip()
                if monotonic() >= deadline:
                    raise TimeoutError("PDF extraction exceeded deadline.")
                if len(text) > remaining_text:
                    text = text[:remaining_text]
                    warnings.append({"code": "truncated"})
                remaining_text -= len(text)
                pages[number] = text
    except (PyPdfError, ValueError, RecursionError, IndexError) as exc:
        raise FetchBlockedError("PDF could not be parsed.", code="unsupported", status=400) from exc
    missing = [number for number, text in pages.items() if not text]
    if missing and enable_ocr:
        try:
            recognized = transcribe(raw, missing, deadline)
        except OSError:
            recognized = {}
        for number, text in recognized.items():
            if len(text) > remaining_text:
                warnings.append({"code": "truncated"})
            pages[number] = text[:remaining_text]
            remaining_text -= len(pages[number])
        if any(pages[number] for number in recognized):
            warnings.append({"code": "pdf_ocr"})
        if len(recognized) < len(missing):
            warnings.append({"code": "pdf_ocr_unavailable"})
    if any(not text for text in pages.values()):
        warnings.append({"code": "pdf_missing_text"})
    for number, text in pages.items():
        if text:
            blocks.extend((
                DocumentBlock("heading", f"Page {number}", level=1),
                DocumentBlock("paragraph", text),
            ))
    return ParsedDocument(url, title, tuple(blocks), ()), warnings
