from pathlib import Path

import httpx
import pytest

from labfactory import method_sources
from labfactory.method_sources import europepmc, protocolsio

FIXTURES = Path(__file__).parent / "fixtures" / "method_sources"


def fixture(name):
    return (FIXTURES / name).read_bytes()


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_registry_skips_connector_without_token(monkeypatch):
    monkeypatch.delenv("LABFACTORY_PROTOCOLSIO_TOKEN", raising=False)
    assert [m.NAME for m in method_sources.enabled()] == ["europepmc"]
    monkeypatch.setenv("LABFACTORY_PROTOCOLSIO_TOKEN", "t")
    assert [m.NAME for m in method_sources.enabled()] == ["europepmc", "protocolsio"]


def test_europepmc_search_maps_candidates():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=fixture("europepmc_search.json"))

    found = europepmc.search(client(handler), "caffeine uv", limit=2)
    assert "OPEN_ACCESS:y" in seen[0].url.params["query"]
    assert seen[0].url.params["pageSize"] == "2"
    assert len(found) == 1  # the record without a PMCID is dropped
    c = found[0]
    assert (c.connector, c.candidate_id, c.full_text) == ("europepmc", "PMC13661006", True)
    assert c.title.startswith("Caffeine determination")
    assert c.url == "https://europepmc.org/article/PMC/PMC13661006"
    assert (c.licence, c.venue, c.year) == ("cc by", "Bioinformatics advances", 2026)
    assert "273 nm" in c.snippet and "<" not in c.snippet


def test_europepmc_fetch_keeps_methods_sections_only():
    def handler(request):
        assert request.url.path.endswith("/PMC13661006/fullTextXML")
        return httpx.Response(200, content=fixture("europepmc_fulltext.xml"))

    source = europepmc.fetch(client(handler), "PMC13661006")
    assert source.kind == "paper" and source.connector == "europepmc"
    assert "Degas the sample" in source.text and "against a water blank" in source.text
    assert "Caffeine is measured by absorbance" in source.text  # abstract kept
    assert "discussion paragraph" not in source.text
    assert "widely consumed" not in source.text and "linear up to" not in source.text
    assert source.licence == "https://creativecommons.org/licenses/by/4.0/"
    assert source.retrieved_at.endswith("Z")


def test_europepmc_fetch_rejects_dtd_and_bad_id():
    xml = b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "y">]><article/>'
    with pytest.raises(ValueError):
        europepmc.fetch(client(lambda r: httpx.Response(200, content=xml)), "PMC1")
    with pytest.raises(ValueError):
        europepmc.fetch(client(lambda r: httpx.Response(200)), "../etc")


def test_protocolsio_search_maps_candidates(monkeypatch):
    monkeypatch.setenv("LABFACTORY_PROTOCOLSIO_TOKEN", "tok")
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=fixture("protocolsio_search.json"))

    (c,) = protocolsio.search(client(handler), "caffeine", limit=5)
    assert seen[0].headers["Authorization"] == "Bearer tok"
    assert seen[0].url.params["key"] == "caffeine" and seen[0].url.params["page_size"] == "5"
    assert (c.candidate_id, c.year, c.licence) == ("30756", 2020, None)
    assert c.snippet == "Quick caffeine assay."


def test_protocolsio_fetch_numbers_steps(monkeypatch):
    monkeypatch.setenv("LABFACTORY_PROTOCOLSIO_TOKEN", "tok")

    def handler(request):
        assert request.url.path == "/api/v4/protocols/30756"
        assert request.url.params["content_format"] == "markdown"
        return httpx.Response(200, content=fixture("protocolsio_protocol.json"))

    source = protocolsio.fetch(client(handler), "30756")
    lines = source.text.splitlines()
    assert source.kind == "note" and lines[0] == "Caffeine assay by UV"
    assert lines[-3:] == ["1. Degas the sample.", "2. Dilute 1:50 with water.", "3. Read absorbance at 273 nm."]
    assert "Quartz cuvette" in source.text


@pytest.mark.parametrize("module", [europepmc, protocolsio])
def test_connector_http_error_returns_no_candidates(module):
    assert module.search(client(lambda r: httpx.Response(500)), "x") == []
    assert module.search(client(lambda r: httpx.Response(200, content=b"not json")), "x") == []
    def boom(request):
        raise httpx.ConnectTimeout("slow")
    assert module.search(client(boom), "x") == []


def test_connector_requests_use_connector_timeout():
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, content=fixture("europepmc_fulltext.xml"))

    europepmc.fetch(client(handler), "PMC13661006")
    europepmc.search(client(handler), "x")
    assert seen and all(t == {"connect": 30.0, "read": 30.0, "write": 30.0, "pool": 30.0} for t in seen)
