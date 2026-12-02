import io

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from labfactory import library
from labfactory.method_sources import fetch as f

MB5 = 5 * 1024 * 1024


def resolver(mapping, default="93.184.216.34"):
    def resolve(host, port, *args, **kwargs):
        ip = mapping.get(host, default)
        return [(2, 1, 6, "", (ip, port or 443))]

    return resolve


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def ok(body=b"hi", ctype="text/plain"):
    return httpx.Response(200, content=body, headers={"content-type": ctype})


def test_rejects_http_scheme():
    with pytest.raises(f.FetchRefused):
        f.check_url("http://example.com/", resolve=resolver({}))


def test_rejects_private_address():
    with pytest.raises(f.FetchRefused):
        f.check_url("https://internal.example/", resolve=resolver({"internal.example": "10.0.0.5"}))


def test_rejects_if_any_resolved_address_is_private():
    def resolve(host, port, *a, **k):
        return [(2, 1, 6, "", ("93.184.216.34", 443)), (2, 1, 6, "", ("169.254.169.254", 443))]

    with pytest.raises(f.FetchRefused):
        f.check_url("https://example.com/", resolve=resolve)


def test_rejects_unresolvable_host():
    def resolve(host, port, *a, **k):
        raise OSError("nope")

    with pytest.raises(f.FetchRefused):
        f.check_url("https://example.com/", resolve=resolve)


def test_rejects_redirect_to_loopback():
    def handler(request):
        return httpx.Response(302, headers={"location": "https://evil.example/x"})

    with pytest.raises(f.FetchRefused):
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({"evil.example": "127.0.0.1"}))


def test_follows_relative_redirect():
    def handler(request):
        if request.url.path == "/a":
            return httpx.Response(301, headers={"location": "/b"})
        return ok(b"final")

    got = f.fetch_url(client(handler), "https://good.example/a", resolve=resolver({}))
    assert got.url == "https://good.example/b" and got.body == b"final"
    assert got.content_type == "text/plain"


def test_rejects_fourth_redirect():
    def handler(request):
        n = int(request.url.path.strip("/") or 0)
        return httpx.Response(302, headers={"location": f"/{n + 1}"})

    with pytest.raises(f.FetchRefused):
        f.fetch_url(client(handler), "https://good.example/0", resolve=resolver({}))


def test_allows_three_redirects():
    def handler(request):
        n = int(request.url.path.strip("/") or 0)
        if n < 3:
            return httpx.Response(302, headers={"location": f"/{n + 1}"})
        return ok()

    assert f.fetch_url(client(handler), "https://good.example/0", resolve=resolver({})).body == b"hi"


def test_rejects_oversized_body():
    def handler(request):
        return ok(b"a" * (MB5 + 1))

    with pytest.raises(f.FetchRefused):
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({}))


def test_accepts_body_at_limit():
    def handler(request):
        return ok(b"a" * MB5)

    assert len(f.fetch_url(client(handler), "https://good.example/", resolve=resolver({})).body) == MB5


def test_rejects_disallowed_content_type():
    def handler(request):
        return ok(b"\x89PNG", "image/png")

    with pytest.raises(f.FetchRefused):
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({}))


def test_content_type_parameters_ignored():
    def handler(request):
        return ok(b"<p>x</p>", "Text/HTML; charset=utf-8")

    assert f.fetch_url(client(handler), "https://good.example/", resolve=resolver({})).content_type == "text/html"


def test_rejects_error_status():
    def handler(request):
        return httpx.Response(404, content=b"no", headers={"content-type": "text/plain"})

    with pytest.raises(f.FetchRefused):
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({}))


def test_sends_no_cookies():
    seen = []

    def handler(request):
        seen.append(request.headers.get("cookie"))
        if request.url.path == "/a":
            return httpx.Response(302, headers={"location": "/b", "set-cookie": "s=1"})
        return ok()

    c = client(handler)
    f.fetch_url(c, "https://good.example/a", resolve=resolver({}))
    assert seen == [None, None]


def test_new_client_settings():
    c = f.new_client()
    assert c.timeout.read == 10.0 and c.follow_redirects is False
    assert c.headers["user-agent"] == "LabFactory/0.1 (source finder)"


def test_html_extraction_drops_scripts_and_nav():
    html = (
        b"<html><head><style>.x{}</style></head><body><nav>MENU</nav><header>HEAD</header>"
        b"<script>var secret=1;</script><h1>Title</h1><p>Mix 5 mL buffer.</p><p>Incubate.</p>"
        b"<aside>SIDE</aside><footer>FOOT</footer></body></html>"
    )
    text = f.extract_text("text/html", html)
    assert "Mix 5 mL buffer." in text and "Incubate." in text
    for bad in ("secret", "MENU", "HEAD", "SIDE", "FOOT", ".x{}"):
        assert bad not in text
    assert text.splitlines()[:3] == ["Title", "Mix 5 mL buffer.", "Incubate."]


def test_pdf_extraction():
    w = PdfWriter()
    page = w.add_blank_page(width=200, height=200)
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 100 Td (Hello Protocol) Tj ET")
    page[NameObject("/Contents")] = w._add_object(stream)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(font)})}
    )
    buf = io.BytesIO()
    w.write(buf)
    assert "Hello Protocol" in f.extract_text("application/pdf", buf.getvalue())


def test_invalid_pdf_raises_refused():
    with pytest.raises(f.FetchRefused):
        f.extract_text("application/pdf", b"not a pdf")


def test_json_and_xml_and_plain_decode():
    assert f.extract_text("application/json", b'{"a": 1}') == '{"a": 1}'
    assert f.extract_text("text/plain", "café\n\n\n\nx".encode()) == "café\n\nx"
    assert f.extract_text("application/xml", b"<a>b</a>") == "<a>b</a>"


def test_extract_truncates_at_line_boundary():
    line = "x" * 99 + "\n"
    body = (line * 3100).encode()
    assert len(body) > 300_000
    text = f.extract_text("text/plain", body)
    assert len(text.encode()) <= library.MAX_TEXT_BYTES
    assert text.endswith("x" * 99)
    assert all(len(part) == 99 for part in text.split("\n"))


def test_connects_to_checked_ip_not_fresh_lookup():
    calls = []

    def resolve(host, port, *a, **k):
        calls.append(host)
        ip = "93.184.216.34" if len(calls) == 1 else "127.0.0.1"
        return [(2, 1, 6, "", (ip, port))]

    seen = []

    def handler(request):
        seen.append(request)
        return ok()

    got = f.fetch_url(client(handler), "https://good.example/p", resolve=resolve)
    req = seen[0]
    assert req.url.host == "93.184.216.34"
    assert req.headers["host"] == "good.example"
    assert req.extensions["sni_hostname"] == "good.example"
    assert got.url == "https://good.example/p"


def test_redirect_hop_is_pinned_too():
    seen = []

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(302, headers={"location": "https://other.example:8443/z"})
        return ok()

    f.fetch_url(client(handler), "https://good.example/", resolve=resolver({"other.example": "8.8.8.8"}))
    hop = seen[1]
    assert hop.url.host == "8.8.8.8" and hop.url.port == 8443 and hop.url.path == "/z"
    assert hop.headers["host"] == "other.example:8443"
    assert hop.extensions["sni_hostname"] == "other.example"


def test_ipv6_literal_is_bracketed_in_pinned_url():
    seen = []

    def handler(request):
        seen.append(request)
        return ok()

    f.fetch_url(client(handler), "https://v6.example/", resolve=resolver({"v6.example": "2606:4700:4700::1111"}))
    assert seen[0].url.host == "2606:4700:4700::1111"
    assert seen[0].headers["host"] == "v6.example"


@pytest.mark.parametrize(
    "ip", ["224.0.0.1", "239.255.255.250", "ff02::1", "ff0e::1", "64:ff9b::7f00:1", "64:ff9b::a00:5", "::ffff:10.0.0.5"]
)
def test_rejects_multicast_and_wrapped_private_addresses(ip):
    with pytest.raises(f.FetchRefused):
        f.check_url("https://x.example/", resolve=resolver({"x.example": ip}))


def test_accepts_nat64_wrapped_public_address():
    assert f.check_url("https://x.example/", resolve=resolver({"x.example": "64:ff9b::808:808"}))


def test_rejects_userinfo():
    with pytest.raises(f.FetchRefused):
        f.check_url("https://user:pw@good.example/", resolve=resolver({}))
    with pytest.raises(f.FetchRefused):
        f.check_url("https://user@good.example/", resolve=resolver({}))


def test_rejects_redirect_with_userinfo():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(302, headers={"location": "https://u:p@other.example/"})

    with pytest.raises(f.FetchRefused):
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({}))
    assert len(seen) == 1 and "authorization" not in seen[0].headers


def test_overall_deadline_applies_between_chunks(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(f.time, "monotonic", lambda: now[0])

    class Slow(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(5):
                now[0] += 4.0
                yield b"a"

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/plain"}, stream=Slow())

    with pytest.raises(f.FetchRefused):
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({}))


def test_overall_deadline_applies_between_hops(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(f.time, "monotonic", lambda: now[0])

    def handler(request):
        now[0] += 11.0
        return httpx.Response(302, headers={"location": "/next"})

    with pytest.raises(f.FetchRefused, match="timed out"):
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({}))


def test_internationalized_host_uses_idna_form():
    seen = []

    def handler(request):
        seen.append(request)
        return ok()

    f.fetch_url(client(handler), "https://b\u00fccher.example/", resolve=resolver({}))
    assert seen[0].headers["host"] == "xn--bcher-kva.example"
    assert seen[0].extensions["sni_hostname"] == "xn--bcher-kva.example"


def test_ipv6_literal_host_header_is_bracketed():
    seen = []

    def handler(request):
        seen.append(request)
        return ok()

    f.fetch_url(client(handler), "https://[2606:4700:4700::1111]:8443/", resolve=resolver({}, "2606:4700:4700::1111"))
    assert seen[0].headers["host"] == "[2606:4700:4700::1111]:8443"


def test_extract_title_html_prefers_og_title_and_unescapes():
    html = b"<html><head><title>Plain</title><meta property='og:title' content='UV  &amp; Caffeine'></head></html>"
    assert f.extract_title("text/html", html) == "UV & Caffeine"


def test_extract_title_html_collapses_whitespace_and_caps_length():
    assert f.extract_title("text/html", b"<title>\n  A\n   B </title>") == "A B"
    long = b"<title>" + b"x" * 400 + b"</title>"
    assert len(f.extract_title("text/html", long)) == library.MAX_TITLE


def test_extract_title_none_when_absent_or_other_type():
    assert f.extract_title("text/html", b"<p>no title</p>") is None
    assert f.extract_title("text/plain", b"<title>x</title>") is None
    assert f.extract_title("application/pdf", b"not a pdf") is None


def test_extract_title_pdf_info_title():
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    assert f.extract_title("application/pdf", buf.getvalue()) is None
    w.add_metadata({"/Title": "UV Determination of Caffeine"})
    buf = io.BytesIO()
    w.write(buf)
    assert f.extract_title("application/pdf", buf.getvalue()) == "UV Determination of Caffeine"


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_overloaded_source_is_unavailable_not_refused(status):
    with pytest.raises(f.FetchUnavailable, match=f"HTTP {status}"):
        f.fetch_url(client(lambda request: httpx.Response(status)), "https://good.example/", resolve=resolver({}))


@pytest.mark.parametrize("status", [401, 403, 404, 410])
def test_missing_or_blocked_source_is_refused_for_good(status):
    with pytest.raises(f.FetchRefused) as refused:
        f.fetch_url(client(lambda request: httpx.Response(status)), "https://good.example/", resolve=resolver({}))
    assert not isinstance(refused.value, f.FetchUnavailable)


def test_transport_error_is_unavailable():
    def handler(request):
        raise httpx.ConnectTimeout("slow", request=request)

    with pytest.raises(f.FetchUnavailable, match="ConnectTimeout"):
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({}))


def test_deadline_is_unavailable(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(f.time, "monotonic", lambda: now[0])

    def handler(request):
        now[0] += 11.0
        return httpx.Response(302, headers={"location": "/next"})

    with pytest.raises(f.FetchUnavailable, match="timed out"):
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({}))


def test_guard_refusal_is_not_unavailable():
    with pytest.raises(f.FetchRefused) as refused:
        f.fetch_url(client(lambda request: ok()), "https://x.example/", resolve=resolver({"x.example": "10.0.0.5"}))
    assert not isinstance(refused.value, f.FetchUnavailable)


def test_undecodable_body_is_refused_for_good():
    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/plain", "content-encoding": "gzip"},
                              content=b"not gzip")

    with pytest.raises(f.FetchRefused, match="DecodingError") as refused:
        f.fetch_url(client(handler), "https://good.example/", resolve=resolver({}))
    assert not isinstance(refused.value, f.FetchUnavailable)
