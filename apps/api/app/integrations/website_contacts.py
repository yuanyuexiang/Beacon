"""从餐厅官网找公开的联系方式：邮箱、电话、WhatsApp、社媒账号、联系表单。
只做规则匹配并给出所在页面；页面里也可能是建站公司、订位平台等第三方的联系方式，是否属于门店由人工确认。
找到联系方式不等于允许使用：渠道准入另行逐条核对。"""

import json
import re
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from app.integrations import website_entity
from app.integrations.social_profiles import classify_profile, identity, is_social_url

# 二级链接只跟进明确的联系、门店入口，不遍历站点。
CONTACT_LINKS = [
    "contact",
    "get-in-touch",
    "get in touch",
    "reach-us",
    "reach us",
    "enquir",
    "inquir",
    "email",
    "find-us",
    "find us",
    "location",
    "branch",
    "our-restaurants",
    "our restaurants",
    "venue",
    "stores",
]
PAGE_PRIORITY = [*CONTACT_LINKS, "visit", "team", "about", "book", "reserv", "privacy", "terms"]
# 主体准入只使用原有整页范围，新增入口只为联系方式提供逐项原文。
IDENTITY_PRIORITY = ["contact", "find-us", "find us", "visit", "about", "book", "reserv", "privacy", "terms"]
MAX_CONTACTS = 40

_LOCAL = r"[A-Za-z0-9_+%-][A-Za-z0-9._%+'-]{0,63}"
_LABEL = r"[A-Za-z0-9-]{1,63}"
EMAIL = re.compile(rf"{_LOCAL}@{_LABEL}(?:\.{_LABEL})+")
# 只还原有明确符号的写法，不把普通英文的 at、dot 拼成地址。边界避免截取不支持的邮箱后半截。
_AT = r"(?:@|[ \t]{1,8}@[ \t]{1,8}|[ \t]{0,8}(?:\[at\]|\(at\))[ \t]{0,8})"
_MASKED_DOT = r"[ \t]{0,8}(?:\[dot\]|\(dot\))[ \t]{0,8}"
_DOT = rf"(?:\.|{_MASKED_DOT})"
_TEXT_EMAIL = re.compile(
    rf"(?<![\w@.!#$%&*+/=?^'’|~-]){_LOCAL}(?:{_MASKED_DOT}{_LOCAL}){{0,5}}{_AT}"
    rf"{_LABEL}(?:{_DOT}{_LABEL}){{1,126}}(?![\w@-]|\.[\w-])",
    re.IGNORECASE,
)
ASSET_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js", ".avif", ".ico", ".woff", ".woff2")
# 模板占位或平台自身的地址，不是门店邮箱
IGNORED_EMAIL_DOMAINS = {
    "example.com",
    "example.net",
    "example.org",
    "yourdomain.com",
    "mysite.com",
    "sentry.io",
    "wixpress.com",
    "sentry.wixpress.com",
    "squarespace.com",
    "godaddy.com",
}
PLACEHOLDER_LOCAL = {
    "email",
    "example",
    "name",
    "test",
    "user",
    "your",
    "you",
    "yourname",
    "youremail",
    "your-email",
    "your.email",
    "yournamehere",
}
FREE_MAIL_DOMAINS = {
    # 这两类通用域名只视为待核实，不能靠 info 等前缀推断门店职务。
    "domain.com",
    "email.com",
    "gmail.com",
    "googlemail.com",
    "hotmail.com",
    "hotmail.co.uk",
    "outlook.com",
    "live.co.uk",
    "live.com",
    "yahoo.com",
    "yahoo.co.uk",
    "icloud.com",
    "me.com",
    "aol.com",
    "btinternet.com",
}
# 通用职能前缀：指向岗位或门店而非个人
GENERIC_LOCAL = {
    "secretary",
    "reception",
    "receptionist",
    "business",
    "procurement",
    "purchasing",
    "info",
    "hello",
    "hi",
    "hey",
    "contact",
    "enquiries",
    "enquiry",
    "inquiries",
    "bookings",
    "booking",
    "reservations",
    "reservation",
    "reserve",
    "events",
    "office",
    "admin",
    "sales",
    "team",
    "mail",
    "email",
    "eat",
    "restaurant",
    "kitchen",
    "orders",
    "order",
    "feedback",
    "support",
    "press",
    "marketing",
    "careers",
    "jobs",
    "manager",
    "management",
    "accounts",
    "privatehire",
    "parties",
    "catering",
}
PHONE_TEXT = re.compile(r"(?<![\d+])(?:\+44[\s\-.]?\(?0?\)?[\s\-.]?|\(?0)\d(?:[\s\-.()]{0,2}\d){8,9}(?!\d)")


def normalize_uk_phone(raw: str) -> str | None:
    """规范为 +44 开头的写法；不像英国号码的返回 None。"""
    d = re.sub(r"[^\d+]", "", raw or "")
    if d.startswith("+44"):
        n = d[3:]
    elif d.startswith("0044"):
        n = d[4:]
    elif d.startswith("44") and len(d) >= 11:
        n = d[2:]
    elif d.startswith("0"):
        n = d[1:]
    else:
        return None
    n = n.lstrip("0")  # +44 (0)20 …
    return f"+44{n}" if len(n) in (9, 10) and n[0] in "12378" else None


def is_personal_email(email: str) -> bool:
    """可能指向个人的邮箱：免费邮箱域名，或前缀不是通用职能词。只是提示，交人工判断。"""
    local, _, domain = email.partition("@")
    if domain in FREE_MAIL_DOMAINS:
        return True
    return not any(t in GENERIC_LOCAL for t in re.split(r"[._\-+\d]+", local) if t)


def _email(raw: str) -> str | None:
    e = raw.strip().lower()
    if len(e) > 254 or not EMAIL.fullmatch(e) or e.endswith(ASSET_SUFFIX):
        return None
    local, _, domain = e.partition("@")
    if ".." in local or local.endswith(".") or any(p.startswith("-") or p.endswith("-") for p in domain.split(".")):
        return None
    if not re.fullmatch("[a-z]{2,63}|xn--[a-z0-9-]+", domain.rpartition(".")[2]):
        return None
    if domain in IGNORED_EMAIL_DOMAINS or domain.endswith((".sentry.io", ".wixpress.com")):
        return None
    if domain in {"domain.com", "email.com"} and local in PLACEHOLDER_LOCAL:
        return None
    return e


def _recipients(href: str) -> Iterator[tuple[str, str]]:
    """只读显式收件人，绝不搜索 subject、body 或抄送字段中的地址。"""
    path, _, query = href[7:].partition("?")
    fields = [path]
    for item in query.split("&"):
        key, _, value = item.partition("=")
        if key.lower() == "to":
            fields.append(value)
    for field in fields:
        for raw in re.split("[,;]", unquote(field)):
            if address := _email(raw):
                yield address, raw.strip()


def _structured_emails(data: str) -> Iterator[str]:
    """只接收结构化数据中明确的 email 字段，不解析普通脚本或把 JSON 交给下游。"""
    if len(data) > 256_000 or "email" not in data:
        return
    try:
        nodes = [json.loads(data)]
    except (ValueError, RecursionError):
        return
    while nodes:
        node = nodes.pop()
        if isinstance(node, list):
            nodes.extend(reversed(node))
        elif isinstance(node, dict):
            types = node.get("@type")
            if any(t in ("Person", "Review", "Comment") for t in (types if isinstance(types, list) else [types])):
                continue
            values = node.get("email")
            for value in values if isinstance(values, list) else [values]:
                if not isinstance(value, str):
                    continue
                if value.lower().startswith("mailto:"):
                    for _, raw in _recipients(value):
                        yield raw
                elif _email(value):
                    yield value.strip()
            # 不遍历评论、撰稿人或站点开发者等无关对象。
            for key in ("@graph", "mainEntity", "contactPoint", "location", "department", "subOrganization"):
                if key in node:
                    nodes.append(node[key])


class _ContactPage(website_entity._Page):
    """邮箱保留行内文字的原始接续，块级元素之间断开，避免把不相邻的内容拼在一起。"""

    INLINE = {"span", "strong", "b", "em", "i", "u", "small", "wbr", "font", "mark"}

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._structured: list[str] = []
        self._json_ld = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip and tag not in self.SKIP:
            return
        if tag not in self.INLINE:
            self._parts.append("\n")
        if tag == "script":
            mime = (dict(attrs).get("type") or "").split(";")[0].strip().lower()
            self._json_ld = not self._skip and mime == "application/ld+json"
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if self._skip and tag not in self.SKIP:
            return
        if tag not in self.INLINE:
            self._parts.append("\n")
        if tag == "script":
            self._json_ld = False
        super().handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._json_ld:
            for address in _structured_emails(data):
                if len(self._structured) >= MAX_CONTACTS:
                    break
                self._structured.append(address)
        if not self._skip and data:
            # 只跨行内标签连接邮箱分隔符，不把标签“Bookings”和旁边完整的邮箱粘成一个新地址。
            if self._parts and not self._parts[-1].endswith(("@", ".")) and not data.startswith(("@", ".")):
                self._parts.append(" ")
            self._parts.append(data)
        super().handle_data(data)

    def extra_fields(self) -> dict[str, Any]:
        return {"email_text": "".join(self._parts), "structured_emails": self._structured}


def classify_link(href: str, base_url: str = "") -> tuple[str, str] | None:
    """把链接归为联系方式：（类型，规范化的值）。不是联系方式返回 None。"""
    href = (href or "").strip()
    if not href or href.startswith("#"):
        return None
    low = href.lower()
    if low.startswith("mailto:"):
        first = next(_recipients(href), None)
        return ("email", first[0]) if first else None
    if low.startswith("tel:"):
        n = normalize_uk_phone(unquote(href[4:]))
        return ("phone", n) if n else None
    try:
        url = urljoin(base_url, href)
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.username is not None:
            return None
    except ValueError:
        return None
    host = u.hostname.lower()
    if host == "wa.me" or ((host == "whatsapp.com" or host.endswith(".whatsapp.com")) and "phone=" in u.query):
        raw = unquote(u.path.strip("/")) if host == "wa.me" else (parse_qs(u.query).get("phone") or [""])[0]
        # /message/ 后面是短码，不能把其中的数字拼成电话号码。
        if not re.fullmatch(r"\+?[0-9\s().-]+", raw):
            return None
        digits = re.sub(r"\D", "", raw)
        number = normalize_uk_phone(digits) or (f"+{digits}" if 8 <= len(digits) <= 15 else None)
        return ("whatsapp", number) if number else None
    return classify_profile(url, from_link=True)


def extract_contacts(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """提取值与原文窗口；链接值来自 href，周围文字保留用途和所属门店。"""
    base_url = doc.get("base_url") or doc["url"]
    if is_social_url(doc["url"]) or (base_url != doc["url"] and is_social_url(base_url)):
        return []
    found: dict[tuple[str, str], dict[str, Any]] = {}
    text = doc["text"]

    def add(kind: str, value: str, raw: str, start: int = -1, label: str = "", source: str = text) -> None:
        key = (kind, identity(kind, value))
        if key not in found and len(found) >= MAX_CONTACTS + (MAX_CONTACTS if kind == "email" else 0):
            return
        c = found.setdefault(
            key,
            {
                "kind": kind,
                "value": value,
                "page_url": doc["url"],
                "evidence": [],
            },
        )
        if len(c["evidence"]) >= 5:
            return
        if start < 0:
            start = source.find(label) if label else -1
        snippet = source[max(0, start - 160) : start + len(raw) + 160] if start >= 0 else ""
        if kind == "email" and not snippet.strip():
            snippet = raw
        evidence = {"page_url": doc["url"], "text": snippet, "raw_value": raw, "label": label}
        if evidence not in c["evidence"]:
            c["evidence"].append(evidence)

    offsets = doc.get("link_offsets") or []
    for index, (href, label) in enumerate(doc["links"]):
        start = offsets[index] if index < len(offsets) else -1
        if href.strip().lower().startswith("mailto:"):
            for address, raw in _recipients(href.strip()):
                add("email", address, "mailto:" + raw, start, label)
            continue
        hit = classify_link(href, base_url)
        if hit:
            add(*hit, href, start, label)
    email_text = doc.get("email_text", text)
    for m in _TEXT_EMAIL.finditer(email_text):
        raw = m.group(0)
        e = _email(re.sub(_DOT, ".", re.sub(_AT, "@", raw, flags=re.I), flags=re.I))
        if e:
            add("email", e, raw, m.start(), source=email_text)
    for raw in doc.get("structured_emails", []):
        if e := _email(raw):
            add("email", e, raw, 0, "JSON-LD email", raw)
    for m in PHONE_TEXT.finditer(text):
        n = normalize_uk_phone(m.group(0))
        if n:
            add("phone", n, m.group(0), m.start())
    if doc.get("has_message_form") and "contact" in urlparse(doc["url"]).path.lower():
        add("contact_form", doc["url"], doc["url"], 0)
    return list(found.values())


def scan(website: str, fetch: Callable[[str], Any]) -> dict[str, Any]:
    """保留同一联系方式在不同页面的上下文，最多 40 个候选、每项 5 份证据。"""
    pages, docs = website_entity.crawl(
        website, fetch, PAGE_PRIORITY, page_type=_ContactPage, secondary_priority=CONTACT_LINKS
    )
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for doc in docs:
        for c in extract_contacts(doc):
            key = (c["kind"], identity(c["kind"], c["value"]))
            if key not in found:
                found[key] = c
            else:
                evidence = found[key]["evidence"]
                evidence.extend(e for e in c["evidence"] if e not in evidence)
            found[key]["evidence"] = found[key]["evidence"][:5]
    contacts = list(found.values())
    if len(contacts) > MAX_CONTACTS:
        # 只在超限时给邮箱预留位置，避免首页电话、社媒链接挤掉联系页的邮箱。
        preferred = [c for c in contacts if c["kind"] == "email"][:5]
        contacts = preferred + [c for c in contacts if c not in preferred]
    identity_urls = {website}
    if docs:
        identity_urls.update(website_entity.legal_links(docs[0]["links"], docs[0]["base_url"], IDENTITY_PRIORITY))
    return {
        "url": website,
        "pages": pages,
        "contacts": contacts[:MAX_CONTACTS],
        "identity_documents": [
            {"id": f"page{i}", "url": d["url"], "text": d["text"][:5000]}
            for i, d in enumerate(docs)
            if d["url"] in identity_urls
        ],
    }
