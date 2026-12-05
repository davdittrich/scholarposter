"""DOI normalisation shared by the state, discovery and enrichment layers (no heavy imports)."""
from __future__ import annotations

import re

_RESOLVER_PREFIX = re.compile(r"^(?:https?://)?(?:dx\.)?doi\.org/", re.IGNORECASE)


def normalize_doi(doi: str) -> str:
    """Canonical DOI for comparison: no resolver prefix, lowercase (DOIs are case-insensitive)."""
    return _RESOLVER_PREFIX.sub("", doi.strip()).lower()
