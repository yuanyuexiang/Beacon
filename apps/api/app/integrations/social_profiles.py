"""社媒主页识别。只判断 URL 是否指向账号，不判断账号与门店的归属关系。"""

import re
from urllib.parse import SplitResult, parse_qs, quote, unquote, urlsplit

_DOMAINS = {
    "facebook.com": "facebook",
    "fb.com": "facebook",
    "instagram.com": "instagram",
    "tiktok.com": "tiktok",
    "twitter.com": "x",
    "x.com": "x",
    "linkedin.com": "linkedin",
    "youtube.com": "youtube",
}
# 这些域的页面也不能作为门店官网解析，但短链、聊天入口等不能直接当成主页。
_SOCIAL_DOMAINS = set(_DOMAINS) | {
    "fb.me",
    "fb.watch",
    "m.me",
    "messenger.com",
    "instagr.am",
    "t.co",
    "youtu.be",
    "wa.me",
    "whatsapp.com",
}
_BASE = {
    "instagram": "https://www.instagram.com/",
    "facebook": "https://www.facebook.com/",
    "tiktok": "https://www.tiktok.com/",
    "x": "https://x.com/",
    "linkedin": "https://www.linkedin.com/",
    "youtube": "https://www.youtube.com/",
}
_PROFILE_PATHS = {
    "facebook": r"[A-Za-z0-9._-]+",
    "instagram": r"[A-Za-z0-9._]+",
    "x": r"[A-Za-z0-9_]+",
    "tiktok": r"@[A-Za-z0-9._]+",
    "linkedin": r"(in|company)/[\w.-]+",
    "youtube": r"(@[\w.-]+|channel/[A-Za-z0-9_-]+|(?:c|user)/[\w.-]+)",
}
_FB_LEGACY = {"people", "pages", "p"}


def _routes(names: str) -> frozenset[str]:
    return frozenset(names.split())


# 只匹配解码后的完整首段，避免误伤 AboutCoffee、TheWatchBar 等门店。
_RESERVED = {
    "facebook": _routes("""
        recover reg l.php lite about ad_campaign careers sideload settings allactivity
        login login.php logout logout.php signup register checkpoint account accounts security hacked
        help support policies policy.php privacy privacy_center terms legal cookies safety communitystandards
        ads advertising adsmanager business marketplace fundraising fundraisers gaming games
        share share.php sharer sharer.php dialog tr plugins connect developers developer
        home home.php facebook feed feeds friends notifications messages messenger mobile directory
        groups events places search hashtag hashtags watch reel reels live story stories story.php
        post posts photo photos photo.php video videos video.php permalink.php
    """),
    "instagram": _routes("""
        p reel reels explore stories accounts tv share direct login signup legal privacy about
        help support settings developer developers directory web api oauth hashtags
    """),
    "tiktok": _routes("share tag discover music login signup about legal explore search video live"),
    "x": _routes("""
        intent share home hashtag search i login signup messages settings notifications
        explore privacy tos help about compose jobs communities
    """),
    "linkedin": _routes("sharing sharearticle share feed login signup posts jobs help learning pulse authwall"),
    "youtube": _routes("watch embed results playlist shorts feed gaming account redirect live signin"),
}


def is_social_url(url: str) -> bool:
    """包括平台子域、功能页、短链和内容页，匹配域名边界。"""
    try:
        host = (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in _SOCIAL_DOMAINS)


def _parse(url: str) -> tuple[str, SplitResult, list[str]] | None:
    try:
        u = urlsplit(url.strip())
        if u.scheme not in {"http", "https"} or u.username is not None or u.port not in {None, 80, 443}:
            return None
        host = (u.hostname or "").rstrip(".")
        subdomain, domain = "", host
        if host not in _DOMAINS:
            subdomain, _, domain = host.partition(".")
        platform = _DOMAINS.get(domain)
        if not platform or host.startswith(".") or subdomain == "lm":
            return None
        # 跳转、帮助、商业后台等子域的同名路径不能转成普通账号。
        if subdomain not in {"", "www", "m"} and not (
            (platform == "facebook" and subdomain in {"mbasic", "mobile", "web"})
            or (platform in {"facebook", "linkedin"} and re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", subdomain))
        ):
            return None
        path = unquote(u.path, errors="strict").strip("/")
        return platform, u, path.split("/") if path else []
    except ValueError:
        return None


def _platform_route(platform: str, parts: list[str]) -> bool:
    if not parts or parts[0].lower() in _RESERVED[platform]:
        return True
    if platform == "facebook" and parts[0].lower() in _FB_LEGACY:
        return len(parts) == 1 or (
            len(parts) == 2 and parts[0].lower() == "pages" and parts[1].lower() in {"create", "category", "feed"}
        )
    return False


def is_platform_link(channel: str, value: str) -> bool:
    """只认明确的平台入口。无法解析、未知路径和手填账号不能据此隔离历史记录。"""
    if channel not in _BASE and channel != "other_social":
        return False
    parsed = _parse(value)
    return bool(parsed and channel in {parsed[0], "other_social"} and _platform_route(parsed[0], parsed[2]))


def classify_profile(url: str, *, from_link: bool = False) -> tuple[str, str] | None:
    """严格识别主页。官网链接可从少数带明确账号前缀的子页提取账号，不能直接用子页作为目标。"""
    parsed = _parse(url)
    if not parsed:
        return None
    platform, u, parts = parsed
    if _platform_route(platform, parts) or any(part in {"", ".", ".."} for part in parts) or "%2f" in u.path.lower():
        return None
    first = parts[0].lower()
    path = "/".join(parts)
    if platform == "facebook" and first == "profile.php":
        ids = parse_qs(u.query, keep_blank_values=True).get("id", [])
        if len(parts) != 1 or len(ids) != 1 or not re.fullmatch("[0-9]+", ids[0]):
            return None
        return platform, _BASE[platform] + f"profile.php?id={ids[0]}"
    if platform == "facebook" and first in _FB_LEGACY:
        if len(parts) != 3 or not re.fullmatch("[0-9]+", parts[2]):
            return None
        path = parts[2]
    if from_link and len(parts) == 3:
        if platform == "tiktok" and parts[1] == "video" and re.fullmatch("[0-9]+", parts[2]):
            path = parts[0]
        elif platform == "linkedin" and parts[2] == "about":
            path = "/".join(parts[:2])
    if not re.fullmatch(_PROFILE_PATHS[platform], path) or (platform == "facebook" and first.endswith(".php")):
        return None
    # YouTube 频道 ID 区分大小写。
    return platform, _BASE[platform] + quote(path if platform == "youtube" else path.lower(), safe="@/")


def identity(kind: str, value: str) -> str:
    """去重键不替换原始来源。不猜测别名和数字 ID 是否指向同一账号。"""
    if kind == "email":
        # 与拒收匹配保持一致，仅用于去重，不改动已保存地址或其核验记录。
        return value.strip().lower()
    if kind not in _BASE and kind != "other_social":
        return value
    profile = classify_profile(value)
    if not profile or kind not in {profile[0], "other_social"}:
        return value
    platform, canonical = profile
    if platform == "facebook":
        return canonical.replace("/profile.php?id=", "/")
    return canonical
