#!/usr/bin/env python3
"""HTML into something a model can read.

web_fetch used to hand the model raw HTML cut at 4,000 characters — on a modern
page that is the <head> and half a script tag. Pure stdlib (html.parser): the
pet runs on a bare framework Python and takes no dependency for this.
"""
import html
import re
import urllib.parse
from html.parser import HTMLParser

HIDDEN = frozenset({"script", "style", "noscript", "svg", "template", "iframe", "head"})
CHROME = frozenset({"nav", "footer", "aside"})
PARAGRAPHS = frozenset({"p", "div", "section", "article", "main", "table", "pre",
                        "blockquote", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
                        "header", "form"})
LINES = frozenset({"br", "li", "tr", "dt", "dd"})
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
MAIN = frozenset({"main", "article"})
MIN_MAIN_CHARS = 200
MAX_LINKS = 30
_PRE = ""          # marks <pre> text, whose spacing is kept as written
_SPACE = re.compile(r"\s+")
_TAGS = re.compile(r"<[^>]+>")
_DDG_BLOCK = 'class="result results_links'
_DDG_ANCHOR = re.compile(r'<a\b([^>]*\bclass="result__a"[^>]*)>(.*?)</a>', re.S)
_DDG_SNIPPET = re.compile(r'class="result__snippet"[^>]*>(.*?)</a>', re.S)
_HREF = re.compile(r'\bhref="([^"]+)"')


class _Reader(HTMLParser):
    def __init__(self, base_url, skip_chrome):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.skipped = HIDDEN | (CHROME if skip_chrome else frozenset())
        self.title = ""
        self.parts = []
        self.links = []
        self.main_spans = []             # (start, end) into parts: the marked content
        self._depth = 0                  # inside this many skipped elements
        self._main_tag = None            # the element that opened the content …
        self._main_depth = 0             # … and how many of its kind are open inside
        self._main_start = 0
        self._pre = 0
        self._in_title = False
        self._href = None
        self._anchor = []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in self.skipped:
            self._depth += 1
            return
        if self._depth:
            return
        if self._main_tag is None:
            if tag in MAIN or dict(attrs).get("role") == "main":
                self._main_tag, self._main_depth = tag, 1
                self._main_start = len(self.parts)
        elif tag == self._main_tag:
            self._main_depth += 1
        if tag in PARAGRAPHS:
            self.parts.append("\n\n")
        elif tag in LINES:
            self.parts.append("\n")
        if tag in HEADINGS:
            self.parts.append("#" * int(tag[1]) + " ")
        elif tag == "li":
            self.parts.append("- ")
        elif tag in ("td", "th"):
            self.parts.append(" ")
        elif tag == "pre":
            self._pre += 1
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            self._href = urllib.parse.urljoin(self.base_url, href) if href else None
            self._anchor = []

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.skipped:
            self._depth = max(0, self._depth - 1)
            return
        if self._depth:
            return
        if tag == "pre":
            self._pre = max(0, self._pre - 1)
        elif tag == "a" and self._href:
            text = " ".join("".join(self._anchor).split())
            if text and self._href.startswith(("http://", "https://")):
                self.links.append((text, self._href))
            self._href = None
        if tag in PARAGRAPHS:
            self.parts.append("\n\n")
        if tag == self._main_tag:
            self._main_depth -= 1
            if self._main_depth == 0:
                self.main_spans.append((self._main_start, len(self.parts)))
                self._main_tag = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._depth:
            return
        if self._pre:
            self.parts.append("\n".join(_PRE + line for line in data.split("\n")))
        else:
            self.parts.append(_SPACE.sub(" ", data))
        if self._href is not None:
            self._anchor.append(data)


def _read(markup, base_url, skip_chrome):
    reader = _Reader(base_url, skip_chrome)
    try:
        reader.feed(markup)
        reader.close()
    except Exception:
        pass                             # whatever was read so far is the page
    return reader


def _tidy(parts):
    """Lines without stray spaces, at most one blank line in a row."""
    out, blank = [], True                # True: swallow leading blank lines
    for line in "".join(parts).split("\n"):
        line = line.replace(_PRE, "").rstrip() if _PRE in line else " ".join(line.split())
        if line:
            out.append(line)
            blank = False
        elif not blank:
            out.append("")
            blank = True
    return "\n".join(out).strip("\n")


def looks_like_html(text):
    head = text[:2000].lower()
    return "<html" in head or "<!doctype html" in head or "<body" in head


def html_to_text(markup, base_url=""):
    """Title, readable body text and the page's links, in that order."""
    reader = _read(markup, base_url, skip_chrome=True)
    body = _tidy(reader.parts)
    if len(body) < 200 and len(markup) > 2000:
        # An unclosed <nav> swallows the rest of a sloppy page. Read it again
        # with navigation kept rather than return an empty article.
        reader = _read(markup, base_url, skip_chrome=False)
        body = _tidy(reader.parts)
    # Sphinx, MDN and most blogs mark their content (<main>, <article>,
    # role="main") while their navigation is plain <div>s. Where a page says
    # what its content is, that is the page.
    marked = _tidy([part for start, end in reader.main_spans
                    for part in reader.parts[start:end]])
    if len(marked) >= MIN_MAIN_CHARS:
        body = marked
    out = []
    title = " ".join(reader.title.split())
    if title:
        out.append(f"# {title}")
    if body:
        out.append(body)
    seen, links = set(), []
    for text, url in reader.links:
        if url not in seen:
            seen.add(url)
            links.append(f"- {text[:80]}: {url}")
    if links:
        out.append("Links:\n" + "\n".join(links[:MAX_LINKS]))
    return "\n\n".join(out)


def _plain(fragment):
    return " ".join(html.unescape(_TAGS.sub("", fragment)).split())


def _real_url(href):
    """The page a DuckDuckGo result points at, or "" for an ad."""
    if href.startswith("//"):
        href = "https:" + href
    parts = urllib.parse.urlsplit(href)
    if parts.netloc.endswith("duckduckgo.com"):
        if parts.path.startswith("/y.js"):
            return ""
        target = urllib.parse.parse_qs(parts.query).get("uddg")
        return target[0] if target else ""
    return href if parts.scheme in ("http", "https") else ""


def parse_duckduckgo(markup):
    """[{title, url, content}] from DuckDuckGo's HTML result page.

    Each result is a `result results_links` block with a `result__a` link and,
    usually, a `result__snippet`. Links are sometimes wrapped in a
    /l/?uddg=<real url> redirect; sponsored results point at /y.js and are
    dropped. Raises ValueError when the page is a bot check instead of results.
    """
    results = []
    for block in markup.split(_DDG_BLOCK)[1:]:
        anchor = _DDG_ANCHOR.search(block)
        href = _HREF.search(anchor.group(1)) if anchor else None
        url = _real_url(html.unescape(href.group(1))) if href else ""
        if not url:
            continue
        snippet = _DDG_SNIPPET.search(block)
        results.append({"title": _plain(anchor.group(2)), "url": url,
                        "content": _plain(snippet.group(1)) if snippet else ""})
    if not results and re.search(r"anomaly|challenge-form|captcha", markup, re.I):
        raise ValueError("DuckDuckGo asked for a human check")
    return results
