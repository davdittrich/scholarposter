"""DOI detection from URLs/text and metadata lookup via Crossref API."""
from __future__ import annotations

import re
from typing import Optional

import httpx
from bs4 import BeautifulSoup

# Matches DOI suffix patterns: 10.XXXX/anything
_DOI_PATTERN = re.compile(r"10\.\d{4,9}/[-.;()/:\w]+")

# Sentence-terminating characters that should be stripped from the end of a DOI
# match. Note: ) is intentionally excluded because it can legitimately end a
# DOI suffix (e.g. 10.1000/xyz(2024)).
_TRAILING_PUNCT = ".;,:"


_RESOLVER_PREFIX = re.compile(r"^(?:https?://)?(?:dx\.)?doi\.org/", re.IGNORECASE)


def normalize_doi(doi: str) -> str:
    """Canonical DOI for comparison: no resolver prefix, lowercase (DOIs are case-insensitive)."""
    return _RESOLVER_PREFIX.sub("", doi.strip()).lower()


def _clean_doi(raw: str) -> str:
    """Strip trailing sentence punctuation from a DOI match."""
    return raw.rstrip(_TRAILING_PUNCT)


def detect_dois(urls: list[str], text: str) -> list[str]:
    """Detect DOIs in a list of URLs and a text string.

    Searches each URL and the full text with a DOI regex, deduplicates
    case-insensitively, and returns the DOIs in `normalize_doi` form.
    """
    found: dict[str, None] = {}

    for source in (*urls, text):
        for match in _DOI_PATTERN.finditer(source):
            cleaned = _clean_doi(match.group(0))
            if cleaned:
                found[normalize_doi(cleaned)] = None

    return list(found)


def lookup_doi(
    doi: str,
    etiquette_email: str = "",
    timeout: int = 5,
) -> Optional[dict]:
    """Look up a DOI via the Crossref API and return structured metadata.

    Returns a dict with keys: title, abstract (HTML-stripped), authors.
    Returns None only when Crossref answers 404 (the DOI does not exist).
    Raises on every other failure (network error, timeout, 5xx), so the caller
    can tell a permanent miss from a transient one.
    """
    resp = httpx.get(
        f"https://api.crossref.org/works/{doi}",
        headers={"User-Agent": f"scholarposter/1.0 (mailto:{etiquette_email or 'unknown@example.com'})"},
        timeout=timeout,
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()["message"]

    if data is None:
        return None

    result: dict = {}

    # Title: Crossref returns a list
    titles = data.get("title", [])
    result["title"] = titles[0] if titles else ""

    # Abstract: strip JATS/HTML markup
    raw_abstract = data.get("abstract", "")
    if raw_abstract:
        soup = BeautifulSoup(raw_abstract, "lxml")
        result["abstract"] = soup.get_text(separator=" ").strip()
    else:
        result["abstract"] = ""

    # Authors: list of "Given Family" strings
    raw_authors = data.get("author", [])
    authors = []
    for author in raw_authors:
        given = author.get("given", "")
        family = author.get("family", "")
        name = f"{given} {family}".strip()
        if name:
            authors.append(name)
    result["authors"] = authors

    # Publication year: prefer "issued", fall back to "published-print"
    # Use (x or {}) pattern because Crossref may return "issued": null
    issued = (data.get("issued") or {}).get("date-parts", [[None]])[0]
    if issued and issued[0]:
        result["year"] = issued[0]
    else:
        pub_print = (data.get("published-print") or {}).get("date-parts", [[None]])[0]
        if pub_print and pub_print[0]:
            result["year"] = pub_print[0]

    return result
