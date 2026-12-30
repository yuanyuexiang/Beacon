"""All API responses mocked. Never authorizes a real message."""

import asyncio
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import verify_detail_workspace_ui as f
from playwright.async_api import async_playwright, expect


async def main():
    f.created_draft = True
    f.chosen_contact = "email1"
    f.CONTACT.update(eligibility="allowed")
    f.state = "preparing"
    f.piece = {
        "id": "message1",
        "version": 1,
        "body_text": "Hello, could you share your menu?\nAlice\nPlease let us know to opt out.",
        "subject": "Menu enquiry",
        "approved": False,
        "mode": "menu_inquiry",
    }
    f.selected_content = "message1"
    original = f.draft
    mobile = False
    protocol = 4
    mailbox = {"address": "alice@example.org", "revision": "r1"}
    f.draft = lambda: {**original(), "execution_mode": "mobile" if mobile else "gmail"}
    actions = []
    issues = []
    errors = []

    async def handle(route):
        nonlocal issues
        path = urlsplit(route.request.url).path
        body = route.request.post_data_json if route.request.post_data else {}
        if path == "/api/mobile/devices":
            value = (
                [
                    {
                        "id": "mine",
                        "status": "ready",
                        "label": "My phone",
                        "online": True,
                        "capabilities": {
                            "protocol": protocol,
                            "installed": ["gmail"],
                            "accessibility": True,
                        },
                        "gmail": mailbox,
                    },
                ]
                if mobile
                else []
            )
            if mobile and (protocol == 5 or mailbox):
                value.insert(
                    0,
                    {
                        "id": "other",
                        "status": "ready",
                        "label": "Other",
                        "online": True,
                        "capabilities": {"protocol": 3, "installed": ["whatsapp"]},
                    },
                )
        elif path == "/api/communication/prepare":
            assert body["execution_mode"] == "mobile" and body["channel"] == "email"
            actions.append("prepare-mobile")
            await f.handle(route)
            return
        elif path == "/api/mobile/tasks/task1":
            assert mobile
            value = {
                "id": "job",
                "status": "unknown",
                "verified_sender": "verified@example.org",
                "snapshot": {
                    "channel": "gmail",
                    "sender": "Gmail 当前登录账号",
                    "action": "send_email",
                    "target": "hello@cafe.example",
                    "subject": f.piece["subject"],
                    "body": f.piece["body_text"],
                },
            }
        elif path.endswith("/auto-admission"):
            actions.append("research")
            issues = []
            value = {}
        elif path.endswith("/message") and route.request.method == "PUT":
            f.piece = {
                **f.piece,
                "body_text": body["body_text"],
                "subject": body["subject"],
            }
            value = f.draft()
            actions.append("save")
        elif path.endswith("/draft1/preview"):
            value = {
                "issues": issues,
                "preview_hash": "a" * 64,
                "payload": {
                    "to": "hello@cafe.example",
                    "from": "alice@example.org",
                    "subject": f.piece["subject"],
                    "body": f.piece["body_text"],
                    "mode": "gmail",
                },
            }
            if mobile:
                assert body == {"device_id": "mine", "action": "send_email"}
                sender = mailbox["address"] if mailbox else "Gmail 当前登录账号"
                value["payload"].update(
                    mode="mobile",
                    mobile_context={
                        "device_id": "mine",
                        "device_label": "My phone",
                        "payload": {
                            "sender": sender,
                            **({"binding_revision": mailbox["revision"]} if mailbox else {}),
                            **({"sender_mode": "current_app"} if protocol >= 5 else {}),
                            "action": "send_email",
                        },
                    },
                )
                value["payload"]["from"] = sender
            actions.append("preview")
        elif path.endswith("/draft1/confirm"):
            assert body["confirmed"] and body["preview_hash"] == "a" * 64
            value = {
                "task_id": "task1",
                "status": "ready",
                "message": "已提交发送，请在沟通记录查看结果",
            }
            if mobile:
                assert body["device_id"] == "mine" and body["action"] == "send_email"
                value.update(status="mobile_queued", message="已交给本人手机 Gmail")
            actions.append("confirm")
        else:
            await f.handle(route)
            return
        await route.fulfill(content_type="application/json", body=json.dumps(value))

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1500, "height": 1050})
        page.set_default_navigation_timeout(90000)
        expect.set_options(timeout=15000)
        page.on("pageerror", lambda e: (errors.append(str(e)), print("PAGE ERROR:", e)))
        await page.route("**/api/**", handle)
        await page.goto(
            f"{os.environ.get('BEACON_UI_URL', 'http://localhost:3000')}/leads/{f.ID}"
        )
        await expect(
            page.get_by_role("button", name=re.compile("预览邮件$"))
        ).to_be_visible()
        for label in [
            "保存并检查草稿",
            "重新核验准入",
            "重新检查创建条件",
            "确认消息内容",
        ]:
            await expect(
                page.get_by_role("button", name=label, exact=True)
            ).to_have_count(0)
        await page.get_by_label("邮件主题", exact=True).fill("New menu enquiry")
        await expect(page.get_by_text("草稿已保存", exact=True)).to_be_visible()
        assert "save" in actions
        Path("data/devchecks").mkdir(parents=True, exist_ok=True)
        await page.screenshot(path="data/devchecks/simple-send-editor.png")
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.get_by_label("邮件主题", exact=True).scroll_into_view_if_needed()
        await page.screenshot(path="data/devchecks/simple-send-mobile.png")
        await page.set_viewport_size({"width": 1500, "height": 1050})
        await page.get_by_role("button", name=re.compile("预览邮件$")).click()
        dialog = page.get_by_role("dialog", name="确认发送", exact=True)
        await expect(dialog).to_be_visible()
        await expect(
            dialog.get_by_role("button", name="确认发送", exact=True)
        ).to_be_disabled()
        assert "confirm" not in actions
        Path("data/devchecks").mkdir(parents=True, exist_ok=True)
        await page.wait_for_timeout(350)
        await page.screenshot(path="data/devchecks/simple-send-preview.png")
        await dialog.get_by_role("button", name="Close").click()
        assert "confirm" not in actions
        issues = ["尚缺职务邮箱说明；缺少公司订户证据"]
        await page.get_by_role("button", name=re.compile("预览邮件$")).click()
        await expect(
            page.get_by_role("button", name="补充确认", exact=True)
        ).to_be_visible()
        await expect(
            page.get_by_text("尚缺职务邮箱说明；缺少公司订户证据", exact=True)
        ).not_to_be_visible()
        await page.screenshot(path="data/devchecks/simple-send-blocker.png")
        issues = ["缺少该联系方式属于目标门店的原文证据"]
        await page.get_by_role("button", name=re.compile("预览邮件$")).click()
        await expect(
            page.get_by_role("button", name="AI 补查联系方式", exact=True)
        ).to_be_visible()
        await page.get_by_role("button", name="AI 补查联系方式", exact=True).click()
        await expect(dialog).to_be_visible()
        assert actions.count("research") == 1
        await dialog.get_by_role("button", name="Close").click()
        issues = []
        await expect(
            page.get_by_role("button", name=re.compile("预览邮件$"))
        ).to_be_visible()
        await page.get_by_role("button", name=re.compile("预览邮件$")).click()
        await dialog.get_by_role("checkbox").check()
        await dialog.get_by_role("button", name="确认发送", exact=True).click()
        await expect(
            page.get_by_text("已提交发送，请在沟通记录查看结果", exact=True)
        ).to_be_visible()
        assert actions.count("confirm") == 1
        mobile = True
        actions.clear()
        await page.reload()
        await expect(
            page.get_by_text("手机 Gmail · alice@example.org · My phone", exact=True)
        ).to_be_visible()
        await page.get_by_role("button", name="预览手机 Gmail", exact=True).click()
        mail = page.get_by_role("dialog", name="确认手机 Gmail 邮件", exact=True)
        for label in [
            "alice@example.org",
            "My phone",
            "hello@cafe.example",
            "New menu enquiry",
            "Hello, could",
        ]:
            await expect(mail).to_contain_text(label)
        submit = mail.get_by_role("button", name="确认并交给手机 Gmail", exact=True)
        await expect(submit).to_be_disabled()
        await expect(mail).to_be_visible()
        await mail.get_by_role("button", name="Close").click()
        await expect(page.get_by_role("radio", name="Gmail 接口")).to_be_disabled()
        mailbox = None
        await page.reload()
        await expect(page.get_by_text("请升级手机助手以使用 Gmail 当前登录账号", exact=False)).to_be_visible()
        await expect(page.get_by_role("button", name="预览手机 Gmail", exact=True)).to_be_disabled()
        assert actions == ["preview"]
        protocol = 5
        f.created_draft = False
        await page.reload()
        await page.locator("#customer-contacts").get_by_role("button", name="准备触达", exact=True).click()
        await expect(page.get_by_text("使用 Gmail 当前登录账号，发送前自动核对发件地址。", exact=True)).to_be_visible()
        await expect(page.get_by_text("Gmail 发件邮箱", exact=False)).to_have_count(0)
        await page.get_by_role("button", name="预览手机 Gmail", exact=True).click()
        await expect(mail).to_contain_text("发件账号：Gmail 当前登录账号")
        await expect(mail).to_contain_text("首次执行时会自动核对并记住发件地址")
        await expect(mail).to_contain_text("hello@cafe.example")
        await expect(mail).to_contain_text("New menu enquiry")
        await expect(mail).not_to_contain_text("alice@example.org")
        await expect(submit).to_be_disabled()
        await page.wait_for_timeout(450)
        await page.screenshot(path="data/devchecks/mobile-gmail-preview.png")
        assert actions == ["preview", "prepare-mobile", "preview"]
        await mail.get_by_role("checkbox").check()
        await submit.click()
        await expect(
            page.get_by_text("已交给本人手机 Gmail", exact=True)
        ).to_be_visible()
        assert actions.count("confirm") == 1
        await page.get_by_role("button", name="手机执行／查看结果", exact=True).click()
        await expect(page.get_by_text("发件人：verified@example.org", exact=True)).to_be_visible()
        await expect(page.get_by_text("请核对本人 Gmail 已发送和发件箱", exact=False)).to_be_visible()
        assert not errors, errors
        await browser.close()
    print(
        "PASS: autosave, explicit legacy API, protocol 4 compatibility, current Gmail account, "
        "explicit preview confirmation and verified sender; mocked only"
    )


asyncio.run(main())
