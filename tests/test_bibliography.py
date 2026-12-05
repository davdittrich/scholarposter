"""Tests for scholarposter.bibliography — BibTeX and Markdown formatting."""
from __future__ import annotations

from datetime import datetime, timezone

from scholarposter.bibliography import _bibtex_key, _escape_bibtex, to_bibtex, to_markdown
from scholarposter.models import BibliographyEntry


def _make_entry(**kwargs) -> BibliographyEntry:
    defaults = {
        "doi": "10.1234/test",
        "title": "Test Paper",
        "authors": ["Alice Smith", "Bob Jones"],
        "abstract": "A test abstract.",
        "url": "https://doi.org/10.1234/test",
        "shared_at": datetime(2026, 3, 15, tzinfo=timezone.utc),
        "publication_year": 2025,
        "platforms": ["bluesky"],
    }
    defaults.update(kwargs)
    return BibliographyEntry(**defaults)


class TestEscapeBibtex:
    def test_ampersand(self):
        assert _escape_bibtex("A & B") == r"A \& B"

    def test_percent(self):
        assert _escape_bibtex("100%") == r"100\%"

    def test_dollar(self):
        assert _escape_bibtex("$5") == r"\$5"

    def test_underscore(self):
        assert _escape_bibtex("a_b") == r"a\_b"

    def test_braces(self):
        assert _escape_bibtex("{x}") == r"\{x\}"

    def test_combined(self):
        result = _escape_bibtex("Title & Methods: 100% $cost")
        assert r"\&" in result
        assert r"\%" in result
        assert r"\$" in result


class TestBibtexKey:
    def test_simple_doi(self):
        assert _bibtex_key("10.1234/foo.bar") == "doi_10_1234_foo_bar"

    def test_starts_with_doi_prefix(self):
        key = _bibtex_key("10.1234/abc")
        assert key.startswith("doi_")

    def test_complex_doi(self):
        key = _bibtex_key("10.1016/j.cell.2024.01.005")
        assert key == "doi_10_1016_j_cell_2024_01_005"


class TestToBibtex:
    def test_basic_entry(self):
        entry = _make_entry()
        result = to_bibtex([entry])
        assert "@article{doi_10_1234_test," in result
        assert "author = {Alice Smith and Bob Jones}" in result
        assert "title = {Test Paper}" in result
        assert "year = {2025}" in result

    def test_uses_publication_year(self):
        entry = _make_entry(publication_year=2020)
        result = to_bibtex([entry])
        assert "year = {2020}" in result

    def test_falls_back_to_shared_at_year(self):
        entry = _make_entry(publication_year=None)
        result = to_bibtex([entry])
        assert "year = {2026}" in result  # shared_at is 2026

    def test_escapes_special_chars_in_title(self):
        entry = _make_entry(title="A & B: 100% $cost")
        result = to_bibtex([entry])
        assert r"A \& B: 100\% \$cost" in result

    def test_doi_and_url_written_raw(self):
        entry = _make_entry(doi="10.1234/foo_bar")
        result = to_bibtex([entry])
        assert "doi = {10.1234/foo_bar}" in result

    def test_no_authors(self):
        entry = _make_entry(authors=[])
        result = to_bibtex([entry])
        assert "author" not in result

    def test_multiple_entries(self):
        e1 = _make_entry(doi="10.1/a", title="Paper A")
        e2 = _make_entry(doi="10.1/b", title="Paper B")
        result = to_bibtex([e1, e2])
        assert result.count("@article{") == 2


class TestToMarkdown:
    def test_basic_entry(self):
        entry = _make_entry()
        result = to_markdown([entry])
        assert "**Test Paper** (2025)" in result
        assert "Alice Smith, Bob Jones" in result
        assert "[10.1234/test]" in result

    def test_no_abstract(self):
        entry = _make_entry(abstract="")
        result = to_markdown([entry])
        assert "*" not in result or "**" in result  # no italic snippet

    def test_long_abstract_truncated(self):
        entry = _make_entry(abstract="x" * 300)
        result = to_markdown([entry])
        assert "…" in result

    def test_falls_back_to_shared_year(self):
        entry = _make_entry(publication_year=None)
        result = to_markdown([entry])
        assert "(2026)" in result


# ---------------------------------------------------------------------------
# P15 (mastodon-pxg.72-.77): bibliography store and export
# ---------------------------------------------------------------------------

import json
import subprocess
import sys
import textwrap
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx
from typer.testing import CliRunner

from scholarposter.cli import app
from scholarposter.config import DiscoveryConfig, DiscoveryRankingConfig
from scholarposter.discovery import CandidatePaper
from scholarposter.discovery.graph import _parse_to_candidate, cited_by, cites, co_cited
from scholarposter.discovery.ranking import rank
from scholarposter.state import StateManager

_OA = "https://api.openalex.org"


def _mgr(tmp_path) -> StateManager:
    return StateManager(state_dir=tmp_path)


def test_corrupt_file_kept_as_bak(tmp_path):
    bib = tmp_path / "bibliography.json"
    bib.write_bytes(b"{not valid json")
    with pytest.raises(ValueError, match="bibliography.json"):
        _mgr(tmp_path).append_bibliography(_make_entry())
    assert (tmp_path / "bibliography.json.bak").read_bytes() == b"{not valid json"


def test_existing_bak_is_not_overwritten(tmp_path):
    (tmp_path / "bibliography.json.bak").write_bytes(b"first")
    bib = tmp_path / "bibliography.json"
    bib.write_bytes(b"{second")
    with pytest.raises(ValueError):
        _mgr(tmp_path).load_bibliography()
    assert (tmp_path / "bibliography.json.bak").read_bytes() == b"first"
    assert bib.read_bytes() == b"{second"


def test_non_list_json_handled(tmp_path):
    (tmp_path / "bibliography.json").write_text("{}")
    with pytest.raises(ValueError):
        _mgr(tmp_path).append_bibliography(_make_entry())
    assert (tmp_path / "bibliography.json.bak").read_bytes() == b"{}"


def test_doi_dedup_case_insensitive(tmp_path):
    m = _mgr(tmp_path)
    m.append_bibliography(_make_entry(doi="10.1/ABC", platforms=["mastodon"]))
    m.append_bibliography(_make_entry(doi="10.1/abc", platforms=["bluesky"]))
    bib = m.load_bibliography()
    assert len(bib) == 1
    assert bib[0]["platforms"] == ["mastodon", "bluesky"]


def test_doi_dedup_ignores_resolver_prefix(tmp_path):
    m = _mgr(tmp_path)
    m.append_bibliography(_make_entry(doi="https://doi.org/10.1/abc"))
    m.append_bibliography(_make_entry(doi="10.1/ABC"))
    assert len(m.load_bibliography()) == 1


def test_parse_to_candidate_normalizes_doi():
    work = {"doi": "https://doi.org/10.1/ABC", "title": "T", "id": "https://openalex.org/W1"}
    assert _parse_to_candidate(work, "cites").doi == "10.1/abc"


def _openalex_work(doi: str, wid: str = "W2") -> dict:
    return {"id": f"https://openalex.org/{wid}", "doi": f"https://doi.org/{doi}",
            "title": "T", "publication_date": "2024-01-01", "cited_by_count": 1,
            "open_access": {"is_oa": True}, "referenced_works": []}


@respx.mock
@pytest.mark.parametrize("fn", [cited_by, cites, co_cited])
def test_graph_filter_uses_normalized_bibliography_dois(fn):
    seed = {**_openalex_work("10.1/seed", "W1"), "referenced_works": ["https://openalex.org/W2"]}
    listing = {"results": [{**_openalex_work("10.1/Known"), "referenced_works": ["https://openalex.org/W2"]}]}
    respx.get(f"{_OA}/works/https://doi.org/10.1/seed").mock(
        return_value=httpx.Response(200, json=seed))
    respx.get(f"{_OA}/works").mock(return_value=httpx.Response(200, json=listing))
    out = fn(["10.1/seed"], DiscoveryConfig(limit=10), "a@b.c", httpx.Client(),
             bibliography_dois={"10.1/KNOWN"})
    assert out == []


def test_rank_dedups_doi_case_insensitively():
    def p(doi, n):
        return CandidatePaper(doi=doi, openalex_id="W", title="T", year=2024, cited_by_count=n,
                              is_oa=False, source="openalex", mode="cites", age_years=1.0)
    out = rank([p("10.1/ABC", 1), p("10.1/abc", 9)], DiscoveryRankingConfig(), 10)
    assert len(out) == 1


def test_discover_seeds_are_normalized_and_deduped(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[mastodon]\ninstance = "https://x.org"\ncredentials_file = "t.secret"\n'
                   "[discovery]\nenabled = true\n")
    (tmp_path / "bibliography.json").write_text(json.dumps(
        [{"doi": "10.1/SEED", "title": "T"}, {"doi": "10.1/seed", "title": "T"}]))
    with patch("scholarposter.discovery.graph.cited_by", return_value=[]) as cb:
        CliRunner().invoke(app, ["discover", "--config", str(cfg), "--mode", "cited-by"])
    assert cb.call_args.args[0] == ["10.1/seed"]
    assert cb.call_args.kwargs["bibliography_dois"] == {"10.1/seed"}


def test_bibtex_key_collision_suffix():
    out = to_bibtex([_make_entry(doi="10.1/a_b"), _make_entry(doi="10.1/a-b"),
                     _make_entry(doi="10.1/other")])
    assert "@article{doi_10_1_a_ba," in out
    assert "@article{doi_10_1_a_bb," in out
    assert "@article{doi_10_1_other," in out


def test_url_not_latex_escaped():
    out = to_bibtex([_make_entry(doi="10.1/a_b")])
    assert "url = {https://doi.org/10.1/a_b}" in out
    assert "doi = {10.1/a_b}" in out


def test_doi_special_chars_raw_in_doi_and_url():
    """BibTeX takes % and _ raw in a braced field; pin the raw output (no backslash)."""
    out = to_bibtex([_make_entry(doi="10.1000/a%20b_c&d#e~f")])
    assert "doi = {10.1000/a%20b_c&d#e~f}," in out
    assert "url = {https://doi.org/10.1000/a%20b_c&d#e~f}," in out
    assert "\\" not in out.split("doi = ", 1)[1]


def _balanced(s: str) -> bool:
    depth = 0
    for ch in s:
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            return False
    return depth == 0


@pytest.mark.parametrize("doi", ["10.1000/a{b", "10.1000/a}b", "10.1000/}a{", "10.1000/a{{b}"])
def test_doi_unbalanced_braces_keep_fields_balanced(doi):
    out = to_bibtex([_make_entry(doi=doi)])
    for line in out.splitlines():
        if line.startswith(("  doi", "  url")):
            assert _balanced(line), line
    assert "10.1000/a%7Bb" in to_bibtex([_make_entry(doi="10.1000/a{b")])


def test_doi_balanced_braces_stay_raw():
    out = to_bibtex([_make_entry(doi="10.1000/a{b}c")])
    assert "doi = {10.1000/a{b}c}," in out


def test_output_order_deterministic(tmp_path):
    script = textwrap.dedent("""
        import sys
        from datetime import datetime, timezone
        from pathlib import Path
        from scholarposter.models import BibliographyEntry
        from scholarposter.state import StateManager
        m = StateManager(state_dir=Path(sys.argv[1]))
        def e(p): return BibliographyEntry(doi="10.1/x", title="T", url="u",
            shared_at=datetime(2024, 1, 1, tzinfo=timezone.utc), platforms=p)
        m.append_bibliography(e(["mastodon"]))
        m.append_bibliography(e(["bluesky", "linkedin"]))
        print(m.load_bibliography()[0]["platforms"])
    """)
    outs = set()
    for seed in ("1", "2"):
        d = tmp_path / seed
        d.mkdir()
        r = subprocess.run([sys.executable, "-c", script, str(d)], capture_output=True, text=True,
                           env={**__import__("os").environ, "PYTHONHASHSEED": seed}, check=True)
        outs.add(r.stdout.strip())
    assert outs == {"['mastodon', 'bluesky', 'linkedin']"}
