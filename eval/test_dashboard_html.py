"""Final dashboard HTML sanitization and escaping regression tests."""

from __future__ import annotations

import json
import re
import sys
import warnings
from html.parser import HTMLParser
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wiki_weaver import dashboard as dash
from wiki_weaver.index import build_indexes

_CODE = '</script><img src=x onerror="window.__wikiSentinel=1"> & <tag>'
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

| Left | Center | Right |
| :--- | :----: | ----: |
| A    | B      | C     |

```html
{_CODE}
```

[HTTPS](https://example.invalid/read) [HTTP](http://example.invalid/read)
[Mail](mailto:reader@example.invalid) [Local](#details) [Relative](beta.md)

<p>__ENRICHMENT_STYLE__ __ENRICHMENT_DATA_STYLE__</p>

""" + "\n\n".join(_ATTACKS)


class _HTML(HTMLParser):
    """Test observations only; never used to sanitize product HTML."""

    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, dict[str, str | None]]] = []
        self.text: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, dict(attrs)))

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def _pages(html: str) -> list[dict]:
    match = re.search(r"const PAGES=(.*);\n", html)
    assert match is not None, "Dashboard's embedded PAGES JSON is missing or malformed"
    return json.loads(match[1])


def test_final_body_preserves_markdown_tables_alignment_and_wikilinks(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "alpha.md").write_text(
        "---\ntitle: Alpha\ntype: concept\ntags: [test]\n---\n" + _MARKDOWN,
        encoding="utf-8",
    )
    (corpus / "beta.md").write_text(
        "---\ntitle: Beta\ntype: concept\n---\n# Beta\n\nNavigation arrived.\n",
        encoding="utf-8",
    )
    build_indexes(corpus)
    out = tmp_path / "dashboard.html"
    dash.build_dashboard(corpus, out)

    html = out.read_text(encoding="utf-8")
    body = _pages(html)[0]["h"]
    parsed = _HTML(body)
    tags = {tag for tag, _ in parsed.elements}
    assert {
        "h1", "h2", "ul", "li", "strong", "em", "blockquote",
        "pre", "code", "table", "thead", "tbody", "tr", "th", "td",
    } <= tags
    assert _CODE in "".join(parsed.text)
    assert ("a", {"class": "wl", "data-p": "1", "rel": "noopener noreferrer"}) in parsed.elements

    # Table column alignment survives sanitization via align attributes,
    # and default th CSS does not override aligned headers.
    th_aligns = [attrs.get("align") for tag, attrs in parsed.elements if tag == "th"]
    td_aligns = [attrs.get("align") for tag, attrs in parsed.elements if tag == "td"]
    assert th_aligns == ["left", "center", "right"]
    assert td_aligns == ["left", "center", "right"]
    assert ".article-body th:not([align]){text-align:left}" in html

    hrefs = {attrs["href"] for tag, attrs in parsed.elements if tag == "a" and "href" in attrs}
    assert {
        "https://example.invalid/read",
        "http://example.invalid/read",
        "mailto:reader@example.invalid",
        "#details",
        "beta.md",
    } <= hrefs
    assert "Missing page" in "".join(parsed.text)
    assert r"\u003c" in html  # Script JSON embedding escapes '<'.
    assert "esc(tc)" in html  # Sidebar dot class attribute is escaped.


@pytest.mark.parametrize("attack", _ATTACKS)
def test_final_body_removes_active_html(tmp_path: Path, attack: str) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "page.md").write_text("# Safe heading\n\n" + attack, encoding="utf-8")
    build_indexes(corpus)
    out = tmp_path / "dashboard.html"
    dash.build_dashboard(corpus, out)
    body = _HTML(_pages(out.read_text(encoding="utf-8"))[0]["h"])
    assert "Safe heading" in "".join(body.text)
    assert not {tag for tag, _ in body.elements} & {
        "script", "style", "svg", "math", "iframe", "object", "embed",
        "form", "input", "link", "base", "meta",
    }
    for _, attrs in body.elements:
        assert not any(
            name.startswith("on") or name in {"style", "id", "srcdoc", "name"}
            for name in attrs
        )
        for key in ("href", "src"):
            val = (attrs.get(key) or "").lower()
            assert not val.startswith(("javascript:", "data:", "vbscript:"))


def test_final_body_calls_real_nh3_after_markdown(tmp_path: Path, monkeypatch) -> None:
    import nh3

    calls: list[str] = []
    real_clean = nh3.clean

    def observe(html: str, **kwargs) -> str:
        calls.append(html)
        return real_clean(html, **kwargs)

    monkeypatch.setattr(nh3, "clean", observe)
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "alpha.md").write_text("# A\n\n<script>x()</script>\n", encoding="utf-8")
    build_indexes(corpus)
    out = tmp_path / "dashboard.html"
    dash.build_dashboard(corpus, out)
    assert calls and any("<script>" in c for c in calls)
    assert "<script>" not in _pages(out.read_text(encoding="utf-8"))[0]["h"]


def test_safe_markdown_image_and_language_hint(tmp_path: Path) -> None:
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
        {"src": "https://example.invalid/image.png", "alt": "Safe image", "title": "Image title"},
    ) in body.elements
    assert ("code", {"class": "language-python"}) in body.elements


def test_safe_json_escapes_html_comment_and_script_sequences(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "page.md").write_text(
        "---\ntitle: '<!--<script>alert(1)</script>'\ntags: ['<!--<script>']\n---\n# Body\n",
        encoding="utf-8",
    )
    build_indexes(corpus)
    out = tmp_path / "dashboard.html"
    dash.build_dashboard(corpus, out)
    html = out.read_text(encoding="utf-8")
    match = re.search(r"const PAGES=(.*);\n", html)
    assert match is not None
    raw_json = match[1]
    assert "<" not in raw_json
    pages = json.loads(raw_json)
    assert pages[0]["t"] == "<!--<script>alert(1)</script>"


def test_page_template_markers_remain_data(tmp_path: Path) -> None:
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


@pytest.mark.parametrize(
    "payload",
    [
        "</StYlE><script>window.__wikiSentinel=1</script>",
        "1; } body { background: url(https://evil.invalid/leak); } :root { --x: 1",
        'image-set("https://evil.invalid/leak" 1x)',
        "image-set(url(https://evil.invalid/leak) 1x)",
        "var(--fallback, url(https://evil.invalid/leak))",
    ],
)
def test_enrichment_data_sanitized_against_style_and_css_breakout(
    tmp_path: Path, payload: str
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "page.md").write_text("# Page\n", encoding="utf-8")
    build_indexes(corpus)
    out = tmp_path / "dashboard.html"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        dash.build_dashboard(corpus, out, enrichment_data={"benign": 42, "attack": payload})
    html = out.read_text(encoding="utf-8")
    assert "https://evil.invalid/leak" not in html
    assert len([tag for tag, _ in _HTML(html).elements if tag == "script"]) == 1
    match = re.search(r'<style id="wiki-enrich-data">(.*?)</style>', html, re.DOTALL)
    if match is not None:
        assert "<" not in match[1]
