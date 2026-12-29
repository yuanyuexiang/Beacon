"""只用本地构造的页面验证邮箱来源、原文及官网访问边界。"""

from types import SimpleNamespace

import pytest

from app.integrations import website_contacts as wc
from app.integrations import website_entity as entity

SITE = "https://cafe.test"


def html(body: str, final: str = SITE):
    return SimpleNamespace(status=200, kind="html", body=body.encode(), final_url=final)


def addresses(result):
    return {c["value"]: c["evidence"] for c in result["contacts"] if c["kind"] == "email"}


def test_footer_preserves_explicit_obfuscation_and_inline_boundaries():
    result = wc.scan(
        SITE,
        lambda _: html("""
        <footer><span>Bookings</span><span>hello@cafe.test</span><span>bar@cafe.test</span>
        <p><strong>O'Connor</strong><wbr>@<span>cafe</span>.<em>test</em></p>
        <p>Info [at] Bistro [dot] co [dot] uk</p><p>_manager(at)cafe(dot)test</p>
        <p>front (dot) desk [AT] Cafe [DOT] test</p>
        <p>kitchen+orders&#64;cafe&#46;test</p><p>Follow @bar.test</p>
        <p>info</p><p>@unrelated.test</p><p>Meet at noon dot com</p></footer>
        """),
    )
    emails = addresses(result)
    assert set(emails) == {
        "hello@cafe.test",
        "bar@cafe.test",
        "o'connor@cafe.test",
        "info@bistro.co.uk",
        "front.desk@cafe.test",
        "_manager@cafe.test",
        "kitchen+orders@cafe.test",
    }
    evidence = emails["info@bistro.co.uk"][0]
    assert evidence["page_url"] == SITE
    assert evidence["raw_value"] == "Info [at] Bistro [dot] co [dot] uk"
    assert evidence["raw_value"] in evidence["text"]


def test_mailto_reads_multiple_recipients_but_not_other_query_values():
    href = "mailto:ONE%40cafe.test,two+uk@cafe.test;three@cafe.test?to=four@cafe.test&body=hidden@cafe.test"
    assert wc.classify_link(href) == ("email", "one@cafe.test")
    result = wc.scan(
        SITE,
        lambda _: html(f"""
        <a href="{href}">Email</a>
        <a href="mailto:?to=owner%40cafe.test&amp;bcc=hidden@cafe.test"></a>
        <a href="mailto:?subject=hidden@cafe.test">Help</a>
        """),
    )
    assert set(addresses(result)) == {f"{v}@cafe.test" for v in ("one", "two+uk", "three", "four", "owner")}
    assert "hidden" not in str(result)
    assert addresses(result)["owner@cafe.test"][0]["raw_value"] == "mailto:owner@cafe.test"
    assert addresses(result)["one@cafe.test"][0]["raw_value"] == "mailto:ONE@cafe.test"


def test_json_ld_uses_only_organization_contact_fields_and_never_exposes_script():
    result = wc.scan(
        SITE,
        lambda _: html("""
        <script type="application/ld+json">not JSON "ignored@cafe.test"</script>
        <script type="application/ld+json; charset=utf-8">
        {"@graph":[{"@type":"Restaurant","email":"Info@Cafe.test","description":"private",
          "contactPoint":[{"email":["mailto:events@cafe.test","invalid"]}],
          "review":{"author":{"email":"ignored@cafe.test"}}},{"@type":"Person","email":"ignored@cafe.test"}]}
        </script>
        <script>window.config = {"email":"ignored@cafe.test","token":"private"}</script>
        <template><a href="mailto:ignored@cafe.test">hidden</a></template>
        <p>Venue</p>
        """),
    )
    assert set(addresses(result)) == {"info@cafe.test", "events@cafe.test"}
    assert addresses(result)["info@cafe.test"][0]["text"] == "Info@Cafe.test"
    assert result["identity_documents"][0]["text"] == "Venue"
    assert "ignored" not in str(result) and "private" not in str(result)


def test_keep_plausible_addresses_and_ignore_placeholders_assets_and_platforms():
    values = ["kitchen@email.com", "dining@domain.com", "thecafe@gmail.com", "orders@outlook.com"]
    invalid = [
        "yourname@email.com",
        "name@domain.com",
        "user@example.com",
        "logo@2x.png",
        "build@x.ingest.sentry.io",
        "a@wixpress.com",
        "broken..part@cafe.test",
        "other@-test.co.uk",
    ]
    result = wc.scan(SITE, lambda _: html(" ".join(values + invalid)))
    assert set(addresses(result)) == set(values)
    assert all(wc.classify_link("mailto:" + value) is None for value in invalid)
    assert wc.is_personal_email("hello@email.com") and wc.is_personal_email("info@domain.com")


def test_contact_pages_limited_to_two_extra_requests_and_not_used_for_entity_scan():
    links = ("/contact", "/locations", "/find-us", "/enquiries", "/team", "/other")
    pages = {
        SITE: "".join(f'<a href="{path}">Next</a>' for path in links),
        SITE + "/contact": """
            <a href="/contact#again">Contact</a>
            <a href="/find-us">Find us</a><a href="/locations">Locations</a><a href="/enquiries">Questions</a>
            <a href="https://other.test/contact">Contact</a>
            <a href="https://cafe.test:8443/contact">Contact</a>
            <a href="/location/bar">Bar</a><a href="/location/east">East</a><a href="/location/west">West</a>
        """,
        SITE + "/location/bar": 'info@cafe.test <a href="/contact/deep">Contact</a>',
        SITE + "/location/east": "info@cafe.test",
    }
    seen = []

    def fetch(url):
        seen.append(url)
        return html(pages.get(url, ""), url)

    result = wc.scan(SITE, fetch)
    assert len(seen) == len(set(seen)) == 7
    assert set(seen) == {SITE, *(SITE + p for p in links[:4]), SITE + "/location/bar", SITE + "/location/east"}
    evidence = addresses(result)["info@cafe.test"]
    assert {e["page_url"] for e in evidence} == {SITE + "/location/bar", SITE + "/location/east"}
    assert {d["url"] for d in result["identity_documents"]} == {SITE, SITE + "/contact", SITE + "/find-us"}
    seen.clear()
    entity.scan(SITE, fetch)
    assert seen == [SITE, SITE + "/contact"]


@pytest.mark.parametrize("target", ["https://www.facebook.com/cafe", "https://other.test/contact"])
def test_redirected_secondary_page_does_not_supply_contact_details(target):
    pages = {
        SITE: html('<a href="/get-in-touch">Details</a>'),
        SITE + "/get-in-touch": html('<a href="/contact/east">East</a>', SITE + "/get-in-touch"),
        SITE + "/contact/east": html("wrong@other.test", target),
    }
    result = wc.scan(SITE, pages.__getitem__)
    assert len(result["pages"]) == 3 and "wrong" not in str(result)


def test_footer_emails_survive_contact_limit_and_repeated_evidence_is_bounded():
    links = "".join(f'<a href="tel:+44123456{i:04}">Call</a>' for i in range(wc.MAX_CONTACTS))
    footer = "".join(f"<p>Contact {i} at info@cafe.test</p>" for i in range(100))
    result = wc.scan(SITE, lambda _: html(links + footer))
    assert len(result["contacts"]) == wc.MAX_CONTACTS
    assert len(addresses(result)["info@cafe.test"]) == 5


def test_www_alias_is_kept_on_first_page_but_secondary_links_stay_same_origin():
    contact = "https://www.cafe.test/contact"
    pages = {
        SITE: html(f'<a href="{contact}">Contact</a>'),
        contact: html('info@cafe.test <a href="https://www.cafe.test/location">Venue</a>', SITE + "/contact"),
    }
    result = wc.scan(SITE, pages.__getitem__)
    assert len(result["pages"]) == 2
    assert set(addresses(result)) == {"info@cafe.test"}
