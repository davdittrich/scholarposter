"""PDF enrichment: metadata and text extraction via PyMuPDF and pymupdf4llm."""
from __future__ import annotations

from contextlib import closing
from typing import Optional

import pymupdf
import pymupdf4llm


def _first(value) -> str:
    """PyMuPDF can return a list or None for a metadata field."""
    if isinstance(value, list):
        value = value[0] if value else None
    return (value or "").strip()


def extract_pdf(pdf_bytes: bytes) -> tuple[dict, Optional[str]]:
    """Open the PDF once; return (metadata, markdown text).

    metadata has 'title' and/or 'description' (DocInfo title and subject).
    text is None if the PDF has no pages or no text.
    Both are empty (`{}`, None) if the bytes are invalid.
    """
    if not pdf_bytes:
        return {}, None
    try:
        with closing(pymupdf.open(stream=pdf_bytes, filetype="pdf")) as doc:
            meta = doc.metadata or {}
            result: dict = {}
            if title := _first(meta.get("title")):
                result["title"] = title
            # subject field maps to Dublin Core description
            if subject := _first(meta.get("subject")):
                result["description"] = subject
            try:
                text = pymupdf4llm.to_markdown(doc) if len(doc) else None
            except Exception:
                text = None
    except Exception:
        return {}, None

    return result, (text if text and text.strip() else None)
