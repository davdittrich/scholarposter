"""Bibliography export: BibTeX and Markdown formatting."""
from __future__ import annotations

import re
from collections import Counter

from scholarposter.models import BibliographyEntry

_BIBTEX_SPECIAL = str.maketrans({
    "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
    "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}", "\\": r"\textbackslash{}",
})


def _escape_bibtex(s: str) -> str:
    """Escape LaTeX/BibTeX special characters."""
    return s.translate(_BIBTEX_SPECIAL)


def _brace_safe(s: str) -> str:
    """Leave a raw doi/url value alone unless its braces are unbalanced, which breaks a braced field.

    bibtex accepts % & _ # ~ raw there; escaping them would write a backslash into the DOI.
    """
    depth = 0
    for ch in s:
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            break
    if depth == 0:
        return s
    return s.replace("{", "%7B").replace("}", "%7D")


def _bibtex_key(doi: str) -> str:
    """Generate a valid BibTeX key from DOI. Always starts with 'doi_'."""
    return "doi_" + re.sub(r"[^a-zA-Z0-9]", "_", doi)


def _letters(n: int) -> str:
    """1 -> a, 26 -> z, 27 -> aa."""
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(97 + r) + s
    return s


def to_bibtex(entries: list[BibliographyEntry]) -> str:
    """Format bibliography entries as BibTeX."""
    lines: list[str] = []
    bases = [_bibtex_key(e.doi) for e in entries]
    counts = Counter(bases)
    seen: Counter = Counter()
    for entry, key in zip(entries, bases):
        if counts[key] > 1:  # suffix a, b, c only on collision
            seen[key] += 1
            key += _letters(seen[key])
        year = str(entry.publication_year or entry.shared_at.year)
        authors = " and ".join(_escape_bibtex(a) for a in entry.authors) if entry.authors else ""
        lines.append(f"@article{{{key},")
        if authors:
            lines.append(f"  author = {{{authors}}},")
        lines.append(f"  title = {{{_escape_bibtex(entry.title)}}},")
        lines.append(f"  year = {{{year}}},")
        doi = _brace_safe(entry.doi)
        lines.append(f"  doi = {{{doi}}},")
        lines.append(f"  url = {{https://doi.org/{doi}}},")
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


def to_markdown(entries: list[BibliographyEntry]) -> str:
    """Format bibliography entries as Markdown reading list."""
    lines = ["# Shared Papers\n"]
    for entry in entries:
        authors = ", ".join(entry.authors) if entry.authors else "Unknown"
        year = entry.publication_year or entry.shared_at.year
        lines.append(f"- **{entry.title}** ({year}) — {authors}")
        lines.append(f"  DOI: [{entry.doi}](https://doi.org/{entry.doi})")
        if entry.abstract:
            snippet = entry.abstract[:200] + ("…" if len(entry.abstract) > 200 else "")
            lines.append(f"  *{snippet}*")
        lines.append("")
    return "\n".join(lines)
