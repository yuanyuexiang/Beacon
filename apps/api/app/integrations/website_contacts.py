"""从餐厅官网找公开的联系方式：邮箱、电话、WhatsApp、社媒账号、联系表单。
只做规则匹配并给出所在页面；页面里也可能是建站公司、订位平台等第三方的联系方式，是否属于门店由人工确认。
找到联系方式不等于允许使用：渠道准入另行逐条核对。"""

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from app.integrations import website_entity
from app.integrations.social_profiles import classify_profile, identity, is_social_url

# 联系页优先，其次关于/订位，再到法律页
PAGE_PRIORITY = ["contact", "find-us", "find us", "visit", "about", "book", "reserv", "privacy", "terms"]
MAX_CONTACTS = 40

EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+\-]*@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")
ASSET_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js")
# 模板占位或平台自身的地址，不是门店邮箱
IGNORED_EMAIL_DOMAINS = {
    "example.com",
    "domain.com",
    "email.com",
    "yourdomain.com",
    "mysite.com",
    "sentry.io",
    "wixpress.com",
    "sentry.wixpress.com",
    "squarespace.com",
    "godaddy.com",
}
FREE_MAIL_DOMAINS = {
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
    e = unquote(raw).strip().strip(".").lower()
    if not EMAIL.fullmatch(e) or e.endswith(ASSET_SUFFIX):
        return None
    return None if e.partition("@")[2] in IGNORED_EMAIL_DOMAINS else e


def classify_link(href: str, base_url: str = "") -> tuple[str, str] | None:
    """把链接归为联系方式：（类型，规范化的值）。不是联系方式返回 None。"""
    href = (href or "").strip()
    if not href or href.startswith("#"):
        return None
    low = href.lower()
    if low.startswith("mailto:"):
        e = _email(href[7:].split("?")[0])
        return ("email", e) if e else None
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

    def add(kind: str, value: str, raw: str, start: int = -1, label: str = "") -> None:
        c = found.setdefault(
            (kind, identity(kind, value)),
            {
                "kind": kind,
                "value": value,
                "page_url": doc["url"],
                "evidence": [],
            },
        )
        if start < 0:
            start = text.find(label) if label else -1
        snippet = text[max(0, start - 160) : start + len(raw) + 160] if start >= 0 else ""
        evidence = {"page_url": doc["url"], "text": snippet, "raw_value": raw, "label": label}
        if evidence not in c["evidence"]:
            c["evidence"].append(evidence)

    for index, (href, label) in enumerate(doc["links"]):
        hit = classify_link(href, base_url)
        if hit:
            offsets = doc.get("link_offsets") or []
            add(*hit, href, offsets[index] if index < len(offsets) else -1, label=label)
    for m in EMAIL.finditer(text):
        e = _email(m.group(0))
        if e:
            add("email", e, m.group(0), m.start())
    for m in PHONE_TEXT.finditer(text):
        n = normalize_uk_phone(m.group(0))
        if n:
            add("phone", n, m.group(0), m.start())
    if doc.get("has_message_form") and "contact" in urlparse(doc["url"]).path.lower():
        add("contact_form", doc["url"], doc["url"], 0)
    return list(found.values())


def scan(website: str, fetch: Callable[[str], Any]) -> dict[str, Any]:
    """保留同一联系方式在不同页面的上下文，最多 40 个候选、每项 5 份证据。"""
    pages, docs = website_entity.crawl(website, fetch, PAGE_PRIORITY)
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
    return {
        "url": website,
        "pages": pages,
        "contacts": list(found.values())[:MAX_CONTACTS],
        "identity_documents": [
            {"id": f"page{i}", "url": d["url"], "text": d["text"][:5000]} for i, d in enumerate(docs)
        ],
    }
