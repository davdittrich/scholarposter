"""Tests for scholarposter.discovery — citation graph traversal (US-014).

Replaces the old author-frequency discovery tests (extract_interests,
discover_papers). All tests use respx for deterministic httpx mocking.
"""
from __future__ import annotations

import json
import os
from unittest.mock import patch

import httpx
import pytest
import respx
from typer.testing import CliRunner

from scholarposter.cli import app
from scholarposter.config import DiscoveryConfig
from scholarposter.discovery import CandidatePaper
from scholarposter.discovery.graph import (
    cited_by,
    cites,
    co_cited,
    resolve_doi_to_openalex_id,
)
from tests.conftest import make_work as _make_work, work_list_response as _work_list_response

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

_EMAIL = "test@example.com"
_BASE = "https://api.openalex.org"

_DEFAULT_CFG = DiscoveryConfig(limit=10)


# ---------------------------------------------------------------------------
# CandidatePaper
# ---------------------------------------------------------------------------

class TestCandidatePaper:
    def test_dataclass_fields(self):
        p = CandidatePaper(
            doi="10.1/x",
            openalex_id="W123",
            title="Test",
            year=2024,
            cited_by_count=5,
            is_oa=True,
            source="openalex",
            mode="cited-by",
            age_years=1.5,
        )
        assert p.doi == "10.1/x"
        assert p.openalex_id == "W123"
        assert p.mode == "cited-by"

    def test_optional_year(self):
        p = CandidatePaper(
            doi="10.1/y", openalex_id="W9", title="T", year=None,
            cited_by_count=0, is_oa=False, source="openalex", mode="cites", age_years=0.0,
        )
        assert p.year is None


# ---------------------------------------------------------------------------
# resolve_doi_to_openalex_id
# ---------------------------------------------------------------------------

class TestResolveDoi:
    @respx.mock
    def test_successful_resolution(self):
        work = _make_work(doi="10.1/seed", openalex_id="W999")
        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=work)
        )
        client = httpx.Client()
        result = resolve_doi_to_openalex_id("10.1/seed", _EMAIL, client)
        assert result == "W999"

    @respx.mock
    def test_404_returns_none(self):
        respx.get(f"{_BASE}/works/https://doi.org/10.1/unknown").mock(
            return_value=httpx.Response(404)
        )
        client = httpx.Client()
        result = resolve_doi_to_openalex_id("10.1/unknown", _EMAIL, client)
        assert result is None

    @respx.mock
    def test_network_exception_returns_none(self):
        respx.get(f"{_BASE}/works/https://doi.org/10.1/bad").mock(
            side_effect=httpx.ConnectError("unreachable")
        )
        client = httpx.Client()
        result = resolve_doi_to_openalex_id("10.1/bad", _EMAIL, client)
        assert result is None

    @respx.mock
    def test_etiquette_email_injected_as_user_agent(self):
        """User-Agent header contains email for OpenAlex polite pool."""
        work = _make_work(doi="10.1/ua", openalex_id="W1")
        route = respx.get(f"{_BASE}/works/https://doi.org/10.1/ua").mock(
            return_value=httpx.Response(200, json=work)
        )
        client = httpx.Client()
        resolve_doi_to_openalex_id("10.1/ua", "polite@org.edu", client)
        request = route.calls[0].request
        assert "polite@org.edu" in request.headers.get("user-agent", "")

    @respx.mock
    def test_rn_stripped_from_etiquette_email(self):
        """\\r\\n in etiquette_email stripped before User-Agent — prevents CRLF injection."""
        work = _make_work(doi="10.1/inject", openalex_id="W1")
        route = respx.get(f"{_BASE}/works/https://doi.org/10.1/inject").mock(
            return_value=httpx.Response(200, json=work)
        )
        client = httpx.Client()
        resolve_doi_to_openalex_id("10.1/inject", "evil\r\nX-Injected: yes", client)
        request = route.calls[0].request
        ua = request.headers.get("user-agent", "")
        # CRLF stripped → no header injection possible
        assert "\r" not in ua
        assert "\n" not in ua

    @respx.mock
    def test_cache_hit_skips_network(self, tmp_path):
        """Cache hit on second call within TTL → HTTP not called again."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "discovery_cache.json")
        work = _make_work(doi="10.1/cached", openalex_id="W777")
        route = respx.get(f"{_BASE}/works/https://doi.org/10.1/cached").mock(
            return_value=httpx.Response(200, json=work)
        )
        client = httpx.Client()
        r1 = resolve_doi_to_openalex_id("10.1/cached", _EMAIL, client, cache=cache)
        r2 = resolve_doi_to_openalex_id("10.1/cached", _EMAIL, client, cache=cache)
        assert r1 == r2 == "W777"
        assert route.call_count == 1  # second call served from cache

    @respx.mock
    def test_cache_miss_then_store(self, tmp_path):
        """Cache miss → HTTP called → result stored; subsequent get returns value."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "discovery_cache.json")
        work = _make_work(doi="10.1/store", openalex_id="W888")
        respx.get(f"{_BASE}/works/https://doi.org/10.1/store").mock(
            return_value=httpx.Response(200, json=work)
        )
        client = httpx.Client()
        resolve_doi_to_openalex_id("10.1/store", _EMAIL, client, cache=cache, cache_ttl_hours=24)
        cached = cache.get("10.1/store")
        assert cached is not None
        assert cached["openalex_id"] == "W888"

    @respx.mock
    def test_404_not_stored_in_cache(self, tmp_path):
        """404 response → None returned; nothing written to cache."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "discovery_cache.json")
        respx.get(f"{_BASE}/works/https://doi.org/10.1/missing").mock(
            return_value=httpx.Response(404)
        )
        client = httpx.Client()
        resolve_doi_to_openalex_id("10.1/missing", _EMAIL, client, cache=cache)
        assert cache.get("10.1/missing") is None


# ---------------------------------------------------------------------------
# cited_by (T-20)
# ---------------------------------------------------------------------------

class TestCitedBy:
    @respx.mock
    def test_t20_basic_cited_by(self):
        """T-20: cited-by mode; DOI→OpenAlex ID resolution happens first."""
        seed_doi = "10.1/seed"
        seed_oa_id = "W100"
        seed_work = _make_work(doi=seed_doi, openalex_id=seed_oa_id)
        new_paper = _make_work(doi="10.1/new", title="New Paper", openalex_id="W200")

        # resolve call
        respx.get(f"{_BASE}/works/https://doi.org/{seed_doi}").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        # filter=cites:W100
        respx.get(f"{_BASE}/works").mock(return_value=_work_list_response([new_paper]))

        client = httpx.Client()
        result = cited_by([seed_doi], _DEFAULT_CFG, _EMAIL, client, bibliography_dois=set())

        assert len(result) == 1
        assert result[0].doi == "10.1/new"
        assert result[0].mode == "cited-by"

    @respx.mock
    def test_t23_bibliography_doi_excluded(self):
        """T-23: DOI already in bibliography never returned as candidate."""
        seed_doi = "10.1/seed"
        seed_work = _make_work(doi=seed_doi, openalex_id="W100")
        already_shared = _make_work(doi="10.1/already", openalex_id="W200")

        respx.get(f"{_BASE}/works/https://doi.org/{seed_doi}").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works").mock(
            return_value=_work_list_response([already_shared])
        )

        client = httpx.Client()
        result = cited_by(
            [seed_doi], _DEFAULT_CFG, _EMAIL, client,
            bibliography_dois={"10.1/already"},
        )
        assert len(result) == 0

    @respx.mock
    def test_resolve_failure_skips_doi(self):
        """DOI that can't be resolved to OpenAlex ID is skipped gracefully."""
        respx.get(f"{_BASE}/works/https://doi.org/10.1/x").mock(
            return_value=httpx.Response(404)
        )
        client = httpx.Client()
        result = cited_by(["10.1/x"], _DEFAULT_CFG, _EMAIL, client)
        assert result == []

    @respx.mock
    def test_t24_timeout_returns_empty(self):
        """T-24: network timeout → returns empty; no crash."""
        respx.get(f"{_BASE}/works/https://doi.org/10.1/slow").mock(
            side_effect=httpx.TimeoutException("timeout")
        )
        client = httpx.Client()
        result = cited_by(["10.1/slow"], _DEFAULT_CFG, _EMAIL, client)
        assert result == []

    @respx.mock
    def test_deduplicates_across_seeds(self):
        """Same DOI returned by two seeds → appears only once in result."""
        for seed_doi, oa_id in [("10.1/a", "W1"), ("10.1/b", "W2")]:
            respx.get(f"{_BASE}/works/https://doi.org/{seed_doi}").mock(
                return_value=httpx.Response(200, json=_make_work(doi=seed_doi, openalex_id=oa_id))
            )
        dup_paper = _make_work(doi="10.1/dup", openalex_id="W99")
        respx.get(f"{_BASE}/works").mock(return_value=_work_list_response([dup_paper]))

        client = httpx.Client()
        result = cited_by(["10.1/a", "10.1/b"], _DEFAULT_CFG, _EMAIL, client)
        assert len(result) == 1

    @respx.mock
    def test_api_error_continues_to_next_seed(self):
        """Source failure → WARNING logged; other seeds still processed."""
        bad = "10.1/bad"
        good = "10.1/good"
        new_paper = _make_work(doi="10.1/new", openalex_id="W50")

        respx.get(f"{_BASE}/works/https://doi.org/{bad}").mock(
            side_effect=httpx.ConnectError("fail")
        )
        respx.get(f"{_BASE}/works/https://doi.org/{good}").mock(
            return_value=httpx.Response(200, json=_make_work(doi=good, openalex_id="W10"))
        )
        respx.get(f"{_BASE}/works").mock(return_value=_work_list_response([new_paper]))

        client = httpx.Client()
        result = cited_by([bad, good], _DEFAULT_CFG, _EMAIL, client)
        assert len(result) == 1


# ---------------------------------------------------------------------------
# cites (T-21)
# ---------------------------------------------------------------------------

class TestCites:
    @respx.mock
    def test_t21_cites_no_crossref(self):
        """T-21: cites mode fetches referenced_works; no Crossref API called."""
        seed_doi = "10.1/seed"
        ref_paper = _make_work(doi="10.1/ref", openalex_id="W300")
        seed_work = _make_work(
            doi=seed_doi,
            openalex_id="W100",
            referenced_works=["https://openalex.org/W300"],
        )

        respx.get(f"{_BASE}/works/https://doi.org/{seed_doi}").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        # batch fetch by IDs
        respx.get(f"{_BASE}/works").mock(return_value=_work_list_response([ref_paper]))

        # Ensure no Crossref URL was called
        crossref_called = []
        respx.get("https://api.crossref.org/works/").mock(
            side_effect=lambda r: crossref_called.append(r) or httpx.Response(200, json={})
        )

        client = httpx.Client()
        result = cites([seed_doi], _DEFAULT_CFG, _EMAIL, client)

        assert len(result) == 1
        assert result[0].doi == "10.1/ref"
        assert result[0].mode == "cites"
        assert crossref_called == []  # T-21: no Crossref

    @respx.mock
    def test_empty_referenced_works(self):
        seed_work = _make_work(doi="10.1/empty", openalex_id="W1", referenced_works=[])
        respx.get(f"{_BASE}/works/https://doi.org/10.1/empty").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        client = httpx.Client()
        result = cites(["10.1/empty"], _DEFAULT_CFG, _EMAIL, client)
        assert result == []

    @respx.mock
    def test_404_seed_returns_empty(self):
        respx.get(f"{_BASE}/works/https://doi.org/10.1/missing").mock(
            return_value=httpx.Response(404)
        )
        client = httpx.Client()
        result = cites(["10.1/missing"], _DEFAULT_CFG, _EMAIL, client)
        assert result == []

    @respx.mock
    def test_bibliography_doi_excluded_from_cites(self):
        ref_doi = "10.1/ref"
        seed_work = _make_work(
            doi="10.1/seed", openalex_id="W1",
            referenced_works=["https://openalex.org/W300"],
        )
        ref_paper = _make_work(doi=ref_doi, openalex_id="W300")

        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works").mock(return_value=_work_list_response([ref_paper]))

        client = httpx.Client()
        result = cites(
            ["10.1/seed"], _DEFAULT_CFG, _EMAIL, client,
            bibliography_dois={ref_doi},
        )
        assert result == []

    @respx.mock
    def test_timeout_returns_empty(self):
        respx.get(f"{_BASE}/works/https://doi.org/10.1/slow").mock(
            side_effect=httpx.TimeoutException("timeout")
        )
        client = httpx.Client()
        result = cites(["10.1/slow"], _DEFAULT_CFG, _EMAIL, client)
        assert result == []


# ---------------------------------------------------------------------------
# co_cited
# ---------------------------------------------------------------------------

class TestCoCited:
    @respx.mock
    def test_returns_empty_when_no_citing_papers(self):
        """co_cited returns [] when no citing papers are found for the seed."""
        seed_work = _make_work(doi="10.1/x", openalex_id="W1")
        respx.get(f"{_BASE}/works/https://doi.org/10.1/x").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works").mock(
            return_value=httpx.Response(200, json={"results": [], "meta": {"count": 0}})
        )
        with httpx.Client() as client:
            result = co_cited(["10.1/x"], _DEFAULT_CFG, _EMAIL, client)
        assert result == []

    @respx.mock
    def test_returns_co_cited_papers(self):
        """co_cited returns papers frequently cited by citing papers."""
        seed_work = _make_work(doi="10.1/seed", openalex_id="W1")
        citing_work = {
            "id": "https://openalex.org/W2",
            "referenced_works": ["https://openalex.org/W99"],
        }
        co_cited_paper = _make_work(doi="10.1/cocited", openalex_id="W99", title="Co-Cited Paper")

        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works", params__contains={"filter": "cites:W1"}).mock(
            return_value=httpx.Response(200, json={"results": [citing_work], "meta": {"count": 1}})
        )
        respx.get(f"{_BASE}/works", params__contains={"filter": "ids.openalex:W99"}).mock(
            return_value=_work_list_response([co_cited_paper])
        )

        with httpx.Client() as client:
            result = co_cited(["10.1/seed"], _DEFAULT_CFG, _EMAIL, client)
        assert len(result) == 1
        assert result[0].title == "Co-Cited Paper"
        assert result[0].mode == "co-cited"

    @respx.mock
    def test_excludes_bibliography_dois(self):
        """co_cited excludes papers already in bibliography_dois."""
        seed_work = _make_work(doi="10.1/seed", openalex_id="W1")
        citing_work = {
            "id": "https://openalex.org/W2",
            "referenced_works": ["https://openalex.org/W99"],
        }
        co_cited_paper = _make_work(doi="10.1/cocited", openalex_id="W99", title="Co-Cited Paper")

        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works", params__contains={"filter": "cites:W1"}).mock(
            return_value=httpx.Response(200, json={"results": [citing_work], "meta": {"count": 1}})
        )
        respx.get(f"{_BASE}/works", params__contains={"filter": "ids.openalex:W99"}).mock(
            return_value=_work_list_response([co_cited_paper])
        )

        with httpx.Client() as client:
            result = co_cited(
                ["10.1/seed"], _DEFAULT_CFG, _EMAIL, client,
                bibliography_dois={"10.1/cocited"},
            )
        assert result == []


# ---------------------------------------------------------------------------
# DiscoveryCache
# ---------------------------------------------------------------------------

class TestDiscoveryCache:
    def test_cache_miss_returns_none(self, tmp_path):
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "discovery_cache.json")
        assert cache.get("10.1/x") is None

    def test_cache_set_and_get(self, tmp_path):
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "discovery_cache.json")
        cache.set("10.1/x", {"openalex_id": "W1"}, ttl_hours=24)
        result = cache.get("10.1/x")
        assert result is not None
        assert result["openalex_id"] == "W1"

    def test_expired_entry_returns_none(self, tmp_path):
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "discovery_cache.json")
        cache.set("10.1/x", {"openalex_id": "W1"}, ttl_hours=0)
        # TTL=0 means already expired
        assert cache.get("10.1/x") is None

    def test_cache_file_is_0o600(self, tmp_path):
        import stat
        from scholarposter.discovery.cache import DiscoveryCache
        cache_file = tmp_path / "discovery_cache.json"
        cache = DiscoveryCache(cache_file)
        cache.set("10.1/x", {"openalex_id": "W1"}, ttl_hours=24)
        mode = stat.S_IMODE(cache_file.stat().st_mode)
        assert mode == 0o600

    def test_prune_removes_expired_on_read(self, tmp_path):
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "discovery_cache.json")
        cache.set("10.1/expired", {"openalex_id": "W1"}, ttl_hours=0)
        cache.set("10.1/fresh", {"openalex_id": "W2"}, ttl_hours=24)
        # Both are in file; after prune, only fresh remains
        assert cache.get("10.1/expired") is None
        assert cache.get("10.1/fresh") is not None

    def test_missing_file_returns_none(self, tmp_path):
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "nonexistent.json")
        assert cache.get("10.1/any") is None


# ---------------------------------------------------------------------------
# discover CLI subcommand
# ---------------------------------------------------------------------------

cli_runner = CliRunner()

_DISC_TOML = (
    "[mastodon]\n"
    'instance = "https://fediscience.org"\n'
    'credentials_file = "test.secret"\n'
    "\n"
    "[discovery]\n"
    "\n"
    "[enrichment.crossref]\n"
    'etiquette_email = "test@test.com"\n'
)


def _make_bib(dois: list[str]) -> list[dict]:
    return [{"doi": d, "title": "T", "authors": ["A"]} for d in dois]


class TestDiscoverCmd:
    def test_no_bibliography_exits_1(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        # state.json without bibliography
        (tmp_path / "state.json").write_text("{}")
        result = cli_runner.invoke(app, ["discover", "--config", str(p)])
        assert result.exit_code == 1

    @respx.mock
    def test_mode_cited_by(self, tmp_path):
        """--mode cited-by calls cited_by(); results displayed."""
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        bib = _make_bib(["10.1/seed"])
        (tmp_path / "bibliography.json").write_text(json.dumps(bib))

        seed_work = _make_work(doi="10.1/seed", openalex_id="W1")
        new_paper = _make_work(doi="10.1/new", title="Fresh Paper", openalex_id="W2",
                               year=2025, cited_by_count=3, is_oa=True)

        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works").mock(return_value=_work_list_response([new_paper]))

        result = cli_runner.invoke(
            app, ["discover", "--config", str(p), "--mode", "cited-by"]
        )
        assert result.exit_code == 0
        assert "Fresh Paper" in result.output

    @respx.mock
    def test_mode_cites(self, tmp_path):
        """--mode cites calls cites()."""
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        bib = _make_bib(["10.1/seed"])
        (tmp_path / "bibliography.json").write_text(json.dumps(bib))

        seed_work = _make_work(
            doi="10.1/seed", openalex_id="W1",
            referenced_works=["https://openalex.org/W300"],
        )
        ref_paper = _make_work(doi="10.1/ref", title="Referenced Paper", openalex_id="W300",
                               year=2020, cited_by_count=100)

        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works").mock(return_value=_work_list_response([ref_paper]))

        result = cli_runner.invoke(
            app, ["discover", "--config", str(p), "--mode", "cites"]
        )
        assert result.exit_code == 0
        assert "Referenced Paper" in result.output

    @respx.mock
    def test_mode_co_cited_runs_algorithm(self, tmp_path):
        """--mode co-cited runs the co-cited algorithm."""
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        bib = _make_bib(["10.1/seed"])
        (tmp_path / "bibliography.json").write_text(json.dumps(bib))

        seed_work = _make_work(doi="10.1/seed", openalex_id="W1")
        # Citing paper references W99
        citing_work = {"id": "https://openalex.org/W2", "referenced_works": ["https://openalex.org/W99"]}
        co_cited_paper = _make_work(doi="10.1/cocited", openalex_id="W99", title="Co-Cited Paper")

        # Resolve seed DOI
        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        # Citing papers fetch (returns W2 with referenced_works=[W99])
        respx.get(f"{_BASE}/works", params__contains={"filter": "cites:W1"}).mock(
            return_value=httpx.Response(200, json={"results": [citing_work], "meta": {"count": 1}})
        )
        # Batch detail fetch
        respx.get(f"{_BASE}/works", params__contains={"filter": "ids.openalex:W99"}).mock(
            return_value=_work_list_response([co_cited_paper])
        )

        result = cli_runner.invoke(app, ["discover", "--config", str(p), "--mode", "co-cited"])
        assert result.exit_code == 0
        assert "Co-Cited Paper" in result.output

    @respx.mock
    def test_mode_all_includes_co_cited(self, tmp_path):
        """--mode all runs cited-by + cites + co-cited; co-cited paper appears in output."""
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        bib = _make_bib(["10.1/seed"])
        (tmp_path / "bibliography.json").write_text(json.dumps(bib))

        seed_work = _make_work(doi="10.1/seed", openalex_id="W1",
                               referenced_works=["https://openalex.org/W99"])
        paper_cited = _make_work(doi="10.1/c1", title="CitedBy", openalex_id="W2")
        paper_cites = _make_work(doi="10.1/c2", title="Cites", openalex_id="W99")
        paper_co_cited = _make_work(doi="10.1/cc1", title="CoCited", openalex_id="W50")
        # Citing paper for co-cited traversal: references W50
        citing_work_for_co = {
            "id": "https://openalex.org/W88",
            "referenced_works": ["https://openalex.org/W50"],
        }

        # Resolve seed → used by cited-by and co-cited
        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        # cited-by + co-cited citing-papers: both filter=cites:W1
        # Return citing_work_for_co which has referenced_works → co-cited picks up W50
        respx.get(f"{_BASE}/works", params__contains={"filter": "cites:W1"}).mock(
            return_value=httpx.Response(200, json={"results": [citing_work_for_co, paper_cited],
                                                   "meta": {"count": 2}})
        )
        # cites seed fetch: filter=ids.openalex:W99
        respx.get(f"{_BASE}/works", params__contains={"filter": "ids.openalex:W99"}).mock(
            return_value=_work_list_response([paper_cites])
        )
        # co-cited batch fetch: filter=ids.openalex:W50
        respx.get(f"{_BASE}/works", params__contains={"filter": "ids.openalex:W50"}).mock(
            return_value=_work_list_response([paper_co_cited])
        )

        result = cli_runner.invoke(
            app, ["discover", "--config", str(p), "--mode", "all"]
        )

        assert result.exit_code == 0
        assert "CoCited" in result.output

    @respx.mock
    def test_t24_timeout_exits_0_no_results(self, tmp_path):
        """T-24: OpenAlex timeout → exits 0; shows 'no new papers' message."""
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        bib = _make_bib(["10.1/seed"])
        (tmp_path / "bibliography.json").write_text(json.dumps(bib))

        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            side_effect=httpx.TimeoutException("timeout")
        )

        result = cli_runner.invoke(
            app, ["discover", "--config", str(p), "--mode", "cited-by"]
        )
        assert result.exit_code == 0

    def test_days_deprecated_warning(self, tmp_path):
        """--days emits deprecation warning to stderr."""
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        bib = _make_bib(["10.1/seed"])
        (tmp_path / "bibliography.json").write_text(json.dumps(bib))

        with patch("scholarposter.discovery.graph.cited_by", return_value=[]), \
             patch("scholarposter.discovery.graph.cites", return_value=[]):
            result = cli_runner.invoke(
                app, ["discover", "--config", str(p), "--days", "30", "--mode", "cited-by"],
                catch_exceptions=False,
            )
        # --days should emit deprecation warning
        assert "deprecated" in (result.output + (result.stderr or "")).lower()

    def test_invalid_mode_exits_2(self, tmp_path):
        """Unknown --mode value → exit 2 (usage error)."""
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        bib = _make_bib(["10.1/seed"])
        (tmp_path / "bibliography.json").write_text(json.dumps(bib))
        result = cli_runner.invoke(
            app, ["discover", "--config", str(p), "--mode", "typo-mode"]
        )
        assert result.exit_code == 2
        assert "Unknown" in result.output or "Unknown" in (result.stderr or "")

    def test_invalid_since_date_exits_2(self, tmp_path):
        """Lines 801-803: invalid --since date → exit 2."""
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        bib = _make_bib(["10.1/seed"])
        (tmp_path / "bibliography.json").write_text(json.dumps(bib))
        with patch("scholarposter.discovery.graph.cited_by", return_value=[]):
            result = cli_runner.invoke(
                app, ["discover", "--config", str(p), "--mode", "cited-by",
                       "--since", "bad-date"]
            )
        assert result.exit_code == 2

    @respx.mock
    def test_json_output_flag(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML)
        bib = _make_bib(["10.1/seed"])
        (tmp_path / "bibliography.json").write_text(json.dumps(bib))

        seed_work = _make_work(doi="10.1/seed", openalex_id="W1")
        paper = _make_work(doi="10.1/new", title="JSON Paper", openalex_id="W2")

        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works").mock(return_value=_work_list_response([paper]))

        result = cli_runner.invoke(
            app, ["discover", "--config", str(p), "--mode", "cited-by", "--json"]
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert isinstance(data, list)
        assert any(p["doi"] == "10.1/new" for p in data)

    def _setup(self, tmp_path, discovery_lines: str = ""):
        p = tmp_path / "config.toml"
        p.write_text(_DISC_TOML.replace("[discovery]\n", "[discovery]\n" + discovery_lines))
        (tmp_path / "bibliography.json").write_text(json.dumps(_make_bib(["10.1/seed"])))
        return p

    def test_config_modes_all_runs_three_modes(self, tmp_path):
        """discovery.modes = ["all"] expands to the three modes, like --mode all."""
        p = self._setup(tmp_path, 'modes = ["all"]\n')
        with patch("scholarposter.discovery.graph.cited_by", return_value=[]) as cb, \
             patch("scholarposter.discovery.graph.cites", return_value=[]) as ci, \
             patch("scholarposter.discovery.graph.co_cited", return_value=[]) as co:
            result = cli_runner.invoke(app, ["discover", "--config", str(p)])
        assert result.exit_code == 0
        assert (cb.call_count, ci.call_count, co.call_count) == (1, 1, 1)

    def test_config_unknown_mode_exits_2_naming_it(self, tmp_path):
        p = self._setup(tmp_path, 'modes = ["cited-by", "typo"]\n')
        with patch("scholarposter.discovery.graph.cited_by", return_value=[]) as cb:
            result = cli_runner.invoke(app, ["discover", "--config", str(p)])
        assert result.exit_code == 2
        assert "Unknown mode 'typo'" in result.output
        cb.assert_not_called()

    @respx.mock
    def test_config_limit_caps_results_without_flag(self, tmp_path):
        """No --limit: discovery.limit applies; --limit overrides it."""
        p = self._setup(tmp_path, "limit = 50\n")
        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=_make_work(doi="10.1/seed", openalex_id="W1"))
        )
        papers = [_make_work(doi=f"10.1/p{i}", openalex_id=f"W{i + 10}", title=f"P{i}")
                  for i in range(30)]
        respx.get(f"{_BASE}/works").mock(return_value=_work_list_response(papers))
        base = ["discover", "--config", str(p), "--mode", "cited-by", "--json"]
        assert len(json.loads(cli_runner.invoke(app, base).stdout)) == 30
        assert len(json.loads(cli_runner.invoke(app, base + ["--limit", "5"]).stdout)) == 5

    @respx.mock
    def test_json_with_email_digest_sends_digest(self, tmp_path):
        """--json replaces only the table: the digest still goes out, stdout stays JSON."""
        p = self._setup(tmp_path, 'digest_email = "digest@example.com"\n')
        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=_make_work(doi="10.1/seed", openalex_id="W1"))
        )
        respx.get(f"{_BASE}/works").mock(
            return_value=_work_list_response([_make_work(doi="10.1/new", openalex_id="W2")])
        )
        sent = []

        class FakeSMTP:
            def __init__(self, *a, **kw): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def ehlo(self): pass
            def has_extn(self, name): return True
            def starttls(self, context=None): pass
            def send_message(self, msg): sent.append(msg)

        with patch("smtplib.SMTP", FakeSMTP):
            result = cli_runner.invoke(
                app, ["discover", "--config", str(p), "--mode", "cited-by", "--json",
                      "--email-digest"])
        assert result.exit_code == 0
        assert len(sent) == 1
        assert [w["doi"] for w in json.loads(result.stdout)] == ["10.1/new"]

    def test_json_without_results_keeps_stdout_clean(self, tmp_path):
        p = self._setup(tmp_path)
        with patch("scholarposter.discovery.graph.cited_by", return_value=[]):
            result = cli_runner.invoke(
                app, ["discover", "--config", str(p), "--mode", "cited-by", "--json"])
        assert result.exit_code == 0
        assert result.stdout == ""
        assert "No new papers" in result.stderr


# ---------------------------------------------------------------------------
# Coverage — internal helpers and error branches
# ---------------------------------------------------------------------------

class TestGraphInternals:
    """Direct-call tests to cover error branches in graph.py helpers."""

    def test_parse_year_invalid_prefix_returns_none(self):
        from scholarposter.discovery.graph import _parse_year
        work = {"publication_date": "abcd-01-01"}
        assert _parse_year(work) is None

    def test_parse_year_short_date_returns_none(self):
        from scholarposter.discovery.graph import _parse_year
        work = {"publication_date": "202"}  # < 4 chars
        assert _parse_year(work) is None

    def test_compute_age_years_none_returns_zero(self):
        from scholarposter.discovery.graph import _compute_age_years
        assert _compute_age_years(None) == 0.0

    def test_parse_to_candidate_missing_doi_returns_none(self):
        from scholarposter.discovery.graph import _parse_to_candidate
        work = {"id": "https://openalex.org/W1", "title": "T", "doi": ""}
        assert _parse_to_candidate(work, "cited-by") is None

    def test_parse_to_candidate_missing_title_returns_none(self):
        from scholarposter.discovery.graph import _parse_to_candidate
        work = {"id": "https://openalex.org/W1", "doi": "https://doi.org/10.1/x"}
        assert _parse_to_candidate(work, "cites") is None

    @respx.mock
    def test_cited_by_filter_nonhttp200_logs_warning(self):
        """Lines 141-142: filter call returns 429 → warning + continue."""
        seed_work = _make_work(doi="10.1/seed", openalex_id="W1")
        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works").mock(return_value=httpx.Response(429))

        client = httpx.Client()
        result = cited_by(["10.1/seed"], _DEFAULT_CFG, _EMAIL, client)
        assert result == []

    @respx.mock
    def test_cited_by_filter_raises_exception(self):
        """Lines 147-148: exception from filter call caught; returns empty."""
        seed_work = _make_work(doi="10.1/seed", openalex_id="W1")
        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works").mock(side_effect=httpx.ConnectError("fail"))

        client = httpx.Client()
        result = cited_by(["10.1/seed"], _DEFAULT_CFG, _EMAIL, client)
        assert result == []

    @respx.mock
    def test_cites_batch_fetch_nonhttp200(self):
        """Lines 198-199: batch fetch returns 500 → warning + continue."""
        seed_work = _make_work(
            doi="10.1/seed", openalex_id="W1",
            referenced_works=["https://openalex.org/W300"],
        )
        respx.get(f"{_BASE}/works/https://doi.org/10.1/seed").mock(
            return_value=httpx.Response(200, json=seed_work)
        )
        respx.get(f"{_BASE}/works").mock(return_value=httpx.Response(500))

        client = httpx.Client()
        result = cites(["10.1/seed"], _DEFAULT_CFG, _EMAIL, client)
        assert result == []


class TestCacheInternals:
    """Tests for error branches in DiscoveryCache."""

    def test_get_corrupt_entry_returns_none(self, tmp_path):
        """Lines 33-34: entry with bad expires_at returns None."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache_file = tmp_path / "cache.json"
        cache_file.write_text(json.dumps({"10.1/x": {"value": {}, "expires_at": "not-a-date"}}))
        cache = DiscoveryCache(cache_file)
        assert cache.get("10.1/x") is None

    def test_read_corrupt_json_returns_empty(self, tmp_path):
        """Lines 60-61: corrupt JSON file → _read returns {}."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache_file = tmp_path / "cache.json"
        cache_file.write_bytes(b"{corrupt json")
        cache = DiscoveryCache(cache_file)
        assert cache.get("10.1/x") is None

    def test_write_lock_contention_skips_write(self, tmp_path):
        """Lines 80-82: LOCK_NB raises OSError → write skipped; no crash."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "cache.json")
        with patch("fcntl.flock", side_effect=OSError("busy")):
            cache.set("10.1/x", {"openalex_id": "W1"}, ttl_hours=24)
        # Write was skipped — file should not exist
        assert not (tmp_path / "cache.json").exists()

    def test_lock_contention_close_also_fails(self, tmp_path):
        """Lines 84-85: flock raises AND os.close raises → error swallowed; no crash."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "cache.json")

        def close_that_fails_on_lock(fd):
            # Fail the first close (lock FD on contention path)
            raise OSError("close fail")

        with patch("fcntl.flock", side_effect=OSError("busy")), \
             patch("scholarposter.discovery.cache.os.close", side_effect=close_that_fails_on_lock):
            cache.set("10.1/x", {"openalex_id": "W1"}, ttl_hours=24)
        # No crash; file was not created
        assert not (tmp_path / "cache.json").exists()

    def test_lock_open_failure_skips_write(self, tmp_path):
        """Lines 83-85: os.open for lock file fails → write skipped."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "cache.json")
        with patch("scholarposter.discovery.cache.os.open", side_effect=OSError("no perms")):
            cache.set("10.1/x", {"openalex_id": "W1"}, ttl_hours=24)
        assert not (tmp_path / "cache.json").exists()

    def test_write_failure_logged(self, tmp_path):
        """Lines 101-106: os.write failure → logged; no crash."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "cache.json")
        real_open = os.open

        call_count = [0]

        def selective_fail(path, flags, mode=0o666):
            call_count[0] += 1
            fd = real_open(path, flags, mode)
            if call_count[0] == 2:  # second os.open = tmp file
                os.close(fd)
                raise OSError("disk full")
            return fd

        with patch("scholarposter.discovery.cache.os.open", side_effect=selective_fail):
            cache.set("10.1/x", {"openalex_id": "W1"}, ttl_hours=24)
        # Write failed — no cache file written
        assert not (tmp_path / "cache.json").exists()

    def test_write_failure_and_unlink_fails(self, tmp_path):
        """Lines 105-106: os.unlink also fails in write-error cleanup; error swallowed."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "cache.json")
        # os.open raises on the tmp file write attempt
        real_open = os.open
        call_count = [0]

        def fail_second(path, flags, mode=0o666):
            call_count[0] += 1
            if call_count[0] == 2:
                raise OSError("disk full")
            return real_open(path, flags, mode)

        with patch("scholarposter.discovery.cache.os.open", side_effect=fail_second), \
             patch("scholarposter.discovery.cache.os.unlink", side_effect=OSError("busy")):
            cache.set("10.1/x", {"v": 1}, ttl_hours=24)
        # Both write and unlink failed; file was not created
        assert not (tmp_path / "cache.json").exists()

    def test_finally_oserror_swallowed(self, tmp_path):
        """Lines 111-112: lock release failure is swallowed."""
        from scholarposter.discovery.cache import DiscoveryCache
        cache = DiscoveryCache(tmp_path / "cache.json")
        # First flock = acquire (succeed), second = release (fail)
        with patch("fcntl.flock", side_effect=[None, OSError("release fail")]):
            cache.set("10.1/x", {"v": 1}, ttl_hours=24)
        # Write completed despite lock release failure
        assert (tmp_path / "cache.json").exists()


class TestDiscoveryTotality:
    def test_half_life_zero_no_crash(self):
        from pydantic import ValidationError
        from scholarposter.config import DiscoveryRankingConfig
        with pytest.raises(ValidationError):
            DiscoveryRankingConfig(recency_half_life_years=0)

    def test_limit_below_one_rejected_above_100_clamped(self):
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            DiscoveryConfig(limit=0)
        assert DiscoveryConfig(limit=101).limit == 100

    @respx.mock
    def test_sixty_ids_batched(self):
        from scholarposter.discovery.graph import co_cited
        cfg = DiscoveryConfig(limit=100)
        seed_work = _make_work(doi="10.1/s", openalex_id="W1")
        refs = [f"https://openalex.org/W{i}" for i in range(1000, 1160)]
        respx.get(f"{_BASE}/works/https://doi.org/10.1/s").mock(
            return_value=httpx.Response(200, json=seed_work))
        respx.get(f"{_BASE}/works").mock(return_value=httpx.Response(
            200, json={"results": [{"id": "x", "referenced_works": refs}]}))
        co_cited(["10.1/s"], cfg, _EMAIL, httpx.Client(), bibliography_dois=set())
        for call in respx.calls:
            q = call.request.url.params
            if "per_page" in q:
                assert int(q["per_page"]) <= 100
            f = q.get("filter", "")
            if f.startswith("ids.openalex:"):
                assert len(f.split(":", 1)[1].split("|")) <= 100
