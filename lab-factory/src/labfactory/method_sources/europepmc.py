"""Europe PMC connector: open-access papers, methods sections only.

Endpoints checked against the live REST API (2026-12-01): `/search` with
`resultType=core&format=json` returns `resultList.result[]` (pmcid, title, abstractText,
pubYear, journalInfo.journal.title, license); `/{PMCID}/fullTextXML` returns JATS XML.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import httpx

from labfactory.method_sources import CONNECTOR_TIMEOUT, Candidate, SourceText
from labfactory.method_sources.fetch import extract_text

NAME = "europepmc"
KIND = "paper"
BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
_METHOD_TITLE = re.compile(r"(?i)method|material|procedure|experimental")
_DOCTYPE = re.compile(rb"<!DOCTYPE[^>\[]*([>\[])")
_TAG = re.compile(r"<[^>]+>")
_SNIPPET_CHARS = 300


def _squash(text: str) -> str:
    return " ".join(text.split())


def search(client: httpx.Client, query: str, limit: int = 8) -> list[Candidate]:
    """Open-access full-text hits; raises on transport, HTTP or response-shape errors, so [] means none found."""
    params = {
        "query": f"({query}) AND OPEN_ACCESS:y AND HAS_FT:y",
        "resultType": "core",
        "format": "json",
        "pageSize": limit,
    }
    response = client.get(f"{BASE}/search", params=params, timeout=CONNECTOR_TIMEOUT)
    response.raise_for_status()
    results = response.json()["resultList"]["result"]
    return [c for c in (_candidate(r) for r in results) if c is not None][:limit]


def _candidate(result: dict) -> Candidate | None:
    pmcid = result.get("pmcid")
    if not pmcid:
        return None
    journal = (result.get("journalInfo") or {}).get("journal") or {}
    try:
        year = int(result["pubYear"])
    except (KeyError, ValueError, TypeError):
        year = None
    return Candidate(
        connector=NAME,
        candidate_id=pmcid,
        title=_squash(_TAG.sub("", result.get("title") or "")),
        url=_article_url(pmcid),
        snippet=_squash(_TAG.sub(" ", result.get("abstractText") or ""))[:_SNIPPET_CHARS],
        licence=result.get("license") or None,
        venue=journal.get("title") or None,
        year=year,
        full_text=True,
    )


def _article_url(pmcid: str) -> str:
    return f"https://europepmc.org/article/PMC/{pmcid}"


def fetch(client: httpx.Client, candidate_id: str) -> SourceText:
    if not re.fullmatch(r"PMC\d+", candidate_id):
        raise ValueError(f"Not a PMCID: {candidate_id!r}")
    response = client.get(f"{BASE}/{candidate_id}/fullTextXML", timeout=CONNECTOR_TIMEOUT)
    response.raise_for_status()
    body = response.content
    # Real responses start with a public JATS DOCTYPE; expat never fetches it. Only an internal subset
    # or entity declarations (entity expansion) are dangerous.
    doctype = _DOCTYPE.search(body)
    if b"<!ENTITY" in body or (doctype is not None and doctype.group(1) == b"["):
        raise ValueError("Refusing XML with an internal DTD subset or entities")
    root = ET.fromstring(body)
    title = _squash(_text_of(root.find(".//article-meta/title-group/article-title"))) or candidate_id
    lines = [title]
    for abstract in root.iterfind(".//article-meta/abstract"):
        lines.extend(_paragraphs(abstract))
    body_el = root.find("body")
    if body_el is not None:
        for sec in _method_sections(body_el):
            lines.extend(_paragraphs(sec, with_titles=True))
    text = extract_text("text/plain", "\n".join(lines).encode("utf-8"))
    return SourceText(
        connector=NAME,
        title=title,
        url=_article_url(candidate_id),
        licence=_licence(root),
        kind=KIND,
        text=text,
        retrieved_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def _text_of(element: ET.Element | None) -> str:
    """All text inside an element, including inline children such as <italic>."""
    return "".join(element.itertext()) if element is not None else ""


def _is_method_section(sec: ET.Element) -> bool:
    if "method" in (sec.get("sec-type") or "").lower():
        return True
    return bool(_METHOD_TITLE.search(_squash(_text_of(sec.find("title")))))


def _method_sections(parent: ET.Element):
    for sec in parent.findall("sec"):
        if _is_method_section(sec):
            yield sec
        else:
            yield from _method_sections(sec)


def _paragraphs(element: ET.Element, with_titles: bool = False) -> list[str]:
    tags = {"p", "title"} if with_titles else {"p"}
    lines = []
    for node in element.iter():
        if node.tag in tags:
            line = _squash("".join(node.itertext()))
            if line:
                lines.append(line)
    return lines


def _licence(root: ET.Element) -> str | None:
    for lic in root.iterfind(".//article-meta/permissions/license"):
        for link in lic.iter("ext-link"):
            href = link.get("{http://www.w3.org/1999/xlink}href")
            if href:
                return href
        href = lic.get("{http://www.w3.org/1999/xlink}href")
        if href:
            return href
    return None
