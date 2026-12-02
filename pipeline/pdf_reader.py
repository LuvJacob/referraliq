"""Step 1: read a PDF into per-page text and run raw-input quality checks.

No AI is involved here. We keep one string per PDF page so every later
citation can point to an exact page number.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

import pymupdf

# Below this many characters a page has no usable text layer (likely a scanned image).
# We do not run OCR; we flag the page instead of treating it as empty.
MIN_READABLE_CHARS = 50

# Fax footers ("P. 3 OF 10") and cover sheets ("PAGES: 10 (including this cover sheet)").
_FOOTER_COUNT = re.compile(r"\bP\.\s*\d+\s+OF\s+(\d+)\b", re.IGNORECASE)
_COVER_COUNT = re.compile(r"\bPAGES:\s*(\d+)\b", re.IGNORECASE)


@dataclass
class PageText:
    number: int  # 1-based PDF page number
    text: str

    @property
    def readable(self) -> bool:
        return len(self.text.strip()) >= MIN_READABLE_CHARS


@dataclass
class Packet:
    name: str
    pages: list[PageText]
    declared_page_count: int | None = None
    unreadable_pages: list[int] = field(default_factory=list)

    @property
    def missing_pages(self) -> bool:
        """True when the fax says it has more pages than the PDF contains."""
        return self.declared_page_count is not None and self.declared_page_count > len(self.pages)


def _declared_page_count(pages: list[PageText]) -> int | None:
    """Most common page count stated in fax footers or the cover sheet, if any."""
    counts: Counter[int] = Counter()
    for page in pages:
        for pattern in (_FOOTER_COUNT, _COVER_COUNT):
            for match in pattern.findall(page.text):
                counts[int(match)] += 1
    return counts.most_common(1)[0][0] if counts else None


def read_pdf(data: bytes, name: str) -> Packet:
    """Parse PDF bytes into a Packet. Raises ValueError if the file is not a readable PDF."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # PyMuPDF raises several exception types for corrupt files
        raise ValueError(f"Could not open PDF: {exc}") from exc

    with doc:
        pages = [PageText(number=i + 1, text=page.get_text("text")) for i, page in enumerate(doc)]

    return Packet(
        name=name,
        pages=pages,
        declared_page_count=_declared_page_count(pages),
        unreadable_pages=[p.number for p in pages if not p.readable],
    )
