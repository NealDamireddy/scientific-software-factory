"""protocols.io connector: community protocols, as notes.

Paths and fields were read from the official docs (apidoc.protocols.io); not run against the
live API, which needs a token ("unverified against live API"). Search is
`GET /api/v3/protocols?filter=public&key=&page_size=` -> `items[]`; fetch is
`GET /api/v4/protocols/{id}?content_format=markdown` -> `payload` (title, description,
materials_text, steps[].step). The docs show no licence field, so one is used only if present.
"""

from __future__ import annotations

import html
import os
import re
from datetime import datetime, timezone

import httpx

from labfactory.method_sources import CONNECTOR_TIMEOUT, Candidate, SourceText
from labfactory.method_sources.fetch import extract_text

NAME = "protocolsio"
KIND = "note"
BASE = "https://www.protocols.io/api"
_TAG = re.compile(r"<[^>]+>")
_BLOCK_END = re.compile(r"(?i)<br\s*/?>|</(?:p|li|div|h[1-6]|tr)>")
_MARKUP = re.compile(r"</?[A-Za-z][^>]*>")
_SNIPPET_CHARS = 300


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {os.environ.get('LABFACTORY_PROTOCOLSIO_TOKEN', '')}"}


def _squash(text: object) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", str(text or ""))).split())


def _plain_lines(text: object) -> list[str]:
    """Strip HTML tags and entities, keeping line breaks and markdown list markers."""
    raw = _MARKUP.sub("", _BLOCK_END.sub("\n", str(text or "")))
    lines = (" ".join(line.split()) for line in html.unescape(raw).splitlines())
    return [line for line in lines if line]


def _licence(obj: dict) -> str | None:
    value = obj.get("license") or obj.get("licence")
    if isinstance(value, dict):
        value = value.get("url") or value.get("name") or value.get("title")
    return str(value) if value else None


def search(client: httpx.Client, query: str, limit: int = 8) -> list[Candidate]:
    params = {"filter": "public", "key": query, "page_size": limit}
    try:
        response = client.get(f"{BASE}/v3/protocols", params=params, headers=_headers(), timeout=CONNECTOR_TIMEOUT)
        response.raise_for_status()
        items = response.json()["items"]
        return [_candidate(item) for item in items if item.get("id") is not None][:limit]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return []


def _candidate(item: dict) -> Candidate:
    published = item.get("published_on")
    year = datetime.fromtimestamp(published, timezone.utc).year if isinstance(published, int) and published > 0 else None
    return Candidate(
        connector=NAME,
        candidate_id=str(item["id"]),
        title=_squash(item.get("title")),
        url=item.get("url") or f"https://www.protocols.io/view/{item.get('uri', '')}",
        snippet=_squash(item.get("description"))[:_SNIPPET_CHARS],
        licence=_licence(item),
        venue="protocols.io",
        year=year,
        full_text=True,
    )


def fetch(client: httpx.Client, candidate_id: str) -> SourceText:
    if not candidate_id.isdigit():
        raise ValueError(f"Not a protocols.io id: {candidate_id!r}")
    response = client.get(f"{BASE}/v4/protocols/{candidate_id}", params={"content_format": "markdown"}, headers=_headers(), timeout=CONNECTOR_TIMEOUT)
    response.raise_for_status()
    protocol = response.json()["payload"]
    title = _squash(protocol.get("title")) or f"protocols.io {candidate_id}"
    lines = [title]
    for heading, field in (("Description", "description"), ("Materials", "materials_text")):
        value = _plain_lines(protocol.get(field))
        if value:
            lines += [f"{heading}:", *value]
    number = 0
    for step in protocol.get("steps") or []:
        value = " ".join(_plain_lines(step.get("step")))
        if value:
            number += 1
            lines.append(f"{number}. {value}")
    text = extract_text("text/plain", "\n".join(lines).encode("utf-8"))
    return SourceText(
        connector=NAME,
        title=title,
        url=protocol.get("url") or f"https://www.protocols.io/view/{protocol.get('uri', '')}",
        licence=_licence(protocol),
        kind=KIND,
        text=text,
        retrieved_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
