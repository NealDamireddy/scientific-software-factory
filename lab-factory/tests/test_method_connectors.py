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


def test_europepmc_fetch_accepts_public_jats_doctype():
    assert fixture("europepmc_fulltext.xml").lstrip().split(b"\n", 2)[1].startswith(b"<!DOCTYPE article PUBLIC")
    source = europepmc.fetch(client(lambda r: httpx.Response(200, content=fixture("europepmc_fulltext.xml"))), "PMC1")
    assert "Degas the sample" in source.text


@pytest.mark.parametrize("xml", [
    b'<?xml version="1.0"?><!DOCTYPE a [<!ELEMENT a ANY>]><a/>',
    b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>',
    b'<?xml version="1.0"?><!DOCTYPE a SYSTEM "a.dtd"><a>&x;</a><!ENTITY x "y">',
])
def test_europepmc_fetch_refuses_internal_subset_and_entities(xml):
    with pytest.raises(ValueError):
        europepmc.fetch(client(lambda r: httpx.Response(200, content=xml)), "PMC1")


def test_europepmc_fetch_rejects_bad_id():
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
def test_connector_search_raises_on_http_error(module):
    with pytest.raises(httpx.HTTPStatusError):
        module.search(client(lambda r: httpx.Response(500)), "x")
    with pytest.raises(ValueError):
        module.search(client(lambda r: httpx.Response(200, content=b"not json")), "x")
    with pytest.raises(KeyError):
        module.search(client(lambda r: httpx.Response(200, json={"unexpected": []})), "x")

    def boom(request):
        raise httpx.ConnectTimeout("slow")
    with pytest.raises(httpx.ConnectTimeout):
        module.search(client(boom), "x")


def test_connector_search_returns_empty_for_no_hits():
    empty = {"resultList": {"result": []}, "items": []}
    for module in (europepmc, protocolsio):
        assert module.search(client(lambda r: httpx.Response(200, json=empty)), "x") == []


def test_connector_requests_use_connector_timeout():
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"])
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json={"resultList": {"result": []}})
        return httpx.Response(200, content=fixture("europepmc_fulltext.xml"))

    europepmc.fetch(client(handler), "PMC13661006")
    europepmc.search(client(handler), "x")
    assert seen and all(t == {"connect": 30.0, "read": 30.0, "write": 30.0, "pool": 30.0} for t in seen)


def test_europepmc_titles_keep_inline_markup_text():
    xml = (b'<article><front><article-meta><title-group><article-title>Effect of <italic>E. coli</italic> on growth'
           b'</article-title></title-group></article-meta></front><body>'
           b'<sec><title><italic>In vitro</italic> procedure</title><p>Incubate at 37 C.</p></sec>'
           b'<sec><title>Results</title><p>Skipped.</p></sec></body></article>')
    source = europepmc.fetch(client(lambda r: httpx.Response(200, content=xml)), "PMC1")
    assert source.title == "Effect of E. coli on growth"
    assert "Incubate at 37 C." in source.text and "Skipped." not in source.text


def test_protocolsio_fetch_strips_markup(monkeypatch):
    monkeypatch.setenv("LABFACTORY_PROTOCOLSIO_TOKEN", "tok")
    body = {"payload": {"title": "T &amp; Co", "description": "<p>Mix <b>well</b> &amp; wait.</p><p>Keep at pH &lt; 7.</p>",
                        "materials_text": "- <i>Tris</i> buffer\n- Water",
                        "steps": [{"step": "<p>Add <a href='x'>reagent</a>&nbsp;A.</p><ul><li>Vortex</li></ul>"}]}}
    source = protocolsio.fetch(client(lambda r: httpx.Response(200, json=body)), "1")
    assert "<" not in source.text.replace("pH < 7", "")
    lines = source.text.splitlines()
    assert lines[0] == "T & Co"
    assert "Mix well & wait." in lines and "Keep at pH < 7." in lines
    assert "- Tris buffer" in lines and "- Water" in lines
    assert lines[-1] == "1. Add reagent A. Vortex"
