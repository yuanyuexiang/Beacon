"""网页解析的线性复杂度：结果与旧实现逐字一致，病态输入（大量链接、未闭合标签）不再平方增长。"""

import html as html_mod
import random
import re
import time

from app.integrations import website_entity
from app.modules.menus import analysis


def _old_visible_text(data: bytes) -> str:
    s = data.decode("utf-8", errors="ignore")
    t = re.sub(r"<script.*?</script>|<style.*?</style>|<noscript.*?</noscript>", " ", s, flags=re.S | re.I)
    t = html_mod.unescape(re.sub(r"<[^>]+>", "\n", t))
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t]+", " ", t)).strip()


VISIBLE_ATOMS = [
    "<script>",
    "</script>",
    "<SCRIPT type=x>",
    "</ScRiPt>",
    "<style>",
    "</style>",
    "<noscript>",
    "</noscript>",
    "<scripts>",
    "</script >",
    "<ſcript>",
    "</ſcript>",
    "<style",
    "<script",
    "<noscript",
    "<",
    ">",
    "<>",
    "<<",
    ">>",
    "<p>",
    "</p>",
    "<br/>",
    "<!-- c -->",
    "a<b",
    "b>c",
    "Soup £5",
    " ",
    "\n",
    "\t",
    "&amp;",
    "&nbsp;",
    "é",
]


def test_visible_text_matches_old_regex_output():
    rng = random.Random(7)
    for _ in range(4000):
        doc = "".join(rng.choice(VISIBLE_ATOMS) for _ in range(rng.randint(0, 25))).encode()
        assert analysis.html_visible_text(doc) == _old_visible_text(doc), doc
    page = b"<html><style>.a{}</style><script>var x='<p>'</script><h1>Menu</h1><p>Soup &amp; bread \xc2\xa35</p></html>"
    assert analysis.html_visible_text(page) == "Menu\nSoup & bread £5"


def test_visible_text_is_linear_on_unclosed_tags():
    hostile = b"<script" * 60_000 + b"<style x" * 60_000 + b"<" * 200_000 + b"Soup 5"
    started = time.perf_counter()
    text = analysis.html_visible_text(hostile)
    assert time.perf_counter() - started < 5  # 旧正则在此输入上需数十分钟
    assert text.endswith("Soup 5")


def _old_offsets(html: str) -> list[int]:
    """旧实现：每个 <a> 都把已有文本重新拼接、压缩空白后取长度。"""

    class Old(website_entity._Page):
        def handle_starttag(self, tag, attrs):
            super().handle_starttag(tag, attrs)
            if tag == "a" and tag not in self.SKIP:
                prefix = re.sub(r"\s+", " ", " ".join(self.text)).strip()
                self._link_start = len(prefix) + (1 if prefix else 0)

    page = Old()
    page.feed(html)
    return page.link_offsets


LINK_ATOMS = [
    "<a href='/x'>",
    "</a>",
    "<a href='/privacy'>Privacy",
    "<p>",
    "</p>",
    "Vesper",
    " ",
    "  ",
    "\n",
    "\t",
    "&nbsp;",
    "　",
    "\xa0",
    "<script>var a=1</script>",
    "<br>",
    "Ltd",
    "<textarea></textarea>",
]


def test_link_offsets_match_old_implementation():
    rng = random.Random(11)
    for _ in range(3000):
        doc = "".join(rng.choice(LINK_ATOMS) for _ in range(rng.randint(0, 30)))
        page = website_entity._Page()
        page.feed(doc)
        assert page.link_offsets == _old_offsets(doc), doc
        text = re.sub(r"\s+", " ", " ".join(page.text)).strip()
        assert all(0 <= offset <= len(text) + 1 for offset in page.link_offsets)


def test_many_links_parse_in_linear_time():
    doc = "<footer>" + "".join(f"<a href='/p{i}'>Page {i}</a> text " for i in range(20_000)) + "</footer>"
    started = time.perf_counter()
    text, links = website_entity.parse_page(doc)
    page = website_entity._Page()
    page.feed(doc)
    assert time.perf_counter() - started < 5  # 旧实现约 30 秒
    assert len(links) == 20_000
    assert text[page.link_offsets[-1] :].startswith("Page 19999")
