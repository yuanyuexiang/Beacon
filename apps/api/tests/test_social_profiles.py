"""合成官网链接与历史联系方式，无需访问平台。"""

import pytest

from app.integrations.social_profiles import classify_profile, identity, is_platform_link, is_social_url
from app.integrations.website_contacts import classify_link, extract_contacts


@pytest.mark.parametrize(
    "route",
    [
        "recover",
        "reg",
        "l.php",
        "lite",
        "about",
        "ad_campaign",
        "careers",
        "sideload",
        "settings",
        "allactivity",
        "%72ecover/initiate",
        "About/Privacy",
        "pages/create",
        "share.php",
        "groups/123",
        "reel/123",
        "login.php",
        "messages",
        "plugins/page.php",
        "marketplace",
        "watch",
        "photo.php",
        "events",
    ],
)
def test_facebook_platform_navigation_is_never_a_contact(route):
    url = f"https://www.facebook.com/{route}/?ref=footer#more"
    assert is_social_url(url)
    assert is_platform_link("facebook", url)
    assert is_platform_link("other_social", url)
    assert not is_platform_link("contact_form", url)
    assert classify_link(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://facebook.com/profile.php",
        "https://facebook.com/profile.php?id=X",
        "https://facebook.com/profile.php?id=123&id=456",
        "https://facebook.com/profile.php?id=123%26ref%3Dx",
        "https://facebook.com/pages/Name/abc",
        "https://facebook.com/people/Name/123/posts/456",
        "https://facebook.com/shop/posts/123",
        "https://facebook.com/shop%2Fposts",
        "https://facebook.com/shop/unknown",
        "https://l.facebook.com/Shop",
        "https://lm.facebook.com/Shop",
        "https://facebook.com/unknown.php",
        "https://www.facebook.com.evil.example/shop",
        "https://user@facebook.com/shop",
        "https://facebook.com:1234/shop",
        "https://[broken",
        "https://instagram.com/Shop/reel/abc",
        "https://x.com/Shop/status/123",
        "https://youtu.be/abc",
        "Shop",
    ],
)
def test_ambiguous_or_unsupported_links_are_neither_new_profiles_nor_known_platform_routes(url):
    assert classify_link(url) is None
    assert not is_platform_link("other_social", url)
    assert identity("other_social", url) == url


def test_profile_equivalence_preserves_both_source_links_and_distinct_facebook_ids():
    links = [
        "https://www.facebook.com/profile.php?id=61559899926443&ref=footer",
        "https://m.facebook.com/61559899926443/",
        "https://fb.com/pages/The-Bar/61559899926443",
        "https://facebook.com/p/The%20Bar/61559899926443",
        "https://mbasic.facebook.com/people/The-Bar/61559899926443",
        "https://www.facebook.com/303588722844592",
    ]
    for url in links:
        assert not is_platform_link("facebook", url)
        assert classify_profile(url)
    doc = {"url": "https://bar.example", "text": "Visit us", "links": [(url, "Visit us") for url in links]}
    first, second = extract_contacts(doc)
    assert first["value"] == "https://www.facebook.com/profile.php?id=61559899926443"
    assert [e["raw_value"] for e in first["evidence"]] == links[:5]
    assert second["value"] == links[5]
    assert identity("facebook", first["value"]) == "https://www.facebook.com/61559899926443"
    assert identity("email", first["value"]) == first["value"]


def test_never_extract_contacts_from_a_platform_page_even_if_it_links_to_another_real_profile():
    assert not extract_contacts(
        {
            "url": "https://www.facebook.com/profile.php?id=123",
            "text": "info@platform.example 020 7946 0123",
            "links": [("/reg", "Join"), ("/303588722844592", "Other page")],
        }
    )
    assert is_social_url("https://l.facebook.com/redirect")
    assert is_social_url("https://wa.me/447700900123")
    assert not is_social_url("https://shopfacebook.com/about")
    assert not is_social_url("https://facebook.com.shop.example/")
    assert not classify_link("https://shopwhatsapp.com/send?phone=447700900123")
    assert not classify_link("https://wa.me/message/SHOP447700900123")
    assert not extract_contacts(
        {
            "url": "https://shop.example",
            "base_url": "https://facebook.com/Shop",
            "links": [("/303588722844592", "Other page")],
            "text": "020 7946 0123",
        }
    )


@pytest.mark.parametrize(
    ("url", "kind", "canonical"),
    [
        ("https://en-gb.facebook.com/AboutCoffee/?ref=footer", "facebook", "https://www.facebook.com/aboutcoffee"),
        ("https://fb.com/The.Watch-Bar", "facebook", "https://www.facebook.com/the.watch-bar"),
        ("https://instagram.com/Reg.Cafe/", "instagram", "https://www.instagram.com/reg.cafe"),
        ("https://uk.linkedin.com/company/The-Bar", "linkedin", "https://www.linkedin.com/company/the-bar"),
        ("https://linkedin.com/company/Caf%C3%A9", "linkedin", "https://www.linkedin.com/company/caf%C3%A9"),
        ("https://twitter.com/The_Bar", "x", "https://x.com/the_bar"),
        ("https://youtube.com/channel/UCaBc", "youtube", "https://www.youtube.com/channel/UCaBc"),
    ],
)
def test_profile_urls_are_stable_and_reserved_words_only_match_entire_route(url, kind, canonical):
    assert classify_profile(url) == (kind, canonical)
    assert classify_profile(canonical) == (kind, canonical)
    assert identity("other_social", url) == canonical
    assert not is_platform_link(kind, canonical)


@pytest.mark.parametrize(
    "url",
    [
        "https://instagram.com/accounts/login",
        "https://instagram.com/direct",
        "https://instagram.com/about",
        "https://x.com/settings",
        "https://twitter.com/intent/tweet",
        "https://youtube.com/shorts/abc",
        "https://linkedin.com/feed",
        "https://tiktok.com/discover",
    ],
)
def test_other_social_functional_routes_are_not_profiles(url):
    assert is_platform_link("other_social", url)
    assert not is_platform_link("facebook", url)
    assert classify_link(url) is None


@pytest.mark.parametrize("url", ["https://tiktok.com/@shop/video/1", "https://linkedin.com/company/shop/about"])
def test_explicit_account_prefix_in_website_link_does_not_allow_targeting_the_subpage(url):
    assert classify_profile(url) is None
    account = classify_link(url)
    assert account and classify_profile(account[1]) == account
