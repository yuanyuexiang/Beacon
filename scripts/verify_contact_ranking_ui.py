"""联系方式及推荐筛选回归。拦截全部 API，只核验候选和记录所选项，不创建草稿或发送。"""

import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit

import verify_detail_workspace_ui as fixture
from playwright.async_api import async_playwright, expect

BASE = os.environ.get("BEACON_UI_URL", "http://localhost:3000").rstrip("/")
OUT = Path("data/devchecks")
LEAD = f"/api/leads/{fixture.ID}"
EXISTING = fixture.CONTACT["contact_ref"]
BLOCKED = "stop@cafe.example"
NEW = "office@cafe.example"
SUPPRESSED = "unsubscribed@cafe.example"
PHONE = "+441314960348"
SECOND_PHONE = "+448081570551"


def stored(key, channel, value, level, suppressed=False):
    return {
        **fixture.CONTACT,
        "id": key,
        "channel": channel,
        "contact_ref": value,
        "eligibility": "unknown",
        "suppressed": suppressed,
        "recommendation": {"recommendation": level},
    }


def candidate(value, level, complete):
    channel = "email" if "@" in value else "phone"
    known = next((row for row in fixture.context()["contacts"] if row["contact_ref"] == value), None)
    source = f"{fixture.website}/contact"
    return {
        "kind": channel,
        "channel": channel,
        "value": value,
        "sources": [{"type": "website", "ref": source}],
        "recorded": bool(known),
        "contact_usable": "invalid" if value == EXISTING else None,
        "eligibility": known["eligibility"] if known else None,
        "suppressed": value == SUPPRESSED,
        "assessment": {
            "recommendation": level if complete else "review",
            "owner": "Audit Cafe",
            "purpose": "business",
            "reason": "门店联系页列出",
            "citations": [{"quote": f"Audit Cafe · {value}", "url": source}],
        },
    }


async def main():
    fixture.CONTACT.update(eligibility="unknown", recommendation={"recommendation": "backup"})
    fixture.extra_contacts.extend(
        [
            stored("email2", "email", BLOCKED, "not_recommended", suppressed=True),
            stored("phone1", "phone", PHONE, "recommended"),
        ]
    )
    errors, writes = [], []
    completed = True

    async def handle(route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(BASE).netloc:
            return await route.abort()
        path = url.path
        if not path.startswith("/api/"):
            return await route.continue_()
        if request.method == "GET":
            if path in {"/api/mobile/devices", "/api/mobile/notifications"}:
                return await route.fulfill(json=[])
            return await fixture.handle(route)
        writes.append((request.method, path))
        if request.method == "POST" and path == f"{LEAD}/contact-review":
            return await route.fulfill(
                json={
                    "notice": "推荐只表示业务相关，联系依据另行核对。",
                    "website": {"url": fixture.website, "pages": [{"url": fixture.website, "ok": True}]},
                    "ai": {
                        "status": "completed" if completed else "ai_unavailable",
                        "reason": "AI 已核对归属和用途" if completed else "AI 暂不可用，候选已保留",
                    },
                    "candidates": [
                        candidate(NEW, "backup", completed),
                        candidate(SECOND_PHONE, "recommended", completed),
                        candidate(EXISTING, "backup", completed),
                        candidate(SUPPRESSED, "recommended", completed),
                        candidate(PHONE, "recommended", completed),
                        candidate("press@cafe.example", "not_recommended", completed),
                    ],
                }
            )
        if request.method == "POST" and path == f"{LEAD}/contacts":
            values = [x["contact_ref"] for x in request.post_data_json["items"]]
            if values == [BLOCKED]:
                return await route.fulfill(json={"created": 0, "skipped": 1})
            if values == [SECOND_PHONE]:
                fixture.extra_contacts.append(stored("phone2", "phone", SECOND_PHONE, "recommended"))
                return await route.fulfill(json={"created": 1, "skipped": 0})
        errors.append(f"未预期的写入 {request.method} {path}")
        return await route.fulfill(status=400, json={"detail": errors[-1]})

    OUT.mkdir(parents=True, exist_ok=True)
    expect.set_options(timeout=12000)
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1650, "height": 1100}, service_workers="block")
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.route("**/*", handle)
        await page.goto(f"{BASE}/leads/{fixture.ID}", timeout=90000)
        contacts = page.locator("#customer-contacts")
        rows = contacts.get_by_role("article")
        await expect(rows).to_have_count(3)
        await expect(rows.first).to_contain_text(PHONE)
        await expect(contacts).to_contain_text("已记录邮箱 2 项")
        await expect(contacts.get_by_role("link", name=EXISTING, exact=True)).to_be_visible()
        stopped = rows.filter(has_text=BLOCKED)
        await expect(stopped).to_contain_text("已拒收")
        await expect(stopped.get_by_role("link", name=BLOCKED)).to_have_count(0)
        await expect(stopped.get_by_role("button", name="准备触达")).to_be_disabled()
        await contacts.get_by_role("button", name="仅看推荐", exact=True).click()
        await expect(rows).to_have_count(1)
        await expect(contacts).to_contain_text("邮箱 0/2 项")
        await contacts.get_by_role("button", name="查看全部（3）", exact=True).click()
        await expect(rows).to_have_count(3)
        await contacts.screenshot(path=OUT / "contact-ranking-stored.png", animations="disabled")

        search = contacts.get_by_role("button", name="查找联系方式", exact=True)
        await search.click()
        modal = page.get_by_role("dialog", name="联系方式 · AI 推荐")
        candidates = modal.locator("tr.ant-table-row")

        def checkbox(value):
            return candidates.filter(has_text=value).get_by_role("checkbox")

        await expect(candidates).to_have_count(6)
        await expect(modal).to_contain_text("其中邮箱 4 项")
        await expect(candidates.first).to_contain_text(SECOND_PHONE)
        await expect(checkbox(SECOND_PHONE)).to_be_checked()
        for address in (NEW, "press@cafe.example"):
            await expect(checkbox(address)).to_be_enabled()
            await expect(checkbox(address)).not_to_be_checked()
        for value in (EXISTING, PHONE, SUPPRESSED):
            await expect(checkbox(value)).to_be_disabled()
            await expect(checkbox(value)).not_to_be_checked()
        await expect(candidates.filter(has_text=SUPPRESSED).get_by_text("已拒收", exact=True)).to_be_visible()
        await expect(candidates.filter(has_text=EXISTING).get_by_text("已标记无效", exact=True)).to_be_visible()
        for address in (SUPPRESSED, EXISTING):
            await expect(candidates.filter(has_text=address).locator("a[href^='mailto:']")).to_have_count(0)
        await expect(modal.get_by_role("button", name="记录所选 1 项")).to_be_enabled()
        await candidates.first.locator(".ant-table-row-expand-icon").click()
        await expect(modal.get_by_text(f"Audit Cafe · {SECOND_PHONE}", exact=True)).to_be_visible()
        await modal.screenshot(path=OUT / "d65-contact-ranking.png", animations="disabled")

        # 人工选择备选邮箱，再切换到仅推荐。提交时不能悄悄包含隐藏的选择。
        await checkbox(NEW).check()
        await expect(modal.get_by_role("button", name="记录所选 2 项")).to_be_enabled()
        await modal.get_by_role("button", name="仅看推荐", exact=True).click()
        await expect(candidates).to_have_count(3)
        await expect(modal).to_contain_text("当前显示邮箱 1/4 项")
        await expect(checkbox(NEW)).to_have_count(0)
        await modal.get_by_role("button", name="查看全部候选（6）", exact=True).click()
        await expect(checkbox(NEW)).to_be_checked()
        await modal.get_by_role("button", name="仅看推荐", exact=True).click()
        await modal.get_by_role("button", name="记录所选 1 项", exact=True).click()
        await expect(page.get_by_text("已记录 1 项", exact=True)).to_be_visible()
        await expect(modal).not_to_be_visible()
        await expect(rows).to_have_count(4)

        await contacts.get_by_role("button", name="手动添加", exact=True).click()
        manual = page.get_by_role("dialog", name="手动添加联系方式")
        await manual.get_by_placeholder("hello@example.com").fill(BLOCKED)
        await manual.get_by_placeholder("例如官网联系页 URL、客户提供或名片").fill("官网")
        await manual.get_by_role("button", name="保存联系方式", exact=True).click()
        await expect(manual.get_by_text("未新增联系方式，请核对是否已记录或已拒收", exact=True)).to_be_visible()
        await manual.locator(".ant-modal-close").click()
        await expect(manual).not_to_be_visible()
        await expect(rows).to_have_count(4)

        completed = False
        await search.click()
        await expect(modal.get_by_text("AI 暂不可用，候选已保留", exact=True)).to_be_visible()
        await expect(candidates).to_have_count(6)
        await expect(checkbox(NEW)).to_be_enabled()
        await expect(modal.get_by_role("button", name="仅看推荐")).to_have_count(0)
        await expect(modal.get_by_role("button", name="记录所选 0 项")).to_be_disabled()
        await checkbox(NEW).check()
        await expect(modal.get_by_role("button", name="记录所选 1 项")).to_be_enabled()

        fixture.role = "viewer"
        await page.reload()
        await expect(search).to_be_disabled()
        await expect(rows).to_have_count(4)
        assert writes == [
            ("POST", f"{LEAD}/{path}") for path in ("contact-review", "contacts", "contacts", "contact-review")
        ]
        assert not errors and not fixture.errors and not fixture.writes, (errors, fixture.errors, fixture.writes)
        await browser.close()
    print("联系方式回归通过。全部邮箱可见、仅推荐筛选、已记录与拒收、选中项、AI 不可用和只读权限均已验证。")


if __name__ == "__main__":
    asyncio.run(main())
