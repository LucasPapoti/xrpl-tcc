"""Render the root README without exposing arbitrary project files."""

import re
from html import escape, unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import markdown2

from src.pistis.infrastructure.config import settings
from .flow import DIAGRAMS

PAGE = {"title": "Documentação", "template": "documentation.html"}
README_FILE = settings.PROJECT_DIR / "readme.md"
REPOSITORY = "https://github.com/brunolima2696/xrpl-tcc/blob/HEAD/"


class ReadmeMarkdown(markdown2.Markdown):
    def header_id_from_text(self, text, prefix, n=None):
        # Preserve the accents and leading hyphens used by GitHub's heading links.
        text = unescape(re.sub(r"<[^>]*>", "", text)).lower()
        slug = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
        count = self._count_from_header_id[slug]
        self._count_from_header_id[slug] += 1
        return slug if not count else f"{slug}-{count}"


def link_target(value):
    if value.startswith("#"):
        return value
    parsed = urlsplit(value)
    if parsed.scheme:
        return value if parsed.scheme in ("https", "http", "mailto") else None
    for index, (_, filename) in enumerate(DIAGRAMS, 1):
        if value == "docs/diagrams/" + filename:
            return f"/poc-pistis/flow#flow-part-{index}"
    return urljoin(REPOSITORY, value)


class ReadmeHTML(HTMLParser):
    """Keep document formatting, but strip executable markup and unsafe URLs."""

    tags = set("a p h1 h2 h3 h4 h5 h6 div span strong em b i s del code pre blockquote ul ol li table thead tbody tr th td hr br img".split())
    void = {"hr", "br", "img"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.tags:
            return
        clean = []
        for name, value in attrs:
            if value is None:
                continue
            if name in ("id", "class", "title", "alt", "align", "start"):
                clean.append((name, value))
            elif name == "href" and tag == "a":
                target = link_target(value)
                if target:
                    clean.append((name, target))
            elif name == "src" and tag == "img" and urlsplit(value).scheme == "https":
                clean.append((name, value))
        attributes = "".join(f' {name}="{escape(value, quote=True)}"' for name, value in clean)
        self.parts.append(f"<{tag}{attributes}>")

    def handle_endtag(self, tag):
        if tag in self.tags and tag not in self.void:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        self.parts.append(escape(data))


def render_readme():
    source = README_FILE.read_text(encoding="utf-8")
    source = re.sub(r"<div\b([^>]*)>", r'<div\1 markdown="1">', source)
    converted = ReadmeMarkdown(extras=["tables", "fenced-code-blocks", "header-ids", "markdown-in-html"]).convert(source)
    parser = ReadmeHTML()
    parser.feed(converted)
    return "".join(parser.parts)
