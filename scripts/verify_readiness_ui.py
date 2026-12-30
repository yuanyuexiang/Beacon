"""线索详情页用历史联系方式准备消息。全模拟 API，不连接手机或发送。"""

import asyncio
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import verify_detail_workspace_ui as fixture
from playwright.async_api import async_playwright, expect

BASE = os.environ.get("BEACON_UI_URL", "http://localhost:3000").rstrip("/")
OUT = Path("data/devchecks")
NUMBER = "+447700900456"
EMAIL = "manual@example.org"
TARGETS = {
    "whatsapp": NUMBER,
    "facebook": "https://www.facebook.com/mockshop",
    "instagram": "https://www.instagram.com/mockshop",
}
DRAFT = "/api/communication/drafts/draft1"
DEVICE = {"device_id": "mine", "action": "direct_message"}


def historical_contact(channel, ref, **overrides):
    return {
        "id": channel + "1",
        "channel": channel,
        "contact_ref": ref,
        "contact_source": "官网",
        "contact_usable": "unknown",
        "eligibility": "unknown",
        "suppressed": False,
        "review_due_at": "2025-01-01T00:00:00Z",
        "auto_admission": {"status": "unknown", "method": "ai_rules", "needs_refresh": True},
        "contact_conditions": {"status": "unknown", "missing": ["尚未记录本渠道的联系依据"]},
        **overrides,
    }


async def main():
    fixture.CONTACT = historical_contact("phone", NUMBER)
    fixture.extra_contacts = [
        historical_contact("facebook", TARGETS["facebook"]),
        historical_contact("instagram", TARGETS["instagram"]),
        historical_contact("phone", "+447700900001", id="optout", suppressed=True),
        historical_contact("whatsapp", "+447700900002", id="blocked", eligibility="blocked"),
        historical_contact("phone", "+447700900003", id="invalid", contact_usable="invalid"),
    ]
    errors, events = [], []
    channel = ""
    original = fixture.draft

    def draft():
        return {**original(), "channel": channel, "execution_mode": "mobile"}

    fixture.draft = draft

    async def handle(route):
        nonlocal channel
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != urlsplit(BASE).netloc:
            return await route.abort()
        path, method = url.path, req.method
        if not path.startswith("/api/"):
            return await route.continue_()
        body = req.post_data_json if req.post_data else {}
        if path == "/api/mobile/devices" and method == "GET":
            value = [
                {
                    "id": "mine",
                    "status": "ready",
                    "label": "测试手机",
                    "online": True,
                    "capabilities": {"protocol": 5, "installed": list(TARGETS), "accessibility": True},
                }
            ]
        elif path == f"/api/leads/{fixture.ID}/contacts" and method == "POST":
            assert body == {"items": [{"channel": "email", "contact_ref": EMAIL, "contact_source": None}]}
            fixture.extra_contacts.append(historical_contact("email", EMAIL, contact_source=None))
            value = {"created": 1}
            events.append("add")
        elif path == f"/api/leads/{fixture.ID}/eligibility/phone1/whatsapp" and method == "POST":
            assert body == {"contact_ref": NUMBER}
            value = historical_contact("whatsapp", NUMBER)
            fixture.extra_contacts.append(value)
            events.append("convert")
        elif path == "/api/communication/prepare" and method == "POST":
            channel = body["channel"]
            assert body["execution_mode"] == "mobile" and body["eligibility_id"] == channel + "1"
            fixture.chosen_contact = body["eligibility_id"]
            fixture.piece = fixture.selected_content = None
            value = {"items": [{"lead_id": fixture.ID, "name": fixture.lead()["name"], "draft": draft()}]}
            events.append("prepare")
        elif path == DRAFT + "/message" and method == "PUT":
            assert body["content_id"] is None and body["body_text"] == f"Could you share a menu? ({channel})"
            fixture.piece = {
                "id": "message1",
                "version": 1,
                "approved": False,
                "subject": "",
                "body_text": body["body_text"],
                "mode": "menu_inquiry",
            }
            fixture.selected_content = fixture.piece["id"]
            value = draft()
            events.append("save")
        elif path == DRAFT + "/preview" and method == "POST":
            assert body == DEVICE
            value = {
                "issues": [],
                "preview_hash": "a" * 64,
                "payload": {
                    "mode": "mobile",
                    "to": TARGETS[channel],
                    "body": fixture.piece["body_text"],
                    "subject": "",
                    "mobile_context": {
                        "device_id": "mine",
                        "device_label": "测试手机",
                        "payload": {"sender": "测试账号", "action": "direct_message"},
                    },
                },
            }
            events.append("preview")
        elif path == DRAFT + "/confirm" and method == "POST":
            assert body == {**DEVICE, "confirmed": True, "preview_hash": "a" * 64}
            value = {"task_id": "task1", "status": "mobile_queued", "message": "模拟任务已创建"}
            events.append("confirm")
        elif method == "GET":
            return await fixture.handle(route)
        else:
            errors.append(f"未预期的请求 {method} {path}")
            return await route.fulfill(status=400, json={"detail": errors[-1]})
        await route.fulfill(json=value)

    OUT.mkdir(parents=True, exist_ok=True)
    expect.set_options(timeout=15000)
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1500, "height": 1100}, service_workers="block")
        page.set_default_navigation_timeout(90000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.route("**/*", handle)
        cards = page.locator("#customer-contacts").get_by_role("article")
        editor = page.locator("#sales-composer")
        await page.goto(f"{BASE}/leads/{fixture.ID}")
        await page.get_by_role("button", name="手动添加", exact=True).click()
        form = page.get_by_role("dialog", name="手动添加联系方式")
        await form.get_by_placeholder("hello@example.com").fill(EMAIL)
        await form.get_by_role("button", name="保存联系方式").click()
        await expect(cards.filter(has_text=EMAIL).get_by_role("button", name="准备触达")).to_be_enabled()
        assert events == ["add"], events
        for platform, target in TARGETS.items():
            events.clear()
            await page.goto(f"{BASE}/leads/{fixture.ID}")
            if platform == "whatsapp":
                phone = cards.filter(has_text=NUMBER)
                await expect(phone.get_by_role("button", name="通过 WhatsApp 联系")).to_be_enabled()
                for ref in ["+447700900001", "+447700900002", "+447700900003"]:
                    row = cards.filter(has_text=ref)
                    await expect(row.get_by_role("button", name="准备触达")).to_be_disabled()
                    if ref != "+447700900002":
                        await expect(row.get_by_role("button", name="通过 WhatsApp 联系")).to_be_disabled()
                await phone.get_by_role("button", name="通过 WhatsApp 联系").click()
                await expect(page.get_by_label("WhatsApp 完整号码")).to_have_value(NUMBER)
                await page.get_by_role("button", name="确认号码并准备消息").click()
            else:
                await cards.filter(has_text=target).get_by_role("button", name="准备触达").click()
            preview = editor.get_by_role("button", name="预览手机触达")
            await expect(preview).to_be_enabled()
            await expect(editor).to_contain_text("测试手机")
            await expect(page.locator("#customer-contacts")).not_to_contain_text("待补联系依据")
            await expect(editor).not_to_contain_text(re.compile("联系依据|补充确认|准入|重新核验"))
            message = editor.get_by_role("textbox", name="文案内容", exact=True)
            await expect(message).to_be_empty()
            await message.fill(f"Could you share a menu? ({platform})")
            await expect(editor).to_contain_text("草稿已保存")
            if platform == "whatsapp":
                await preview.scroll_into_view_if_needed()
                await page.screenshot(
                    path=OUT / "outreach-ready.png", animations="disabled", style="nextjs-portal { display: none }"
                )
            await preview.click()
            dialog = page.get_by_role("dialog", name="确认手机触达")
            await expect(dialog).to_contain_text(target)
            await expect(dialog).to_contain_text(f"Could you share a menu? ({platform})")
            confirm = dialog.get_by_role("button", name="确认并交给手机", exact=True)
            await expect(confirm).to_be_disabled()
            expected = (["convert"] if platform == "whatsapp" else []) + ["prepare", "save", "preview"]
            assert events == expected, events
            await dialog.get_by_role("checkbox").check()
            await expect(confirm).to_be_enabled()
            if platform == "whatsapp":
                await dialog.screenshot(path=OUT / "outreach-whatsapp-preview.png", animations="disabled")
            await confirm.click()
            await expect(editor).to_contain_text("模拟任务已创建")
            assert events == [*expected, "confirm"], events
        assert not errors and not fixture.errors, (errors, fixture.errors)
        await browser.close()
    print("详情页通过，电话转 WhatsApp、Facebook、Instagram 均可直接预览并模拟确认。拒收、禁联与无效号码保持禁用。")


if __name__ == "__main__":
    asyncio.run(main())
