"""Local PDF rasterization and OCR in a deadline-limited child process."""

from contextlib import closing
import json
from math import sqrt
import subprocess
import sys
from time import monotonic

_MAX_PAGES = 4
_MAX_PIXELS = 3_000_000
_MAX_PAGE_TEXT = 20_000
_MAX_SECONDS = 10


def transcribe(raw: bytes, pages: list[int], deadline: float) -> dict[int, str]:
    selected = pages[:_MAX_PAGES]
    timeout = min(_MAX_SECONDS, deadline - monotonic())
    if not selected or timeout < 0.5:
        return {}
    process = subprocess.Popen(
        [sys.executable, "-m", "axiom.extraction.pdf_ocr", *map(str, selected)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        output, _ = process.communicate(raw, timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
    # Keep complete records when the deadline cuts off a later page.
    result: dict[int, str] = {}
    for line in output.splitlines():
        try:
            number, text = json.loads(line)
        except (ValueError, TypeError):
            continue
        if number in selected and isinstance(text, str):
            result[number] = text[:_MAX_PAGE_TEXT]
    return result


def _main() -> None:
    import pypdfium2
    from rapidocr_onnxruntime import RapidOCR

    recognize = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)
    with pypdfium2.PdfDocument(sys.stdin.buffer.read()) as document:
        for number in map(int, sys.argv[1:]):
            with closing(document[number - 1]) as page:
                width, height = page.get_size()
                if width <= 0 or height <= 0:
                    continue
                scale = min(2.5, sqrt(_MAX_PIXELS / (width * height)), 3000 / max(width, height))
                with closing(page.render(scale=scale)) as bitmap:
                    lines, _ = recognize(bitmap.to_numpy())
            text = "\n".join(line[1] for line in lines or []).strip()[:_MAX_PAGE_TEXT]
            if text:
                print(json.dumps([number, text]), flush=True)


if __name__ == "__main__":
    _main()
