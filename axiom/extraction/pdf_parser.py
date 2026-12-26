"""Extract page-addressable evidence from the PDF text layer."""

from io import BytesIO
from time import monotonic
from urllib.parse import unquote, urlsplit

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from axiom.browser.http_fetcher import FetchBlockedError
from axiom.extraction.document_parser import DocumentBlock, ParsedDocument

_MAX_PAGES = 100
_MAX_TEXT = 1_000_000


def parse_pdf(
    url: str, raw: bytes | None, deadline: float
) -> tuple[ParsedDocument, list[dict[str, str]]]:
    title = unquote(urlsplit(url).path.rsplit("/", 1)[-1])[:300] or "PDF document"
    if raw is None:
        return ParsedDocument(url, title, (), ()), []

    blocks: list[DocumentBlock] = []
    warnings: list[dict[str, str]] = []
    remaining_text = _MAX_TEXT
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
                if not text:
                    warnings.append({"code": "pdf_missing_text"})
                    continue
                if len(text) > remaining_text:
                    text = text[:remaining_text]
                    warnings.append({"code": "truncated"})
                remaining_text -= len(text)
                blocks.extend((
                    DocumentBlock("heading", f"Page {number}", level=1),
                    DocumentBlock("paragraph", text),
                ))
    except (PyPdfError, ValueError, RecursionError, IndexError) as exc:
        raise FetchBlockedError("PDF could not be parsed.", code="unsupported", status=400) from exc
    return ParsedDocument(url, title, tuple(blocks), ()), warnings
