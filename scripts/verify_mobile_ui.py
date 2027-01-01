"""My Devices regression with mocked APIs; never pairs a real device or sends."""
import asyncio
import json
import os
import re
from datetime import datetime, timedelta, UTC
from pathlib import Path
from urllib.parse import urlsplit
from playwright.async_api import async_playwright, expect

async def main():
    base = os.environ.get("BEACON_UI_BASE", "http://localhost:3000").rstrip("/")
    role = os.environ.get("BEACON_UI_ROLE", "admin")
    errors = []
    calls = []
    device = dict(id="mock-device", label="验证手机", owner="tester", status="ready", online=True, account="+447700900001", last_seen_at="2026-11-05T09:00:00Z")
    device["capabilities"] = dict(protocol=5, installed=["gmail", "whatsapp", "facebook", "instagram"])
    device["reviews"] = [
        dict(id="check", task_id="task-1", status="unknown", channel="whatsapp", lead_name="Test Bistro", wait_seconds=40),
        dict(id="other", task_id="task-2", status="unknown", channel="instagram", lead_name="Cafe Two", wait_seconds=0),
    ]
    async def handle(route):
        path = urlsplit(route.request.url).path
        calls.append(path)
        if path == "/api/auth/me":
            data = dict(id="tester", username="tester", role=role, must_change_password=False)
        elif path == "/api/mobile/app":
            data = dict(current=None, previous=None, drafts=[], max_bytes=256 * 1024**2)
        elif path == "/api/mobile/tasks/task-1":
            item = next((r for r in device["reviews"] if r["id"] == "check"), None)
            data = dict(id="check", status="sending" if item else "failed", hold=item,
                        snapshot=dict(target="+447700900002", channel="whatsapp", lead_name="Test Bistro", body="Mock only"))
        elif path == "/api/mobile/tasks/task-1/resolve":
            assert route.request.post_data_json == {"sent": False, "reason": "已核实聊天中没有发出"}
            device["reviews"] = device["reviews"][1:]
            data = dict(status="failed", snapshot=dict(target="mock", body="Mock only"))
        elif path == "/api/mobile/tasks/mail":
            data = dict(
                id="mail",
                status="unknown",
                reason_code=device["reviews"][-1]["reason_code"],
                hold=device["reviews"][-1],
                snapshot=dict(
                    target="mock@example.org",
                    channel=device["reviews"][-1]["channel"],
                    lead_name="Mock Mail",
                    body="Mock only",
                    subject="Test",
                    action="send_email",
                    engine=device["reviews"][-1]["engine"],
                    sender_mode="manual_confirm"
                    if device["reviews"][-1]["engine"] == "gmail-compose-v3"
                    else "current_app",
                ),
            )
        elif path == "/api/mobile/tasks/mail/resolve":
            assert route.request.post_data_json == {"sent": False, "reason": "草稿已丢弃，未发送"}
            device["reviews"].pop()
            data = dict(
                status="failed",
                reason_code="gmail_draft_opened",
                snapshot=dict(engine="gmail-compose-v3", channel="gmail", target="mock@example.org", body="Mock only"),
            )
        elif path == "/api/mobile/devices": data = [] if device.get("removed") else [device]
        elif path == "/api/mobile/devices/mock-device" and route.request.method == "DELETE":
            device["removed"] = True
            data = {"removed": True}
        elif path == "/api/mobile/pairing": data = dict(code="123456", expires_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(), owner="tester", server="http://192.168.3.103:8000")
        elif path.endswith("/revoke"):
            device["status"] = "revoked"
            data = device
        else: data = {}
        await route.fulfill(content_type="application/json", body=json.dumps(data))
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport=dict(width=1600, height=1050))
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.route("**/api/**", handle)
        await page.goto(base + "/devices")
        if role == "viewer":
            await page.goto(base + "/settings?section=mobile")
            assert urlsplit(page.url).path == "/devices"
            await expect(page.get_by_text("只读账号不能绑定或执行手机任务。", exact=True)).to_be_visible()
            assert "/api/mobile/devices" not in calls
            await browser.close()
            print("PASS: viewer cannot bind or load devices")
            return
        await expect(page.get_by_role("link", name="我的手机", exact=True)).to_be_visible()
        await expect(page.get_by_text("下载手机 App", exact=True)).to_be_visible()
        await expect(page.get_by_text("设备显示「在线 · 执行就绪」", exact=False)).to_be_visible()
        await expect(page.get_by_text("验证手机", exact=True)).to_be_visible()
        for channel in ("Gmail", "Facebook", "Instagram"):
            await expect(page.get_by_text(f"{channel} · 使用 App 当前账号", exact=True)).to_be_visible()
        await expect(page.get_by_text("WhatsApp · +447700900001", exact=True)).to_be_visible()
        await expect(page.get_by_text("绑定邮箱", exact=False)).to_have_count(0)
        out = Path("data/devchecks/mobile"); out.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(out / f"recovery-{role}-device.png"), full_page=True)
        await expect(page.get_by_text("验证手机 · 2 条消息待核对")).to_be_visible()
        await expect(page.get_by_text("其他任务可以继续执行。", exact=False)).to_be_visible()
        await page.get_by_role("button", name="查看并核对").first.click()
        await expect(page.get_by_text("客户：Test Bistro")).to_be_visible()
        await page.get_by_placeholder("填写核对情况（至少 4 个字）").fill("已核实聊天中没有发出")
        not_sent = page.get_by_role("button", name="确认未发出", exact=True)
        await expect(not_sent).to_be_disabled()
        device["reviews"][0]["wait_seconds"] = 0
        await expect(not_sent).to_be_enabled(timeout=9000)
        await page.screenshot(path=str(out / f"recovery-{role}-review.png"), full_page=True)
        await not_sent.click()
        await expect(page.get_by_text("已保存核对结果。", exact=False)).to_be_visible()
        await expect(page.get_by_role("button", name="查看并核对")).to_have_count(1)
        await expect(page.get_by_text("验证手机 · 1 条消息待核对")).to_be_visible()
        await expect(page.get_by_text("Cafe Two · Instagram")).to_be_visible()
        assert calls.count("/api/mobile/tasks/task-1/resolve") == 1
        await page.get_by_role("button", name="绑定新手机", exact=True).click()
        await expect(page.get_by_text("123456", exact=True)).to_be_visible()
        await expect(page.locator(".ant-qrcode")).to_be_visible()
        await expect(page.get_by_text("绑定账号：tester", exact=True)).to_be_visible()
        address = page.get_by_role("textbox", name="手机访问地址", exact=True)
        await address.fill("http://192.168.86.32:8000")
        await page.get_by_role("button", name="刷新配对码", exact=True).click()
        await expect(address).to_have_value("http://192.168.86.32:8000")
        await expect(page.get_by_text("http://192.168.86.32:8000", exact=True)).to_be_visible()
        await page.get_by_role("button", name="使用服务器推荐地址", exact=True).click()
        await expect(address).to_have_value("http://192.168.3.103:8000")
        await expect(page.get_by_role("button", name="刷新手机", exact=True)).not_to_have_class("ant-btn-loading")
        await page.screenshot(path=str(out / f"devices-{role}-desktop.png"), full_page=True)
        # A retained unsupported marker after a downgrade does not change protocol 6 prefill.
        device["capabilities"].update(protocol=6, gmail_auto_send=False)
        device["reviews"].append(
            dict(
                id="mail",
                task_id="mail",
                status="unknown",
                channel="gmail",
                lead_name="Mock Mail",
                wait_seconds=75,
                engine="gmail-compose-v3",
                gmail_review_required=True,
                reason_code=None,
            )
        )
        await page.get_by_role("button", name="刷新手机", exact=True).click()
        await expect(page.get_by_text("Gmail · 在手机核对并发送", exact=True)).to_be_visible()
        await expect(page.get_by_text("这台手机的后续邮件会等待", exact=False)).to_be_visible()
        await page.get_by_role("button", name="查看并核对").last.click()
        drawer = page.get_by_role("dialog", name="Gmail 手机执行", exact=True)
        await expect(drawer).to_contain_text("结果待核对")
        await expect(drawer).to_contain_text("这台手机的后续 Gmail 任务会等待")
        await expect(drawer).not_to_contain_text("已交给 Gmail")
        await expect(drawer).not_to_contain_text("其他任务可继续")
        await expect(drawer).to_contain_text("75 秒后")
        await drawer.get_by_placeholder("填写核对情况（至少 4 个字）").fill("草稿已丢弃，未发送")
        await expect(drawer.get_by_role("button", name="确认未发出", exact=True)).to_be_disabled()
        device["reviews"][-1].update(reason_code="gmail_draft_opened", wait_seconds=0)
        await expect(drawer).to_contain_text("已交给 Gmail · 待核对", timeout=9000)
        await expect(drawer).to_contain_text("已发送、发件箱和草稿")
        await expect(drawer.get_by_text("已发送", exact=True)).to_have_count(0)
        await drawer.get_by_role("button", name="确认未发出", exact=True).click()
        await expect(page.get_by_text("已保存核对结果。请回手机助手点「继续工作」。", exact=True)).to_be_visible()
        await expect(drawer).to_have_count(0)
        assert calls.count("/api/mobile/tasks/mail/resolve") == 1
        device["capabilities"].update(protocol=7, gmail_auto_send=True)
        device["gmail"] = dict(address="legacy@example.org", revision="old")
        device["reviews"].append(
            dict(
                id="app",
                task_id="mail",
                status="unknown",
                channel="gmail",
                lead_name="App Mail",
                wait_seconds=0,
                engine="gmail-app-v4",
                reason_code="execution_error",
            )
        )
        await page.reload()
        await expect(page.get_by_text("Gmail · 使用 App 当前账号", exact=True)).to_be_visible()
        await expect(page.get_by_text("核实前请勿重发", exact=False)).to_be_visible()
        await expect(page.get_by_text("这台手机的后续邮件会等待", exact=False)).to_have_count(0)
        await page.get_by_role("button", name="查看并核对").last.click()
        await expect(drawer).to_contain_text("结果待核对")
        await expect(drawer).to_contain_text("切勿重发")
        await expect(drawer).not_to_contain_text(re.compile("已交给 Gmail|任务会等待|预填|继续工作|自动核对发件"))
        await expect(drawer.get_by_text("已发送", exact=True)).to_have_count(0)
        await page.keyboard.press("Escape")
        await expect(drawer).not_to_be_visible()
        assert calls.count("/api/mobile/tasks/mail/resolve") == 1
        # An existing protocol 6 draft on an upgraded device keeps its own semantics, but not the queue hold.
        device["reviews"][-1].update(
            id="previous-draft",
            lead_name="Previous Draft",
            engine="gmail-compose-v3",
            reason_code="gmail_draft_opened",
        )
        await page.reload()
        await expect(page.get_by_text("Previous Draft · Gmail", exact=True)).to_be_visible()
        await expect(page.get_by_text("这台手机的后续邮件会等待", exact=False)).to_have_count(0)
        await page.get_by_role("button", name="查看并核对").last.click()
        await expect(drawer).to_contain_text("已交给 Gmail · 待核对")
        await expect(drawer).to_contain_text("这封旧版邮件仅预填，未自动发送")
        await expect(drawer).not_to_contain_text(re.compile("任务会等待|继续工作|上一封|请先在手机处理"))
        await drawer.get_by_placeholder("填写核对情况（至少 4 个字）").fill("草稿已丢弃，未发送")
        await drawer.get_by_role("button", name="确认未发出", exact=True).click()
        await expect(page.get_by_text("已保存旧版邮件的核对结果。", exact=True)).to_be_visible()
        await expect(page.get_by_text("继续工作", exact=False)).to_have_count(0)
        await expect(drawer).to_have_count(0)
        assert calls.count("/api/mobile/tasks/mail/resolve") == 2
        device["capabilities"]["gmail_auto_send"] = False
        await page.reload()
        await expect(page.get_by_text("这台手机不支持 Gmail 自动发送", exact=True)).to_be_visible()
        await expect(page.get_by_text("系统保护了 Gmail 写信页", exact=False)).to_be_visible()
        await expect(page.get_by_text("Gmail · 使用 App 当前账号", exact=True)).to_have_count(0)
        await expect(page.get_by_text("Instagram · 使用 App 当前账号", exact=True)).to_be_visible()
        await page.screenshot(path=str(out / f"devices-{role}-gmail-unsupported.png"), full_page=True, animations="disabled")
        device["capabilities"]["protocol"] = 8
        await page.reload()
        await expect(page.get_by_text("Thunderbird · 未安装", exact=True)).to_be_visible()
        await expect(page.get_by_text("这台手机不支持 Gmail 自动发送", exact=True)).to_have_count(0)
        device["capabilities"]["installed"].append("thunderbird")
        device["reviews"].append(
            dict(id="tb", task_id="mail", channel="thunderbird", engine="thunderbird-app-v1",
                 lead_name="Mailbox Test", status="unknown", reason_code="send_unconfirmed", wait_seconds=0)
        )
        await page.get_by_role("button", name="刷新手机", exact=True).click()
        await expect(page.get_by_text("Thunderbird · 使用 App 当前账号", exact=True)).to_be_visible()
        await expect(page.get_by_text("Instagram · 使用 App 当前账号", exact=True)).to_be_visible()
        await expect(page.get_by_text("Mailbox Test · Thunderbird", exact=True)).to_be_visible()
        await expect(page.get_by_text("legacy@example.org", exact=False)).to_have_count(0)
        await page.screenshot(path=str(out / f"devices-{role}-thunderbird.png"), full_page=True, animations="disabled")
        await page.get_by_role("button", name="查看并核对").last.click()
        tb_drawer = page.get_by_role("dialog", name="Thunderbird 手机执行", exact=True)
        await expect(tb_drawer).to_contain_text("发送结果待核对")
        await expect(tb_drawer).to_contain_text("发件人：Thunderbird 当前账号")
        await expect(tb_drawer).to_contain_text("切勿重发")
        await expect(tb_drawer).not_to_contain_text(re.compile("Gmail|预填|继续工作|执行截图|实际聊天"))
        await page.keyboard.press("Escape")
        await expect(tb_drawer).not_to_be_visible()
        device["reviews"].pop()
        await page.get_by_role("button", name="解除绑定", exact=True).click()
        await expect(page.get_by_text("已解除", exact=True)).to_be_visible()
        await page.set_viewport_size(dict(width=900, height=1000))
        await page.screenshot(path=str(out / f"devices-{role}-narrow.png"), full_page=True)
        await page.get_by_role("button", name=re.compile(r"^删\s*除$"), exact=True).click()
        await page.get_by_role("button", name="删除设备", exact=True).click()
        await expect(page.get_by_text("验证手机", exact=True)).to_have_count(0)
        for section in ("mobile", "manual"):
            await page.goto(base + "/settings?section=" + section)
            assert urlsplit(page.url).path == "/devices"
            await expect(page.get_by_role("button", name="绑定新手机", exact=True)).to_be_visible()
        if role in {"member", "director"}:
            await page.goto(base + "/settings")
            await expect(page.get_by_text("此页面仅限管理员使用", exact=True)).to_be_visible()
        assert not errors, errors
        assert not any(path.endswith("/send") for path in calls)
        await browser.close()
    print("PASS: My Devices, legacy links, pairing, revoke, responsive layout; mocked APIs")

asyncio.run(main())
