"""全模拟渠道核对和准备待办回归。只允许待办切换与继续草稿，不提交准入、创建任务或发送。"""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import verify_detail_workspace_ui as fixture
from app.modules.sales.channel_conditions import REQUIREMENTS, public
from app.modules.sales.models import Channel, Eligibility
from playwright.async_api import async_playwright, expect

BASE = os.environ.get("BEACON_UI_URL", "http://localhost:3000")
OUT = Path("data/devchecks")
CONTACT_REFS = {
    "email": "hello@cafe.example",
    "phone": "+442079460123",
    "whatsapp": "+447700900456",
    "contact_form": "https://shop.example/contact",
    "post": "1 Test Road, AB1 1AA",
    "facebook": "https://www.facebook.com/mockshop",
    "instagram": "https://www.instagram.com/mockshop",
    "tiktok": "https://www.tiktok.com/@mockshop",
    "linkedin": "https://www.linkedin.com/company/mockshop",
    "other_social": "https://x.com/mockshop",
}


async def check_conditions(page, channel):
    card = page.get_by_role("article").filter(has_text=CONTACT_REFS[channel])
    await card.get_by_role("button", name="核验与设置", exact=True).click()
    await page.get_by_role("button", name="联系条件", exact=True).filter(visible=True).click()
    modal = page.get_by_role("dialog", name="核对本次业务联系条件")
    await expect(modal).to_contain_text(CONTACT_REFS[channel])
    for item in REQUIREMENTS[channel]:
        await expect(modal.get_by_text(item["label"], exact=True)).to_be_visible()
    await modal.get_by_text("待补充依据", exact=True).click()
    await page.locator(".ant-select-item-option:visible").get_by_text("依据已核对", exact=True).click()
    checkbox = modal.get_by_role("checkbox", name="我已核对上述真实依据及适用范围")
    await expect(checkbox).not_to_be_checked()
    await expect(modal.get_by_role("button", name="保存核对结果", exact=True)).to_be_disabled()
    if channel == "phone":
        await page.screenshot(path=OUT / "channel-phone-conditions.png", animations="disabled")
        source = modal.get_by_role("textbox", name="证据来源／记录编号")
        await source.first.fill("TPS-MOCK")
        await modal.get_by_role("radio", name="客户明确要求回电").check()
        await expect(modal.get_by_text("客户请求及本次回复范围", exact=True)).to_be_visible()
        await expect(source).to_have_count(1)
        await expect(source).to_be_empty()
        await source.fill("CALLBACK-MOCK")
        await modal.get_by_role("radio", name="主动营销电话").check()
        await expect(source.first).to_have_value("TPS-MOCK")
        await expect(source.last).to_be_empty()
        await expect(modal.get_by_text("待补充依据", exact=True)).to_be_visible()
        await modal.get_by_role("button", name="Close", exact=True).click()
        await page.get_by_role("button", name="继续填写", exact=True).click()
        await expect(source.first).to_have_value("TPS-MOCK")
    await modal.get_by_role("button", name="Close", exact=True).click()
    await page.get_by_role("button", name="放弃修改", exact=True).click()
    await expect(modal).not_to_be_visible()
    # 弹窗关闭后，上一张卡片的浮层可能仍然可见。先收起再点下一张。
    await card.click(position={"x": 6, "y": 8})
    await expect(page.locator(".ant-popover:visible")).to_have_count(0)


async def main():
    fixture.created_draft = True
    fixture.chosen_contact = "email1"
    fixture.CONTACT.update(eligibility="unknown")
    fixture.state = "preparing"
    for channel in REQUIREMENTS:
        if channel != "email":
            fixture.extra_contacts.append(
                {**fixture.CONTACT, "id": channel + "1", "channel": channel, "contact_ref": CONTACT_REFS[channel]}
            )
    contacts = {c["id"]: c for c in fixture.context()["contacts"]}
    queued = False
    changes, errors, reviewed = [], [], []
    original = fixture.draft

    def draft():
        return {**original(), "queued": queued}

    fixture.draft = draft

    async def handle(route):
        nonlocal queued
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != urlsplit(BASE).netloc:
            return await route.abort()
        path, method = url.path, req.method
        if not path.startswith("/api/"):
            return await route.continue_()
        if path == "/api/communication/drafts/draft1" and method == "PATCH":
            body = req.post_data_json
            assert set(body) == {"queued"}
            queued = body["queued"]
            changes.append(queued)
            value = draft()
        elif path == "/api/communication/prepare" and method == "POST":
            body = req.post_data_json
            assert queued and body["purpose"] == "message" and body["eligibility_id"] == "email1"
            value = {"items": [{"lead_id": fixture.ID, "draft": {**draft(), "purpose": "message"}}]}
        elif method != "GET":
            errors.append(f"未预期的写入 {method} {path}")
            return await route.fulfill(status=400, json={"detail": errors[-1]})
        elif path.endswith("/conditions"):
            channel = contacts[path.split("/")[-2]]["channel"]
            reviewed.append(channel)
            value = public(SimpleNamespace(channel=Channel(channel), eligibility=Eligibility.unknown, conditions=None))
        elif path in {"/api/batches", "/api/mobile/devices", "/api/mobile/notifications"}:
            value = []
        elif path == "/api/communication/overview":
            items = [{**fixture.lead(), "progress": {"status": "preparing", "draft_id": "draft1"}}] if queued else []
            value = {"items": items, "total": len(items)}
        elif path == "/api/communication/revision":
            value = {"revision": "mock"}
        elif path == f"/api/communication/conversations/{fixture.ID}":
            value = {"items": [{**c, "messages": [], "unread": 0, "archived": False} for c in contacts.values()]}
        else:
            return await fixture.handle(route)
        await route.fulfill(json=value)

    OUT.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1500, "height": 1100})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(7000)
        await page.route("**/*", handle)
        await page.goto(f"{BASE}/leads/{fixture.ID}")
        await expect(page.get_by_role("textbox", name="文案内容")).to_be_empty()
        await page.get_by_role("button", name="稍后处理", exact=True).click()
        remove = page.get_by_role("button", name="移出准备待办", exact=True)
        await expect(remove).to_be_visible()
        assert changes == [True] and fixture.piece is None
        for channel in REQUIREMENTS:
            await check_conditions(page, channel)
        assert set(reviewed) == set(REQUIREMENTS)
        await page.get_by_role("link", name="查看待办", exact=True).click()
        await expect(page.locator(".customer-list")).to_contain_text(fixture.lead()["name"])
        await page.get_by_role("button", name="写消息／继续草稿", exact=True).click()
        await expect(remove).to_be_visible()
        await page.screenshot(path=OUT / "channel-preparation-todo.png", animations="disabled")
        await remove.click()
        await expect(page.get_by_role("button", name="稍后处理", exact=True)).to_be_visible()
        assert changes == [True, False] and not queued
        assert not errors and not fixture.errors, (errors, fixture.errors)
        await browser.close()
    print(f"PASS: {len(REQUIREMENTS)} channel forms, unconfirmed approval blocked, todo add/resume/remove, no sending")


asyncio.run(main())
