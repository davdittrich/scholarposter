"""Tests for enrichment/pdf.py - PDF metadata and text extraction."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from scholarposter.enrichment.pdf import extract_pdf


@pytest.fixture
def pdf_bytes() -> bytes:
    return (Path(__file__).resolve().parent / "fixtures" / "sample_pdf.pdf").read_bytes()


@pytest.fixture
def invalid_pdf_bytes() -> bytes:
    return b"not a pdf at all"


class TestExtractPdfMetadata:
    def test_returns_title_from_docinfo(self, pdf_bytes: bytes) -> None:
        result, _ = extract_pdf(pdf_bytes)
        assert result["title"] == "Mechanism Design: A Survey"

    def test_returns_description_from_subject(self, pdf_bytes: bytes) -> None:
        result, _ = extract_pdf(pdf_bytes)
        assert "mechanism design" in result["description"].lower()

    def test_returns_empty_dict_on_invalid_bytes(self, invalid_pdf_bytes: bytes) -> None:
        assert extract_pdf(invalid_pdf_bytes) == ({}, None)

    def test_empty_bytes_returns_empty_dict(self) -> None:
        assert extract_pdf(b"") == ({}, None)


class TestExtractPdfText:
    def test_returns_string_for_valid_pdf(self, pdf_bytes: bytes) -> None:
        _, text = extract_pdf(pdf_bytes)
        assert isinstance(text, str) and len(text) > 0

    def test_extracts_meaningful_text(self, pdf_bytes: bytes) -> None:
        _, text = extract_pdf(pdf_bytes)
        assert text is not None
        # The fixture PDF is about mechanism design
        assert "mechanism" in text.lower() or "design" in text.lower()

    def test_max_pages_parameter_is_gone(self, pdf_bytes: bytes) -> None:
        with pytest.raises(TypeError):
            extract_pdf(pdf_bytes, max_pages=1)  # type: ignore[call-arg]


class TestExtractPdfTextAllPages:
    def test_reads_all_pages(self) -> None:
        import pymupdf
        doc = pymupdf.open()
        for i in range(1, 26):
            page = doc.new_page()
            page.insert_text((72, 72), f"Page {i} text" + (" MARKER25" if i == 25 else ""))
        _, text = extract_pdf(doc.tobytes())
        assert text is not None and "MARKER25" in text


class TestExtractPdfMetadataRobustness:
    """Non-string metadata values (PyMuPDF can return list or None)."""

    @staticmethod
    def _meta(metadata: dict) -> dict:
        mock_doc = MagicMock()
        mock_doc.metadata = metadata
        with patch("scholarposter.enrichment.pdf.pymupdf.open", return_value=mock_doc):
            return extract_pdf(b"fake")[0]

    def test_list_title_returns_first_element(self) -> None:
        assert self._meta({"title": ["My Title"], "subject": ""}).get("title") == "My Title"

    def test_none_title_omitted(self) -> None:
        assert "title" not in self._meta({"title": None, "subject": ""})

    def test_empty_list_title_omitted(self) -> None:
        assert "title" not in self._meta({"title": [], "subject": ""})

    def test_list_title_str_not_bracket_repr(self) -> None:
        assert "[" not in self._meta({"title": ["Bracketed Title"], "subject": ""}).get("title", "")


class TestEnrichPdfOpensOnce:
    def test_pdf_opened_once_and_closed(self, pdf_bytes: bytes, tmp_path: Path) -> None:
        import pymupdf

        from scholarposter.config import EnrichmentConfig
        from scholarposter.enrichment.pipeline import EnrichmentPipeline
        from scholarposter.models import LinkEnrichment
        from scholarposter.state import StateManager

        real_open = pymupdf.open
        opened: list = []

        def spy(*args, **kwargs):
            doc = real_open(*args, **kwargs)
            opened.append(doc)
            return doc

        pipeline = EnrichmentPipeline(config=EnrichmentConfig(), cache=StateManager(state_dir=tmp_path))
        link = LinkEnrichment(original_url="https://example.com/p.pdf")
        with (
            patch("scholarposter.enrichment.pipeline.download_media", return_value=pdf_bytes),
            patch("scholarposter.enrichment.pdf.pymupdf.open", side_effect=spy),
        ):
            result = pipeline._enrich_pdf(link, "https://example.com/p.pdf")
        assert result.title == "Mechanism Design: A Survey"
        assert result.body_text
        assert len(opened) == 1
        assert opened[0].is_closed
