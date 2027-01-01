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
    f.CONTACT.update(
        eligibility="unknown",
        review_due_at="2025-01-01T00:00:00Z",
        auto_admission={"method": "ai_rules", "status": "unknown", "needs_refresh": True},
        contact_conditions={"status": "unknown", "missing": ["尚未记录本渠道的联系依据"]},
    )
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
    gmail_supported = True
    thunderbird_installed = False
    removed = False
    mail_engines = {
        8: {"engine": "thunderbird-app-v1", "sender_mode": "current_app", "protocol": 8, "channel": "thunderbird"},
        6: {"engine": "gmail-compose-v3", "sender_mode": "manual_confirm", "protocol": 6},
        7: {"engine": "gmail-app-v4", "sender_mode": "current_app", "protocol": 7},
    }
    current_job = {
        "status": "unknown",
        "reason_code": None,
        "hold": {"status": "unknown", "wait_seconds": 75, "gmail_review_required": True},
    }
    mailbox = {"address": "alice@example.org", "revision": "r1"}
    f.draft = lambda: {**original(), "execution_mode": "mobile" if mobile else "gmail"}
    base = os.environ.get("BEACON_UI_URL", "http://localhost:3000").rstrip("/")
    actions = []
    issues = []
    errors = []

    async def handle(route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(base).netloc:
            return await route.abort()
        path = url.path
        if not path.startswith("/api/"):
            return await route.continue_()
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
                            **({} if gmail_supported else {"gmail_auto_send": False}),
                            "installed": ["thunderbird"] if thunderbird_installed else ["gmail"],
                            "accessibility": True,
                        },
                        "gmail": mailbox,
                    },
                ]
                if mobile
                else []
            )
            if protocol == 7:
                # An older draft still needs review but no longer blocks new messages on the upgraded device.
                value[0]["reviews"] = [
                    {
                        "id": "legacy-job",
                        "task_id": "legacy-mail",
                        "channel": "gmail",
                        "engine": "gmail-compose-v3",
                        "status": "unknown",
                        "wait_seconds": 0,
                        "reason_code": "gmail_draft_opened",
                    }
                ]
            if mobile and (protocol == 5 or mailbox):
                value.insert(
                    0,
                    {
                        "id": "other",
                        "status": "ready",
                        "label": "Other",
                        "online": True,
                        "capabilities": {"protocol": 7, "installed": ["gmail"]}
                        if protocol == 8
                        else {"protocol": 3, "installed": ["whatsapp"]},
                    },
                )
            if removed:
                value = [phone for phone in value if phone["id"] != "mine"]
        elif path == "/api/communication/prepare":
            assert body["execution_mode"] == "mobile" and body["channel"] == "email"
            actions.append("prepare-mobile")
            await f.handle(route)
            return
        elif path in {"/api/mobile/tasks/task1", "/api/mobile/tasks/task1/resolve"}:
            assert mobile
            if path.endswith("/resolve"):
                assert protocol == 6 and current_job["reason_code"] == "gmail_draft_opened"
                assert body == {"sent": True, "reason": "已在发件账号的已发送中核实"}
                current_job.update(status="sent", hold=None)
                actions.append("resolve")
            value = {
                "id": "job",
                "device_id": "mine",
                **(current_job if protocol >= 6 else {"status": "unknown"}),
                "verified_sender": None if protocol >= 6 else "verified@example.org",
                "snapshot": {
                    "channel": "gmail",
                    **mail_engines.get(protocol, {}),
                    "lead_name": "Test Cafe",
                    "sender": "Thunderbird 当前账号" if protocol == 8 else "Gmail 当前登录账号",
                    "action": "send_email",
                    "target": "hello@cafe.example",
                    "subject": f.piece["subject"],
                    "body": f.piece["body_text"],
                },
            }
        elif path.endswith(("/auto-admission", "/conditions")):
            errors.append(f"不应自动核验 {path}")
            return await route.fulfill(status=400, json={"detail": errors[-1]})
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
                sender = mailbox["address"] if mailbox and protocol < 6 else "Gmail 当前登录账号"
                if protocol == 8:
                    sender = "Thunderbird 当前账号"
                value["payload"].update(
                    mode="mobile",
                    mobile_context={
                        "device_id": "mine",
                        "device_label": "My phone",
                        "payload": {
                            "sender": sender,
                            **({"binding_revision": mailbox["revision"]} if mailbox and protocol < 6 else {}),
                            **({"sender_mode": "current_app"} if protocol == 5 else {}),
                            **mail_engines.get(protocol, {}),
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
                value.update(
                    status="mobile_queued",
                    message={
                        6: "请在手机 Gmail 手动发送",
                        7: "已加入手机队列，等待手机 Gmail 自动发送。请在本门店查看执行结果。",
                        8: "已加入手机队列，等待 Thunderbird 执行。",
                    }.get(protocol, "已交给本人手机 Gmail"),
                )
            actions.append("confirm")
        else:
            await f.handle(route)
            return
        await route.fulfill(content_type="application/json", body=json.dumps(value))

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1500, "height": 1050}, service_workers="block")
        page.set_default_navigation_timeout(90000)
        expect.set_options(timeout=15000)
        page.on("pageerror", lambda e: (errors.append(str(e)), print("PAGE ERROR:", e)))
        await page.route("**/*", handle)
        await page.goto(f"{base}/leads/{f.ID}")
        await expect(page.get_by_role("button", name=re.compile("预览邮件$"))).to_be_visible()
        for label in [
            "保存并检查草稿",
            "重新核验准入",
            "重新检查创建条件",
            "确认消息内容",
        ]:
            await expect(page.get_by_role("button", name=label, exact=True)).to_have_count(0)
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
        await expect(dialog.get_by_role("button", name="确认发送", exact=True)).to_be_disabled()
        assert "confirm" not in actions
        Path("data/devchecks").mkdir(parents=True, exist_ok=True)
        await page.wait_for_timeout(350)
        await page.screenshot(path="data/devchecks/simple-send-preview.png")
        await dialog.get_by_role("button", name="Close").click()
        assert "confirm" not in actions
        # 预览时客户刚拒收，不能继续确认或靠补充依据解除。
        issues = ["客户或联系方式已被抑制，不能触达"]
        await page.get_by_role("button", name=re.compile("预览邮件$")).click()
        await expect(page.get_by_text("该客户已停止接收联系，不能发送", exact=True)).to_be_visible()
        await expect(dialog).not_to_be_visible()
        await expect(page.get_by_role("button", name="补充确认", exact=True)).to_have_count(0)
        await expect(page.get_by_role("button", name="AI 补查联系方式", exact=True)).to_have_count(0)
        assert "confirm" not in actions
        await page.screenshot(path="data/devchecks/simple-send-blocker.png")
        issues = []
        await expect(page.get_by_role("button", name=re.compile("预览邮件$"))).to_be_visible()
        await page.get_by_role("button", name=re.compile("预览邮件$")).click()
        await dialog.get_by_role("checkbox").check()
        await dialog.get_by_role("button", name="确认发送", exact=True).click()
        await expect(page.get_by_text("已提交发送，请在沟通记录查看结果", exact=True)).to_be_visible()
        assert actions.count("confirm") == 1
        mobile = True
        actions.clear()
        await page.reload()
        await expect(page.get_by_text("手机 Gmail · alice@example.org · My phone", exact=True)).to_be_visible()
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
        await expect(page.get_by_text("已交给本人手机 Gmail", exact=True)).to_be_visible()
        assert actions.count("confirm") == 1
        await page.get_by_role("button", name="手机执行／查看结果", exact=True).click()
        await expect(page.get_by_text("发件人：verified@example.org", exact=True)).to_be_visible()
        await expect(page.get_by_text("请核对本人 Gmail 已发送和发件箱", exact=False)).to_be_visible()
        protocol = 6
        f.created_draft = True
        actions.clear()
        await page.reload()
        await expect(page.get_by_text("手机助手会打开 Gmail 并预填邮件", exact=False)).to_be_visible()
        await page.get_by_role("button", name="预览手机 Gmail", exact=True).click()
        await expect(mail).to_contain_text("请在手机 Gmail 中手动发送")
        await expect(mail).to_contain_text("发件账号：以手机 Gmail 写信页为准")
        await expect(mail).to_contain_text("请在 Gmail 核对发件账号、收件人、主题和正文")
        await expect(mail).not_to_contain_text("自动核对")
        submit = mail.get_by_role("button", name="交给手机预填", exact=True)
        await expect(submit).to_be_disabled()
        await mail.get_by_role("checkbox").check()
        await submit.click()
        await page.get_by_role("button", name="手机执行／查看结果", exact=True).click()
        drawer = page.get_by_role("dialog", name="Gmail 手机执行", exact=True)
        await expect(drawer).to_contain_text("结果待核对")
        await expect(drawer).not_to_contain_text("已交给 Gmail")
        await expect(drawer).not_to_contain_text("verified@example.org")
        await expect(drawer).to_contain_text("预填邮件，手机手动发送")
        await expect(drawer).to_contain_text("75 秒后")
        # Simulate a delayed receipt. Opening the composer is not delivery.
        current_job.update(
            reason_code="gmail_draft_opened",
            hold={"status": "unknown", "wait_seconds": 0, "gmail_review_required": True},
        )
        await expect(drawer).to_contain_text("已交给 Gmail · 待核对")
        await expect(drawer).to_contain_text("已发送、发件箱和草稿")
        await expect(drawer).to_contain_text("继续工作")
        await expect(drawer.get_by_text("已发送", exact=True)).to_have_count(0)
        confirm = drawer.get_by_role("button", name="确认已发出", exact=True)
        await expect(confirm).to_be_disabled()
        assert actions == ["preview", "confirm"]
        await page.screenshot(path="data/devchecks/mobile-gmail-prefill.png")
        await drawer.get_by_placeholder("填写核对情况（至少 4 个字）").fill("已在发件账号的已发送中核实")
        await confirm.click()
        await expect(drawer.get_by_text("已发送", exact=True)).to_be_visible()
        await expect(drawer).not_to_contain_text("已交给 Gmail · 待核对")
        await expect(page.get_by_text("已保存核对结果。请回手机助手点「继续工作」。", exact=True)).to_be_visible()
        assert actions == ["preview", "confirm", "resolve"]
        protocol = 7
        actions.clear()
        mailbox = {"address": "legacy@example.org", "revision": "old"}
        current_job.update(status="queued", reason_code=None, hold=None)
        await page.reload()
        await expect(page.get_by_text("网页确认后，手机自动发送并回填结果。", exact=False)).to_be_visible()
        await page.get_by_role("button", name="预览手机触达", exact=True).click()
        automatic = page.get_by_role("dialog", name="确认手机触达", exact=True)
        await expect(automatic).to_contain_text("发件账号：Gmail 当前登录账号")
        await expect(automatic).to_contain_text("执行手机：My phone · 发送邮件")
        await expect(automatic).to_contain_text("手机会自动发送这封邮件并回填结果")
        await expect(automatic).not_to_contain_text(re.compile("手动|预填|自动核对|记住发件地址|legacy@"))
        send = automatic.get_by_role("button", name="确认并交给手机", exact=True)
        await expect(send).to_be_disabled()
        await automatic.get_by_role("checkbox").check()
        await expect(send).to_be_enabled()
        await page.screenshot(path="data/devchecks/mobile-gmail-app-preview.png", animations="disabled")
        await send.click()
        await expect(page.get_by_text("等待手机 Gmail 自动发送", exact=False)).to_be_visible()
        await page.get_by_role("button", name="手机执行／查看结果", exact=True).click()
        await expect(drawer).to_contain_text("等待手机领取")
        await expect(drawer).to_contain_text("手机将自动执行并回填结果")
        await expect(drawer).not_to_contain_text(re.compile("开启|手动|预填|继续工作|已发送|上一封|后续邮件会等待"))
        current_job.update(status="sent", reason_code="gmail_sent_confirmed")
        await expect(drawer.get_by_text("已发送", exact=True)).to_be_visible()
        await expect(drawer).to_contain_text("手机已确认 Gmail 发送成功")
        await expect(drawer.get_by_role("button", name="确认已发出")).to_have_count(0)
        await expect(page.get_by_text("等待手机 Gmail 自动发送", exact=False)).to_have_count(0)
        await page.screenshot(path="data/devchecks/mobile-gmail-app-sent.png")
        assert actions == ["preview", "confirm"]
        actions.clear()
        await page.reload()
        preview_button = page.get_by_role("button", name="预览手机触达", exact=True)
        await preview_button.click()
        await automatic.get_by_role("checkbox").check()
        await expect(send).to_be_enabled()
        # A device capability update during confirmation must invalidate the open preview.
        gmail_supported = False
        warning = "这台手机不支持 Gmail 自动发送"
        await expect(automatic.get_by_text(warning, exact=True)).to_be_visible()
        await expect(automatic).not_to_contain_text("手机会自动发送")
        await expect(send).to_be_disabled()
        assert actions == ["preview"]
        actions.clear()
        await page.reload()
        await expect(page.get_by_text(warning, exact=True)).to_be_visible()
        await expect(page.get_by_text("系统保护了 Gmail 写信页", exact=False)).to_be_visible()
        await expect(preview_button).to_be_disabled()
        await expect(page.get_by_text("网页确认后，手机自动发送", exact=False)).to_have_count(0)
        await expect(page.get_by_text("待开启执行", exact=False)).to_have_count(0)
        await page.get_by_label("邮件主题", exact=True).fill("Draft still editable")
        await expect(page.get_by_text("草稿已保存", exact=True)).to_be_visible()
        assert actions == ["save"]
        await preview_button.scroll_into_view_if_needed()
        await page.screenshot(path="data/devchecks/mobile-gmail-unsupported.png", animations="disabled")
        # A ready legacy device and an old Gmail binding must not create a fallback.
        protocol = 8
        actions.clear()
        await page.reload()
        await expect(page.get_by_role("radio", name="手机邮件", exact=True)).to_be_checked()
        await expect(page.get_by_text("未安装 Thunderbird", exact=False)).to_be_visible()
        await expect(preview_button).to_be_disabled()
        await expect(page.get_by_text(warning, exact=True)).to_have_count(0)
        assert not actions
        thunderbird_installed = True
        await page.get_by_role("button", name="刷新手机", exact=True).click()
        await expect(page.get_by_text("使用 Thunderbird 当前账号", exact=False)).to_be_visible()
        removed = True
        await page.get_by_role("button", name="刷新手机", exact=True).click()
        await expect(page.get_by_text("原手机已不可用，请重新选择执行手机。", exact=True)).to_be_visible()
        await expect(preview_button).to_be_disabled()
        assert not actions
        removed = False
        await page.get_by_role("button", name="刷新手机", exact=True).click()
        await expect(preview_button).to_be_enabled()
        await page.set_viewport_size({"width": 390, "height": 844})
        picker = page.locator(".ant-select").filter(has=page.get_by_label("执行手机", exact=True))
        await picker.scroll_into_view_if_needed()
        bounds = await picker.bounding_box()
        assert bounds and bounds["x"] + bounds["width"] <= 390, bounds
        await page.screenshot(path="data/devchecks/mobile-thunderbird-picker.png", animations="disabled")
        await page.set_viewport_size({"width": 1500, "height": 1050})
        await preview_button.click()
        await expect(automatic).to_contain_text("发件账号：Thunderbird 当前账号")
        await expect(automatic).to_contain_text("执行手机：My phone · Thunderbird · 发送邮件")
        await expect(automatic).to_contain_text("「已提交发送」仅代表手机已向应用提交发送操作")
        await expect(automatic).to_contain_text("hello@cafe.example")
        await expect(automatic).to_contain_text("Draft still editable")
        await expect(automatic).to_contain_text("Hello, could")
        await expect(automatic).not_to_contain_text(re.compile("Gmail|手动|预填|旧版|legacy@"))
        await expect(send).to_be_disabled()
        await automatic.get_by_role("checkbox").check()
        await expect(send).to_be_enabled()
        await page.screenshot(path="data/devchecks/mobile-thunderbird-preview.png", animations="disabled")
        # Simulate losing the app while the user is examining the preview.
        thunderbird_installed = False
        await expect(automatic.get_by_text("未安装 Thunderbird", exact=True)).to_be_visible()
        await expect(send).to_be_disabled()
        await automatic.get_by_role("button", name="Close").click()
        assert actions == ["preview"]
        thunderbird_installed = True
        await page.get_by_role("button", name="刷新手机", exact=True).click()
        await expect(preview_button).to_be_enabled()
        await preview_button.click()
        await automatic.get_by_role("checkbox").check()
        current_job.update(status="queued", reason_code=None, hold=None)
        await send.click()
        await expect(page.get_by_text("已加入手机队列，等待 Thunderbird 执行。", exact=True)).to_be_visible()
        current_job.update(
            status="submitted",
            reason_code="thunderbird_submitted",
            error="Thunderbird 已收到发送操作",
            manually_resolved=False,
        )
        await expect(page.get_by_text("手机 Thunderbird · 已提交发送", exact=True)).to_be_visible()
        await page.get_by_role("button", name="手机执行／查看结果", exact=True).click()
        execution = page.get_by_role("dialog", name="Thunderbird 手机执行", exact=True)
        await expect(execution.get_by_text("已提交发送", exact=True)).to_be_visible()
        await expect(execution).to_contain_text("写信窗口随后关闭")
        await expect(execution).to_contain_text("邮件已提交给 Thunderbird")
        await expect(execution).not_to_contain_text(
            re.compile("已发送|待核对|重发|确认已发出|转人工|改为人工|已送达|秒后")
        )
        await expect(execution).not_to_contain_text(current_job["error"])
        await execution.get_by_text("已提交发送", exact=True).hover()
        await page.screenshot(path="data/devchecks/mobile-thunderbird-submitted.png", animations="disabled")

        # Independent terminal receipts all use the same test job without reconfirming the message.
        for status, code, label in [
            ("failed", "thunderbird_send_failed", "发送失败"),
            ("unknown", "thunderbird_compose_open", "写信窗口未关闭 · 需要检查"),
            ("unknown", "thunderbird_interrupted", "发送结果待核对"),
        ]:
            await page.keyboard.press("Escape")
            await expect(execution).not_to_be_visible()
            current_job.update(
                status=status,
                reason_code=code,
                error=None,
                hold={"status": "unknown", "wait_seconds": 0} if status == "unknown" else None,
            )
            await page.get_by_role("button", name="手机执行／查看结果", exact=True).click()
            await expect(execution.get_by_text(label, exact=True)).to_be_visible()
            await expect(execution).not_to_contain_text(re.compile("已提交发送|秒后可以保存|成功提示"))
            if status == "unknown":
                await execution.get_by_placeholder("填写核对情况（至少 4 个字）").fill("仅验证能核对")
                await expect(execution.get_by_role("button", name="确认已发出")).to_be_enabled()
                await expect(execution.get_by_role("button", name="确认未发出")).to_be_enabled()
            else:
                await expect(execution.get_by_role("button", name="确认已发出")).to_have_count(0)

        await page.keyboard.press("Escape")
        await expect(execution).not_to_be_visible()
        current_job.update(status="unknown", reason_code="send_unconfirmed", hold=None)
        await page.get_by_role("button", name="手机执行／查看结果", exact=True).click()
        await expect(execution).to_contain_text("发送结果待核对")
        await expect(execution).to_contain_text("切勿重发")
        await expect(execution).to_contain_text("发件人：Thunderbird 当前账号")
        await expect(execution).to_contain_text("主题：Draft still editable")
        await expect(execution).not_to_contain_text(re.compile("Gmail|截图|预填|实际聊天"))
        await expect(execution.get_by_text("已发送", exact=True)).to_have_count(0)
        await page.screenshot(path="data/devchecks/mobile-thunderbird-review.png", animations="disabled")
        current_job.update(status="sent", reason_code="thunderbird_sent_confirmed")
        await expect(execution.get_by_text("已发送", exact=True)).to_be_visible()
        await expect(execution).to_contain_text("Thunderbird 的发送成功提示")
        await expect(execution).not_to_contain_text(re.compile("待核对|文件夹|人工核对"))

        # Reopen with independent sent-folder and manual fixtures, without a new confirmation.
        await page.keyboard.press("Escape")
        await expect(execution).not_to_be_visible()
        current_job.update(
            status="sent",
            reason_code="thunderbird_sent_folder_confirmed",
            manually_resolved=False,
            error="已在 Thunderbird「已发送」中核对本次邮件",
        )
        await page.get_by_role("button", name="手机执行／查看结果", exact=True).click()
        await expect(execution).to_contain_text("Thunderbird 当前账号的「已发送」文件夹")
        await expect(execution).to_contain_text("收件人、主题、正文和发送时间")
        await expect(execution).to_contain_text("收件人是否收到或已读仍需另行确认")
        await expect(execution).not_to_contain_text(re.compile("发送成功提示|待核对|人工核对|截图|已送达"))
        await expect(execution).not_to_contain_text(current_job["error"])
        await expect(execution.get_by_role("button", name="确认已发出")).to_have_count(0)
        await expect(execution).to_be_in_viewport(ratio=0.99)
        await page.screenshot(path="data/devchecks/mobile-thunderbird-sent-folder.png", animations="disabled")

        await page.keyboard.press("Escape")
        await expect(execution).not_to_be_visible()
        current_job.update(reason_code="send_unconfirmed", manually_resolved=True, error="已在原账号核实这封邮件")
        await page.get_by_role("button", name="手机执行／查看结果", exact=True).click()
        await expect(execution).to_contain_text("已按人工核对结果登记为已发送")
        await expect(execution).to_contain_text(current_job["error"])
        await expect(execution).not_to_contain_text(re.compile("发送成功提示|待核对|文件夹|已送达"))
        for route in ("privacy", "terms"):
            await page.goto(f"{base}/{route}")
            main = page.get_by_role("main").last
            await expect(main).to_contain_text("1.0.13")
            await expect(main).to_contain_text("已提交发送")
            await expect(main).to_contain_text("1.0.12")
            await expect(main).to_contain_text("「已发送」文件夹")
            await expect(main).to_contain_text("不上传邮箱中的其他内容")
        assert actions == ["preview", "preview", "confirm"]
        assert not errors and not f.errors, (errors, f.errors)
        await browser.close()
    print(
        "PASS: autosave, explicit legacy API, protocol 4 compatibility, current Gmail account, "
        "verified sender, protocol 6 prefill, delayed handoff, protocol 7 confirmation and unsupported device, "
        "protocol 8 Thunderbird installation, confirmation and receipts; mocked only"
    )


asyncio.run(main())
