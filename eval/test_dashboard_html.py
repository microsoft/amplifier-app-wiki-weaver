"""Final dashboard HTML policy and opt-in, isolated Chrome/CDP regression.

Run the real browser check explicitly:
    WIKI_WEAVER_BROWSER_TEST=1 uv run pytest eval/test_dashboard_html.py -q
Optional WIKI_WEAVER_BROWSER_ARTIFACTS names a NEW directory for HTML, DOM,
probe JSON, Chrome log, and screenshots. No user browser profile is accessed.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wiki_weaver import dashboard as dash
from wiki_weaver.index import build_indexes

_CODE = '</script><img src=x onerror="window.__wikiSentinel=1"> & <tag>'
_REVIEW_TEXT = r"\g<1> \n \1 __ENRICHMENT_STYLE__ __PAGES_JSON__"
_REVIEW_TYPE = 'concept" onmouseover="window.__wikiSentinel=21'
_REVIEW_TITLE = 'Review "><img src=x onerror=window.__wikiSentinel=22> ' + _REVIEW_TEXT
_REVIEW_TAG = 'tag"><img src=x onerror=window.__wikiSentinel=23>'
_REVIEW_FILENAME = 'z-file"><img src=x onerror=window.__wikiSentinel=24>.md'
_ATTACKS = [
    '<script>window.__wikiSentinel="script"</script>',
    '<img src="data:," onerror="window.__wikiSentinel=\'event\'">',
    '<a href="javascript:window.__wikiSentinel=1" onclick="window.__wikiSentinel=2">bad link</a>',
    '<a href="jav&#x61;script:window.__wikiSentinel=1">entity URL</a>',
    '<a href="java&#x09;script:window.__wikiSentinel=1">tab URL</a>',
    '<a href="vbscript:window.__wikiSentinel=1">legacy URL</a>',
    '<a href="data:text/html,active">data link</a>',
    '<svg onload="window.__wikiSentinel=1"><a href="javascript:alert(1)">svg</a></svg>',
    '<math><mtext><img src="data:," onerror="window.__wikiSentinel=1"></mtext></math>',
    '<iframe srcdoc="<script>parent.__wikiSentinel=1</script>"></iframe>',
    '<object data="data:text/html,active"></object><embed src="data:,active">',
    '<form><input name="article" autofocus onfocus="window.__wikiSentinel=1"></form>',
    '<style>body{display:none}</style><link rel=stylesheet href="https://invalid.test/x">',
    '<p id="article" style="display:none" onmouseover="window.__wikiSentinel=1">plain</p>',
    '<base href="https://invalid.test/"><meta http-equiv="refresh" content="0;url=data:,x">',
]
_MARKDOWN = f"""# Alpha

Read [[beta|Beta page]] and [[missing|Missing page]].

## Details

- First item
- **Bold** and *emphasis* and `inline <code>`

> A quotation.

| Name | Value |
| --- | --- |
| Safe | Table cell |

```html
{_CODE}
```

[HTTPS](https://example.invalid/read) [HTTP](http://example.invalid/read)
[Mail](mailto:reader@example.invalid) [Local](#details) [Relative](beta.md)

<p>__ENRICHMENT_STYLE__ __ENRICHMENT_DATA_STYLE__</p>

""" + "\n\n".join(_ATTACKS)


class _HTML(HTMLParser):
    """Test observations only; never used to sanitize product HTML."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.text = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


def _build_synthetic(root):
    corpus = root / "corpus"
    corpus.mkdir()
    (corpus / "alpha.md").write_text(
        "---\ntitle: Alpha\ntype: concept\ntags: [test]\n---\n" + _MARKDOWN,
        encoding="utf-8",
    )
    (corpus / "beta.md").write_text(
        "---\ntitle: Beta\ntype: concept\n"
        "tags: ['</script><script>window.__wikiSentinel=8</script>']\n"
        "---\n# Beta\n\nNavigation arrived.\n",
        encoding="utf-8",
    )
    (corpus / "review.md").write_text(
        f"---\ntitle: {_REVIEW_TITLE}\ntype: {_REVIEW_TYPE}\n"
        f"tags: [{_REVIEW_TAG}]\naliases: [review-alias]\n---\n"
        "# Review\n\n"
        "[[review-alias|<img src=x onerror=window.__wikiSentinel=25> alias]]\n\n"
        '<a class="wl" data-p="1" onclick="window.__wikiSentinel=26">manual safe</a>\n\n'
        '<a class="wl" data-p="1&quot; onclick=&quot;window.__wikiSentinel=27">manual bad</a>\n\n'
        f"```text\n{_REVIEW_TEXT}\n```\n",
        encoding="utf-8",
    )
    (corpus / _REVIEW_FILENAME).write_text(
        "# Filename page\n\nFilename is data.\n", encoding="utf-8"
    )
    theme_dir = corpus / ".wiki" / "dashboard"
    theme_dir.mkdir(parents=True)
    (theme_dir / "custom.css").write_text(
        ".article-body table{border-top:3px solid rgb(12,34,56)}", encoding="utf-8"
    )
    build_indexes(corpus)
    out = root / "dashboard.html"
    dash.build_dashboard(
        corpus,
        out,
        enrichment_css=".article-body h2{letter-spacing:1px}",
        enrichment_data={
            "synthetic": "7",
            "breakout": '"</style><script>window.__wikiSentinel=1</script>"',
        },
    )
    return out


def _pages(html):
    match = re.search(r"const PAGES=(.*);\n", html)
    assert match is not None, "Dashboard's embedded PAGES JSON is missing or malformed"
    return json.loads(match[1])


def test_final_body_preserves_markdown_and_wikilinks(tmp_path):
    html = _build_synthetic(tmp_path).read_text(encoding="utf-8")
    body = _pages(html)[0]["h"]
    parsed = _HTML(body)
    tags = {tag for tag, _ in parsed.elements}
    assert {
        "h1",
        "h2",
        "ul",
        "li",
        "strong",
        "em",
        "blockquote",
        "pre",
        "code",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
    } <= tags
    assert _CODE in "".join(parsed.text)
    assert (
        "a",
        {"class": "wl", "data-p": "1", "rel": "noopener noreferrer"},
    ) in parsed.elements
    hrefs = {
        attrs["href"]
        for tag, attrs in parsed.elements
        if tag == "a" and "href" in attrs
    }
    assert {
        "https://example.invalid/read",
        "http://example.invalid/read",
        "mailto:reader@example.invalid",
        "#details",
        "beta.md",
    } <= hrefs
    assert "Missing page" in "".join(parsed.text)
    assert (
        r"<\/script>" not in body
    )  # JSON was decoded, code text remains HTML-escaped.
    assert r"<\/script>" in html  # Script embedding is still protected.


@pytest.mark.parametrize("attack", _ATTACKS)
def test_final_body_removes_active_html(tmp_path, attack):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "page.md").write_text("# Safe heading\n\n" + attack, encoding="utf-8")
    build_indexes(corpus)
    out = tmp_path / "dashboard.html"
    dash.build_dashboard(corpus, out)
    page = _pages(out.read_text(encoding="utf-8"))[0]
    body = _HTML(page["h"])
    assert "Safe heading" in "".join(body.text)
    assert not {tag for tag, _ in body.elements} & {
        "script",
        "style",
        "svg",
        "math",
        "iframe",
        "object",
        "embed",
        "form",
        "input",
        "link",
        "base",
        "meta",
    }
    for _, attrs in body.elements:
        assert not any(
            name.startswith("on") or name in {"style", "id", "srcdoc", "name"}
            for name in attrs
        )
        for key in ("href", "src"):
            assert (
                not attrs.get(key, "")
                .lower()
                .startswith(("javascript:", "data:", "vbscript:"))
            )


def test_final_body_calls_real_nh3_after_markdown(tmp_path, monkeypatch):
    import nh3

    calls = []
    real_clean = nh3.clean

    def observe(html, **kwargs):
        calls.append(html)
        return real_clean(html, **kwargs)

    monkeypatch.setattr(nh3, "clean", observe)
    out = _build_synthetic(tmp_path)
    assert calls and any("<table>" in html and 'class="wl"' in html for html in calls)
    assert any("<script>" in html for html in calls)
    assert "<script>" not in _pages(out.read_text(encoding="utf-8"))[0]["h"]


def test_safe_markdown_image_and_language_hint(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "page.md").write_text(
        '![Safe image](https://example.invalid/image.png "Image title")\n\n'
        "```python\nprint('safe')\n```\n",
        encoding="utf-8",
    )
    build_indexes(corpus)
    out = tmp_path / "dashboard.html"
    dash.build_dashboard(corpus, out)
    body = _HTML(_pages(out.read_text(encoding="utf-8"))[0]["h"])
    assert (
        "img",
        {
            "src": "https://example.invalid/image.png",
            "alt": "Safe image",
            "title": "Image title",
        },
    ) in body.elements
    assert ("code", {"class": "language-python"}) in body.elements


def test_page_template_markers_remain_data(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "page.md").write_text(
        "# Page\n\n<p>__ENRICHMENT_STYLE__</p>\n\n<p>__ENRICHMENT_DATA_STYLE__</p>\n",
        encoding="utf-8",
    )
    build_indexes(corpus)
    out = tmp_path / "dashboard.html"
    dash.build_dashboard(
        corpus,
        out,
        enrichment_css='.benign{--text:"data"}',
        enrichment_data={"count": 7},
    )
    body = _pages(out.read_text(encoding="utf-8"))[0]["h"]
    assert "__ENRICHMENT_STYLE__" in body
    assert "__ENRICHMENT_DATA_STYLE__" in body
    assert "<style" not in body


@pytest.mark.parametrize("field", ["key", "value"])
def test_enrichment_data_cannot_close_style(tmp_path, field):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "page.md").write_text("# Page\n", encoding="utf-8")
    build_indexes(corpus)
    attack = "</StYlE><script>window.__wikiSentinel=1</script>"
    data = {attack: "7"} if field == "key" else {"count": attack}
    out = tmp_path / "dashboard.html"
    dash.build_dashboard(corpus, out, enrichment_data={"benign": 42, **data})
    html = out.read_text(encoding="utf-8")
    match = re.search(r'<style id="wiki-enrich-data">(.*?)</style>', html, re.DOTALL)
    assert match is not None
    style = match[1]
    assert "--benign: 42;" in style
    assert r"\3c " in style
    assert "<" not in style
    assert len([tag for tag, _ in _HTML(html).elements if tag == "script"]) == 1


class _CDP:
    def __init__(self, socket):
        self.socket = socket
        self.number = 0
        self.session = None
        self.events = []

    def call(self, method, **params):
        self.number += 1
        message = {"id": self.number, "method": method, "params": params}
        if self.session:
            message["sessionId"] = self.session
        self.socket.send(json.dumps(message))
        while True:
            reply = json.loads(self.socket.recv(timeout=15))
            if reply.get("id") == self.number:
                assert "error" not in reply, reply
                return reply.get("result", {})
            self.events.append(reply)

    def evaluate(self, expression):
        result = self.call(
            "Runtime.evaluate", expression=expression, returnByValue=True
        )
        assert "exceptionDetails" not in result, result
        return result["result"].get("value")


def _check_review_inputs(cdp, artifacts):
    """Probe named review boundaries throughout actual client-side rendering."""
    probe = cdp.evaluate("""(()=>{
        const events=()=>[...document.querySelectorAll('*')].flatMap(el=>
            [...el.attributes].filter(a=>/^on/i.test(a.name)).map(a=>a.name));
        const titles=PAGES.map(p=>p.t), types=PAGES.map(p=>p.y);
        const review=PAGES.findIndex(p=>p.s==='review');
        navigateTo(review);
        const meta=document.querySelector('#page-meta-bar').textContent;
        const code=document.querySelector('#article pre code').textContent.trimEnd();
        const alias=[...document.querySelectorAll('#article .wl')].find(el=>el.textContent.endsWith(' alias'));
        const aliasText=alias.textContent;
        alias.click();
        const aliasHash=location.hash;
        const manual=[...document.querySelectorAll('#article .wl')].find(el=>el.textContent==='manual bad');
        manual.click();
        const badHash=location.hash;
        const safe=[...document.querySelectorAll('#article .wl')].find(el=>el.textContent==='manual safe');
        safe.click();
        const safeHeading=document.querySelector('#article h1').textContent;
        PAGES.forEach((p,i)=>{
            navigateTo(i);
            document.querySelectorAll('*').forEach(el=>{
                ['error','load','mouseover','focus'].forEach(t=>el.dispatchEvent(new Event(t)));
            });
        });
        return {sentinel:window.__wikiSentinel,events:events(),titles,types,meta,code,
            aliasText,aliasHash,badHash,safeHeading,review,
            navText:document.querySelector('#nav-tree').textContent};
    })()""")
    assert probe["sentinel"] == 0 and probe["events"] == [], probe
    assert _REVIEW_TITLE in probe["titles"] and _REVIEW_TYPE in probe["types"], probe
    assert _REVIEW_TYPE in probe["meta"] and _REVIEW_TAG in probe["meta"], probe
    assert probe["code"] == _REVIEW_TEXT and _REVIEW_TEXT in probe["navText"], probe
    assert probe["aliasText"] == "<img src=x onerror=window.__wikiSentinel=25> alias"
    assert probe["aliasHash"] == probe["badHash"] == f"#page-{probe['review']}", probe
    assert probe["safeHeading"] == "Beta", probe
    assert dash._slug(Path(_REVIEW_FILENAME).stem) in probe["titles"], probe
    (artifacts / "review-dom.html").write_text(
        cdp.evaluate("document.documentElement.outerHTML"), encoding="utf-8"
    )
    return probe


@pytest.mark.skipif(
    os.environ.get("WIKI_WEAVER_BROWSER_TEST") != "1",
    reason="opt-in: WIKI_WEAVER_BROWSER_TEST=1 uv run pytest eval/test_dashboard_html.py -q",
)
def test_real_chrome_final_dashboard(tmp_path):
    """Launch ONLY a new browser profile; block external page requests before navigation."""
    client = pytest.importorskip("websockets.sync.client")
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome/Chromium unavailable")
    requested = os.environ.get("WIKI_WEAVER_BROWSER_ARTIFACTS")
    artifacts = (
        Path(requested).expanduser().resolve() if requested else tmp_path / "evidence"
    )
    artifacts.mkdir(parents=True, exist_ok=False)
    out = _build_synthetic(artifacts)
    profile = tmp_path / "isolated-chrome-profile"
    profile.mkdir()
    with (artifacts / "chrome.log").open("wb") as log:
        proc = subprocess.Popen(
            [
                chrome,
                "--headless=new",
                f"--user-data-dir={profile}",
                "--remote-debugging-port=0",
                "--remote-debugging-address=127.0.0.1",
                "--disable-background-networking",
                "--disable-component-update",
                "--disable-sync",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--metrics-recording-only",
                "--disable-breakpad",
                "--disable-features=MediaRouter,OptimizationHints",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost",
                "--window-size=1440,1000",
                "about:blank",
            ],
            stdout=log,
            stderr=log,
        )
        try:
            active_port = profile / "DevToolsActivePort"
            deadline = time.monotonic() + 20
            while not active_port.exists() and time.monotonic() < deadline:
                assert proc.poll() is None, (artifacts / "chrome.log").read_text()
                time.sleep(0.05)
            assert active_port.exists(), (
                "Chrome did not expose its isolated CDP endpoint"
            )
            port, path = active_port.read_text().splitlines()[:2]
            with client.connect(
                f"ws://127.0.0.1:{port}{path}", proxy=None, max_size=10_000_000
            ) as socket:
                cdp = _CDP(socket)
                version = cdp.call("Browser.getVersion")
                target = cdp.call("Target.createTarget", url="about:blank")["targetId"]
                cdp.session = cdp.call(
                    "Target.attachToTarget", targetId=target, flatten=True
                )["sessionId"]
                cdp.call("Network.enable")
                cdp.call(
                    "Network.setBlockedURLs",
                    urls=["http://*", "https://*", "ftp://*", "ws://*", "wss://*"],
                )
                cdp.call("Page.enable")
                cdp.call(
                    "Page.addScriptToEvaluateOnNewDocument",
                    source="window.__wikiSentinel=0",
                )
                cdp.call(
                    "Emulation.setEmulatedMedia",
                    features=[{"name": "prefers-color-scheme", "value": "light"}],
                )
                cdp.call("Page.navigate", url=out.as_uri() + "#page-0")
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if cdp.evaluate(
                        "!!document.querySelector('#article .article-body h1')"
                    ):
                        break
                    time.sleep(0.05)
                # Dispatch potentially dangerous events without following external links.
                cdp.evaluate("""document.querySelectorAll('#article *').forEach(el=>{
                    ['error','load','mouseover','focus'].forEach(t=>el.dispatchEvent(new Event(t)));
                });""")
                probe = cdp.evaluate("""({
                    sentinel:window.__wikiSentinel,
                    heading:document.querySelector('#article h1')?.textContent,
                    code:document.querySelector('#article pre code')?.textContent.trimEnd(),
                    cell:document.querySelector('#article td')?.textContent,
                    tableBorder:getComputedStyle(document.querySelector('#article table')).borderTopColor,
                    tableStyle:getComputedStyle(document.querySelector('#article table')).borderTopWidth,
                    headingStyle:getComputedStyle(document.querySelector('#article h2')).letterSpacing,
                    light:getComputedStyle(document.body).backgroundColor,
                    enrichment:getComputedStyle(document.documentElement).getPropertyValue('--synthetic').trim(),
                    active:document.querySelectorAll('#article script,#article svg,#article math,#article iframe,#article object,#article embed,#article form').length,
                    events:[...document.querySelectorAll('#article *')].flatMap(el=>[...el.attributes].filter(a=>/^on/i.test(a.name))).length,
                    links:[...document.querySelectorAll('#article a[href]')].map(el=>el.getAttribute('href'))
                })""")
                assert (
                    probe["sentinel"] == 0
                    and probe["active"] == 0
                    and probe["events"] == 0
                ), probe
                assert probe["heading"] == "Alpha" and probe["code"] == _CODE, probe
                assert (
                    probe["cell"] == "Safe"
                    and probe["tableBorder"] == "rgb(12, 34, 56)"
                ), probe
                assert (
                    probe["tableStyle"] == "3px" and probe["headingStyle"] == "1px"
                ), probe
                assert (
                    probe["light"] == "rgb(251, 249, 244)"
                    and probe["enrichment"] == "7"
                ), probe
                assert "https://example.invalid/read" in probe["links"], probe
                assert not any(
                    url.lower().startswith(("javascript:", "data:"))
                    for url in probe["links"]
                ), probe
                (artifacts / "alpha-dom.html").write_text(
                    cdp.evaluate("document.documentElement.outerHTML"), encoding="utf-8"
                )
                shot = cdp.call("Page.captureScreenshot", format="png")
                (artifacts / "alpha-light.png").write_bytes(
                    base64.b64decode(shot["data"])
                )
                cdp.call(
                    "Emulation.setEmulatedMedia",
                    features=[{"name": "prefers-color-scheme", "value": "dark"}],
                )
                probe["dark"] = cdp.evaluate(
                    "getComputedStyle(document.body).backgroundColor"
                )
                assert probe["dark"] == "rgb(26, 24, 20)", probe
                shot = cdp.call("Page.captureScreenshot", format="png")
                (artifacts / "alpha-dark.png").write_bytes(
                    base64.b64decode(shot["data"])
                )
                cdp.evaluate(
                    "document.querySelector('#article .wl[data-p=\"1\"]').click()"
                )
                probe["navigation"] = cdp.evaluate(
                    "({heading:document.querySelector('#article h1').textContent,hash:location.hash,sentinel:window.__wikiSentinel})"
                )
                assert probe["navigation"] == {
                    "heading": "Beta",
                    "hash": "#page-1",
                    "sentinel": 0,
                }, probe
                (artifacts / "beta-dom.html").write_text(
                    cdp.evaluate("document.documentElement.outerHTML"), encoding="utf-8"
                )
                probe["reviewInputs"] = _check_review_inputs(cdp, artifacts)
                probe["requests"] = [
                    event["params"]["request"]["url"]
                    for event in cdp.events
                    if event.get("method") == "Network.requestWillBeSent"
                ]
                assert all(url.startswith("file:") for url in probe["requests"]), probe
                # Positive control: the browser really executes event handlers;
                # the earlier zero is due to sanitization, not disabled JS.
                probe["positiveControl"] = cdp.evaluate("""(()=>{
                    const el=document.createElement('img');
                    el.setAttribute('onerror','window.__wikiPositiveControl=1');
                    el.dispatchEvent(new Event('error'));
                    return window.__wikiPositiveControl;
                })()""")
                assert probe["positiveControl"] == 1
                (artifacts / "probe.json").write_text(
                    json.dumps({"browser": version, "checks": probe}, indent=2),
                    encoding="utf-8",
                )
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
