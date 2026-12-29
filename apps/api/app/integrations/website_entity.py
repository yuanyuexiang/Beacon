"""从餐厅官网找公司披露信息：英国公司须在网站列明注册名称与公司编号，通常在页脚、隐私政策或条款页。
只做规则匹配，返回编号/名称及其所在页面与原文片段；是否为经营主体由 Companies House 精确核对后交人工确认。
页面里也可能出现建站公司等第三方的名称与编号，所以命中不等于主体。"""

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import ParseResult, urldefrag, urljoin, urlparse

from app.integrations import social_profiles

MAX_PAGES = 5  # 含首页
MAX_SECONDARY_PAGES = 2  # 仅联系方式扫描可跟进二级入口
MAX_REFS = 8
# 先看最可能披露主体的页面
LINK_PRIORITY = ["privacy", "terms", "legal", "imprint", "policy", "cookie", "about", "contact"]

_NUM = r"(?P<num>(?:SC|NI|OC|SO|NC|LP|SL|NL|FC|BR)\s?\d{6}|\d{7,8})(?!\d)"
NUMBER_PATTERNS = [
    # Company No. 01234567 / Company Registration Number: 1234567 / Registered number SC123456
    re.compile(
        r"(?:compan(?:y|ies\s+house)|\bco\.?|registered|registration|\breg\.?)\s*(?:registration\s*)?"
        r"(?:number|no\.?|num\.?|#)\s*[:.\-]?\s*" + _NUM,
        re.I,
    ),
    # Registered in England and Wales No. 01234567
    re.compile(
        r"registered\s+in\s+(?:england(?:\s*(?:and|&)\s*wales)?|wales|scotland|northern\s+ireland)"
        r"\D{0,60}?" + _NUM,
        re.I,
    ),
]
NOT_COMPANY = re.compile(r"\b(?:vat|charity|ico)\b", re.I)  # 增值税号、慈善登记号、ICO 登记号不是公司编号
# 连续的大写开头词 + Limited/Ltd/LLP/PLC；词内不含句点，避免跨句；后缀前必须是实词（排除 “New In & Limited”）
NAME = re.compile(
    r"(?<![\w&])((?:[A-Z][\w&'’\-]*)(?:\s+(?:[A-Z0-9][\w&'’\-]*|&|and|of|the)){0,6}"
    r"(?<!&)(?<!\sand)(?<!\sof)(?<!\sthe)\s+(?i:limited|ltd|llp|plc))(?![\w])"
)


@dataclass
class Ref:
    kind: str  # number | name
    value: str
    page_url: str
    snippet: str


class _Page(HTMLParser):
    """展平为纯文本并收集链接。页脚不能跳过：公司披露多在页脚。"""

    SKIP = {"script", "style", "noscript", "svg", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.link_offsets: list[int] = []
        self._link_start = 0
        self.has_message_form = False  # 页面有留言框（联系表单）
        self._skip = 0
        self._href: str | None = None
        self._label: list[str] = []
        # 增量维护 re.sub(r"\s+", " ", " ".join(self.text)) 的长度与首尾是否为空格，
        # 使每个链接的起点为 O(1)，不再每遇到 <a> 就重新拼接全文（大量链接时为平方复杂度）。
        self._flat_len = 0
        self._flat_lead = False
        self._flat_trail = False

    def _prefix_len(self) -> int:
        r"""等于 len(re.sub(r"\s+", " ", " ".join(self.text)).strip())。"""
        if not self._flat_len:
            return 0
        return max(0, self._flat_len - self._flat_lead - self._flat_trail)

    def _append_text(self, data: str) -> None:
        piece = re.sub(r"\s+", " ", (" " + data) if self.text else data)
        self.text.append(data)
        if not piece:
            return
        if not self._flat_len:
            self._flat_lead = piece[0] == " "
            self._flat_len = len(piece)
        else:
            # 已有文本以空格结尾且新片段以空格开头时，两段空白合并为一个空格。
            self._flat_len += len(piece) - (self._flat_trail and piece[0] == " ")
        self._flat_trail = piece[-1] == " "

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "a":
            self._href, self._label = dict(attrs).get("href"), []
            prefix = self._prefix_len()
            self._link_start = prefix + (1 if prefix else 0)
        elif tag == "textarea":
            self.has_message_form = True

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href:
            self.links.append((self._href, " ".join(self._label)))
            self.link_offsets.append(self._link_start)
            self._href = None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self._append_text(data)
        if self._href:
            self._label.append(data)

    def extra_fields(self) -> dict[str, Any]:
        return {}


def parse_page(html: str) -> tuple[str, list[tuple[str, str]]]:
    p = _Page()
    p.feed(html)
    return re.sub(r"\s+", " ", " ".join(p.text)).strip(), p.links


def _same_contact_site(base: ParseResult, target: ParseResult, *, allow_www: bool) -> bool:
    """首层保留同站 www 别名，新增的二级路径严格同源。"""
    if target.username is not None or target.scheme != base.scheme:
        return False
    left, right = base.netloc.lower(), target.netloc.lower()
    if allow_www:
        return left.removeprefix("www.") == right.removeprefix("www.")
    return left == right


def legal_links(
    links: list[tuple[str, str]],
    base_url: str,
    priority: list[str] | None = None,
    *,
    contact_depth: int | None = None,
    seen: set[str] | None = None,
) -> list[str]:
    """同站的隐私/条款/关于/联系页，按 priority 关键词的先后排序，至多 MAX_PAGES-1 个。"""
    priority = priority or LINK_PRIORITY
    base = urlparse(base_url)
    host = (base.hostname or "").removeprefix("www.")
    ranked: dict[str, int] = {}
    for href, label in links:
        try:
            url = urldefrag(urljoin(base_url, href)).url
            u = urlparse(url)
        except ValueError:
            continue
        if u.scheme not in ("http", "https") or (u.hostname or "").removeprefix("www.") != host:
            continue
        if contact_depth is not None and not _same_contact_site(base, u, allow_www=contact_depth == 1):
            continue
        if seen and url.rstrip("/") in seen:
            continue
        hay = f"{u.path} {label}".lower()
        # 允许 book、booking、book-now，避免把 Facebook Lite 当成订座入口。
        rank = next(
            (i for i, k in enumerate(priority) if k in hay and (k != "book" or re.search(r"(?<![a-z])book", hay))),
            None,
        )
        if rank is not None and url.rstrip("/") != base_url.rstrip("/"):
            ranked[url] = min(rank, ranked.get(url, rank))
    return sorted(ranked, key=lambda x: ranked[x])[: MAX_PAGES - 1]


def _snippet(text: str, start: int, end: int, pad: int = 50) -> str:
    return text[max(0, start - pad) : end + pad].strip()


def extract_refs(text: str, page_url: str) -> list[Ref]:
    out: list[Ref] = []
    for pat in NUMBER_PATTERNS:
        for m in pat.finditer(text):
            if NOT_COMPANY.search(text[max(0, m.start() - 20) : m.end()]):
                continue
            num = re.sub(r"\s", "", m.group("num")).upper().zfill(8)  # 常省略前导 0
            out.append(Ref("number", num, page_url, _snippet(text, m.start(), m.end())))
    for m in NAME.finditer(text):
        out.append(Ref("name", m.group(1).strip(), page_url, _snippet(text, m.start(), m.end())))
    unique: dict[tuple[str, str], Ref] = {}  # 同一编号可被两种写法规则同时命中
    for ref in out:
        unique.setdefault((ref.kind, ref.value), ref)
    return list(unique.values())


def crawl(
    website: str,
    fetch: Callable[[str], Any],
    priority: list[str] | None = None,
    *,
    page_type: type[_Page] = _Page,
    secondary_priority: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """默认只抓首页与同站的若干相关页。仅按显式的二级入口规则多读至多两页。
    返回（每页抓取结果，成功页面的文本/链接）。任何页面失败都只记录原因，不抛出。"""
    pages: list[dict[str, Any]] = []
    docs: list[dict[str, Any]] = []
    queue = [(website, 0)]
    seen = {website.rstrip("/")}
    secondary_left = MAX_SECONDARY_PAGES
    while queue:
        url, depth = queue.pop(0)
        # 联系方式与邮件准入都会走此处。平台页脚也不是餐厅的公司披露信息。
        if social_profiles.is_social_url(url):
            continue
        try:
            r = fetch(url)
            if r.status != 200 or r.kind != "html":
                raise ValueError(f"HTTP {r.status}（{r.kind}）")
            if social_profiles.is_social_url(r.final_url):
                # 官网跳转只保留可识别的主页地址，不读平台正文、页脚或二级链接。
                profile = social_profiles.classify_profile(r.final_url)
                if not profile:
                    raise ValueError("网页跳转至社交平台，未识别出主页")
                pages.append({"url": url, "ok": True, "error": None, "social_profile": profile[1]})
                continue
            if depth and secondary_priority:
                origin, final = urlparse(url), urlparse(r.final_url)
                if not _same_contact_site(origin, final, allow_www=depth == 1):
                    raise ValueError("联系页跳转至其他来源，未采集页面内容")
        except Exception as e:
            pages.append({"url": url, "ok": False, "error": f"{e.__class__.__name__}: {e}"[:200]})
            continue
        page = page_type()
        page.feed(r.body.decode("utf-8", errors="replace"))
        pages.append({"url": url, "ok": True, "error": None})
        docs.append(
            {
                "url": url,
                "base_url": r.final_url,
                "text": re.sub(r"\s+", " ", " ".join(page.text)).strip(),
                "links": page.links,
                "link_offsets": page.link_offsets,
                "has_message_form": page.has_message_form,
                **page.extra_fields(),
            }
        )
        if depth == 2 or (depth == 1 and (not secondary_priority or not secondary_left)):
            continue
        seen.add(r.final_url.rstrip("/"))
        links = legal_links(
            page.links,
            r.final_url,
            priority if depth == 0 else secondary_priority,
            contact_depth=depth + 1 if secondary_priority else None,
            seen=seen if depth else None,
        )
        for link in links:
            if link.rstrip("/") in seen:
                continue
            seen.add(link.rstrip("/"))
            queue.append((link, depth + 1))
            if depth == 1:
                secondary_left -= 1
                if not secondary_left:
                    break
    return pages, docs


def scan(website: str, fetch: Callable[[str], Any]) -> dict[str, Any]:
    """抓首页与同站的法律/关于页并提取公司披露信息。"""
    pages, docs = crawl(website, fetch)
    refs: dict[tuple[str, str], Ref] = {}
    for doc in docs:
        for ref in extract_refs(doc["text"], doc["url"]):
            refs.setdefault((ref.kind, ref.value.lower()), ref)  # 同一编号/名称只留首次出现的页面
    ordered = sorted(refs.values(), key=lambda x: x.kind != "number")  # 编号比名称可靠，优先保留
    return {"url": website, "pages": pages, "refs": [asdict(x) for x in ordered[:MAX_REFS]]}
