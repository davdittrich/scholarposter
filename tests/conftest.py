"""Shared test builders."""
from __future__ import annotations

from typing import Optional

import httpx


def make_work(
    doi: str = "10.1/x",
    title: str = "Test Paper",
    year: int = 2024,
    cited_by_count: int = 5,
    is_oa: bool = True,
    openalex_id: str = "W123",
    referenced_works: Optional[list[str]] = None,
    publication_date: Optional[str] = None,
) -> dict:
    """One OpenAlex work record; publication_date defaults to YYYY-06-01."""
    return {
        "id": f"https://openalex.org/{openalex_id}",
        "doi": f"https://doi.org/{doi}",
        "title": title,
        "publication_date": publication_date or f"{year}-06-01",
        "cited_by_count": cited_by_count,
        "open_access": {"is_oa": is_oa},
        "referenced_works": referenced_works or [],
        "authorships": [],
        "abstract_inverted_index": None,
    }


def work_list_response(works: list[dict]) -> httpx.Response:
    return httpx.Response(200, json={"results": works, "meta": {"count": len(works)}})
