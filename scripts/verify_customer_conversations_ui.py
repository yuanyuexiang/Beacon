"""Mocked customer / contact / message journey. No real pairing, credentials or sending."""

import asyncio
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import verify_detail_workspace_ui as f
from playwright.async_api import async_playwright, expect


async def main():
    contacts = [
        {**f.CONTACT, "id": "email1"},
        {**f.CONTACT, "id": "email2", "contact_ref": "manager@cafe.example"},
        {
            **f.CONTACT,
            "id": "facebook1",
            "channel": "facebook",
            "contact_ref": "https://facebook.com/testcafe",
        },
    ]
    drafts = {}
    active = {}
    messages = {c["id"]: [] for c in contacts}
    messages["email1"] = [
        {
            "id": "old1",
            "direction": "outbound",
            "channel": "email",
            "at": "2026-11-10T08:00:00Z",
            "arrived_at": "2026-11-10T08:00:00Z",
            "body": "Previous menu enquiry",
            "status": "sent",
            "source": "gmail",
            "deliveries": [],
        },
        {
            "id": "reply1",
            "direction": "inbound",
            "channel": "email",
            "at": "2026-11-10T08:05:00Z",
            "arrived_at": "2026-11-10T08:05:00Z",
            "body": "Please contact our manager.",
            "status": "reply",
            "source": "manual",
            "deliveries": [],
        },
    ]
    legacy_task = {
        "id": "legacy-meta-task",
        "lead_id": f.ID,
        "channel": "facebook",
        "eligibility_id": "facebook1",
        "execution_mode": "social",
        "status": "pending",
    }
    tasks = [legacy_task]
    legacy_delivery = {"id": "legacy-meta-delivery", "source": "meta", "status": "unknown"}
    legacy_message = {
        "id": "legacy-meta-message",
        "task_id": legacy_task["id"],
        "direction": "outbound",
        "channel": "facebook",
        "at": "2026-11-10T08:00:00Z",
        "arrived_at": "2026-11-10T08:00:00Z",
        "body": "Historical Facebook message",
        "status": "unknown",
        "source": "social",
        "deliveries": [legacy_delivery],
    }
    messages["facebook1"].append(legacy_message)
    saved_identity = {"sender_identity":"tom\nCEO\nrick", "opt_out_text":"Please let me know if you would prefer not to hear from us again."}
    archived = set()
    for message in messages["email1"]:
        message["can_delete"] = True
    errors = []
    writes = []
    overview_requests = []

    def context():
        c = f.context()
        c.update(contacts=contacts, tasks=tasks, drafts=[], contents=[])
        c["lead"]["name"] = "Test Cafe"
        c["progress"] = {"status": "waiting_reply"}
        return c

    def public(d):
        c = context()
        if d.get("piece"):
            c["contents"] = [d["piece"]]
        return {**d, "context": c, "blockers": []}

    async def handle(route):
        path = urlsplit(route.request.url).path
        method = route.request.method
        body = route.request.post_data_json if route.request.post_data else {}
        if method != "GET":
            writes.append((path, body))
        if path == "/api/outreach-identity":
            value = saved_identity
        elif path == f"/api/leads/{f.ID}/outreach-message":
            assert body["sender_identity"] == "Tom\nXiaodangjia · One Step Group\nhttps://ai-onestep.com/en/", body
            d = drafts[body["conversation_draft_id"]]
            d["piece"] = {"id":"fresh-ai-piece", "body_text":"Hi, we help restaurants with menu design.\n\nAre you responsible for menus?", "spec":{"subject":"Menu enquiry"}, "version":1}
            value = {"id":"fresh-ai-piece"}
        elif path == "/api/batches":
            value = []
        elif path == "/api/communication/today":
            value = {"due":2,"unread":1,"pending":4,"mobile":1,"unknown":0,"stale":3}
        elif path == "/api/communication/revision":
            value = {"revision":"mock-v1"}
        elif path == "/api/communication/overview":
            overview_requests.append(route.request.url)
            value = {
                "total": 18,
                "items": [
                    {
                        "id": f.ID,
                        "name": "Test Cafe",
                        "postcode": "AB1 1AA",
                        "progress": {"status": "waiting_reply"},
                        "last_message": "Please contact our manager.",
                        "last_at": "2026-11-10T08:05:00Z",
                        "unread": 1,
                        "assigned_to": "ui",
                    }
                ],
            }
            value["items"].extend(
                [
                    {
                        "id": f"customer-{n}",
                        "name": ("LONG RESTAURANT AND COMMUNITY CENTRE " * 4) + str(n),
                        "postcode": "AB1 1AA",
                        "progress": {"status": "waiting_reply"},
                        "last_message": (
                            "A very long customer message without convenient truncation. "
                            * 70
                        )
                        + ("X" * 800),
                        "last_at": "2026-11-10T08:05:00Z",
                        "unread": n % 3,
                        "assigned_to": "ui",
                    }
                    for n in range(17)
                ]
            )
        elif path.startswith("/api/communication/leads/customer-"):
            await asyncio.sleep(0.5)
            value = context()
            value["lead"] = {
                **value["lead"],
                "id": path.rsplit("/", 1)[1],
                "name": "Second Customer",
            }
            value["contacts"] = []
        elif path.startswith("/api/communication/conversations/customer-"):
            await asyncio.sleep(0.5)
            value = {"items": []}
        elif path == f"/api/communication/leads/{f.ID}":
            value = context()
        elif path == "/api/outreach/legacy/deliveries/legacy-meta-delivery/resolve":
            assert method == "POST"
            legacy_task["execution_mode"] = body["next_mode"]
            legacy_message.update(status="pending", source=body["next_mode"])
            legacy_delivery["status"] = "failed"
            value = legacy_delivery
        elif path == f"/api/communication/conversations/{f.ID}":
            value = {
                "items": [
                    {
                        "id": c["id"],
                        "channel": c["channel"],
                        "contact_ref": c["contact_ref"],
                        "unread": 0,
                        "read_through": None,
                        "messages": messages[c["id"]],
                        "archived": c["id"] in archived,
                    }
                    for c in contacts
                ]
            }
        elif path.endswith("/archive"):
            contact = path.split("/")[-2]
            if body["archived"]:
                archived.add(contact)
            else:
                archived.discard(contact)
            value = {"ok": True}
        elif "/messages/" in path and method == "DELETE":
            contact, identity = path.split("/")[-3], path.split("/")[-1]
            messages[contact] = [m for m in messages[contact] if m["id"] != identity]
            value = {"ok": True}
        elif path == "/api/communication/prepare":
            contact = body["eligibility_id"]
            if body["channel"] == "email":
                assert body["execution_mode"] == "mobile"
            if contact not in active:
                key = "draft" + str(len(drafts) + 1)
                d = {
                    "id": key,
                    "lead_id": f.ID,
                    "channel": body["channel"],
                    "execution_mode": body["execution_mode"],
                    "eligibility_id": contact,
                    "content_id": None,
                    "assigned_to": "ui",
                    "purpose": "message",
                    "status": "draft",
                    "queued": False,
                }
                drafts[key] = d
                active[contact] = key
            value = {
                "items": [{"lead_id": f.ID, "draft": public(drafts[active[contact]])}]
            }
        elif path.startswith("/api/communication/drafts/"):
            key = path.split("/")[4]
            d = drafts[key]
            if path.endswith("/message"):
                d["piece"] = {
                    "id": "piece-" + key,
                    "body_text": body["body_text"],
                    "subject": body["subject"],
                    "version": 1,
                    "approved": False,
                }
                d["content_id"] = d["piece"]["id"]
                value = public(d)
            elif path.endswith("/preview"):
                assert d["execution_mode"] == "gmail" and not body
                c = next(c for c in contacts if c["id"] == d["eligibility_id"])
                value = {
                    "preview_hash": "hash",
                    "issues": [],
                    "payload": {
                        "from": "alice@example.org",
                        "to": c["contact_ref"],
                        "subject": d["piece"]["subject"],
                        "body": d["piece"]["body_text"],
                        "mode": "gmail",
                    },
                }
            elif path.endswith("/confirm"):
                assert body["confirmed"] and body["preview_hash"] == "hash"
                d["status"] = "converted"
                del active[d["eligibility_id"]]
                messages[d["eligibility_id"]].append(
                    {
                        "id": "new-" + key,
                        "direction": "outbound",
                        "channel": d["channel"],
                        "at": "2026-11-10T09:00:00Z",
                        "arrived_at": "2026-11-10T09:00:00Z",
                        "body": d["piece"]["body_text"],
                        "subject": d["piece"]["subject"],
                        "status": "queued",
                        "source": "gmail",
                        "deliveries": [],
                    }
                )
                value = {
                    "task_id": "task-new",
                    "status": "ready",
                    "message": "已提交发送",
                }
            else:
                if method == "PATCH":
                    d.update(body)
                value = public(d)
        elif path.endswith("/reply"):
            contact = path.split("/")[-2]
            messages[contact].append(
                {
                    "id": "manual-reply",
                    "direction": "inbound",
                    "channel": "email",
                    "at": "2026-11-10T10:00:00Z",
                    "arrived_at": "2026-11-10T10:00:00Z",
                    "body": body["summary"],
                    "status": "reply",
                    "source": "manual",
                    "deliveries": [],
                }
            )
            value = {"id": "manual-reply"}
        elif path == "/api/mobile/devices" or path.startswith(
            "/api/mobile/notifications"
        ):
            value = []
        else:
            await f.handle(route)
            return
        await route.fulfill(content_type="application/json", body=json.dumps(value))

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1600, "height": 1150})
        page.on("pageerror", lambda e: (errors.append(str(e)), print("PAGE ERROR", e)))
        await page.route("**/api/**", handle)
        base = os.environ.get("BEACON_UI_BASE", "http://localhost:3001")
        await page.goto(base + "/")
        await expect(page.get_by_text("未读消息", exact=True)).to_be_visible()
        await page.screenshot(path="data/devchecks/today-work.png", full_page=True, animations="disabled")
        await page.get_by_text("未读消息", exact=True).click()
        await expect(page.locator(".customer-list .customer-name").first).to_be_visible()
        assert "focus=unread" in overview_requests[-1]
        assert "lead=" not in page.url
        await page.goto(
            os.environ.get("BEACON_UI_BASE", "http://localhost:3001")
            + f"/tasks?lead={f.ID}"
        )
        await expect(
            page.get_by_text("Previous menu enquiry", exact=True)
        ).to_be_visible()
        await expect(
            page.get_by_text("Please contact our manager.", exact=True).last
        ).to_be_visible()
        # Switching only loads the conversation: list DOM, count and scroll stay intact.
        await expect(page.locator(".customer-list .ant-card-head-title")).to_have_text(
            "客户 · 18"
        )
        count_before = len(overview_requests)
        await page.locator(".customer-list").evaluate("""el => {
            window.customerListNode = el;
            window.customerCounts = [];
            window.customerObserver = new MutationObserver(() => window.customerCounts.push(el.querySelector('.ant-card-head-title').textContent));
            window.customerObserver.observe(el, {subtree:true,childList:true,characterData:true});
            el.querySelector('.ant-table-content').scrollTop = 60;
        }""")
        await page.locator(".customer-row").nth(1).click()
        await expect(page.locator(".customer-chat .ant-card-head-title")).to_have_text(
            "Second Customer"
        )
        assert await page.locator(".customer-list").evaluate(
            "el => el === window.customerListNode"
        )
        assert await page.locator(".customer-list .ant-table-content").evaluate(
            "el => el.scrollTop > 0"
        )
        assert len(overview_requests) == count_before, "切换客户不应重新请求客户列表"
        assert await page.evaluate(
            "window.customerCounts.every(text => text === '客户 · 18')"
        ), "客户数量发生闪烁"
        await page.locator(".customer-row").first.click()
        await expect(
            page.get_by_text("Previous menu enquiry", exact=True)
        ).to_be_visible()
        # A slower previous customer response must not overwrite the current customer.
        await page.locator(".customer-row").nth(1).click()
        await page.wait_for_url("**lead=customer-0")
        await page.locator(".customer-row").first.click()
        await expect(
            page.get_by_text("Previous menu enquiry", exact=True)
        ).to_be_visible()
        await page.wait_for_timeout(650)
        await expect(page.locator(".customer-chat .ant-card-head-title")).to_have_text(
            "Test Cafe"
        )
        await page.evaluate("window.customerObserver.disconnect()")
        await page.get_by_role("button", name="写消息／继续草稿").click()
        # A changed saved identity must be read again immediately before AI generation.
        await page.get_by_text("查看发件署名与官网",exact=True).click()
        await expect(page.get_by_text("tom\nCEO\nrick",exact=True)).to_be_visible()
        saved_identity["sender_identity"] = "Tom\nXiaodangjia · One Step Group\nhttps://ai-onestep.com/en/"
        await page.get_by_role("button", name="AI 起草跟进", exact=True).click()
        await expect(page.get_by_role("textbox", name="文案内容", exact=True)).to_have_value("Hi, we help restaurants with menu design.\n\nAre you responsible for menus?")
        await expect(page.get_by_text(saved_identity["sender_identity"],exact=True)).to_be_visible()
        await page.get_by_role("textbox", name="文案内容", exact=True).fill(
            "Hello, following up on my earlier note."
        )
        await page.get_by_role("textbox", name="邮件主题").fill("Menu follow-up")
        await expect(page.get_by_text("草稿已保存", exact=True)).to_be_visible()
        # Two addresses on the same channel retain independent drafts.
        await page.locator(".conversation-toolbar .ant-select-selector").click()
        await page.get_by_text("邮件 · manager@cafe.example", exact=True).click()
        await page.get_by_role("button", name="写消息／继续草稿").click()
        await expect(
            page.get_by_role("textbox", name="文案内容", exact=True).last
        ).to_have_value("")
        await page.locator(".conversation-toolbar .ant-select-selector").click()
        await page.get_by_text("邮件 · hello@cafe.example", exact=True).click()
        await expect(
            page.get_by_role("textbox", name="文案内容", exact=True).first
        ).to_have_value("Hello, following up on my earlier note.")
        # An empty phone list must not switch a new email to the shared API.
        await expect(page.get_by_role("radio", name="手机邮件").first).to_be_checked()
        await expect(page.get_by_text("尚未找到当前账号绑定的手机。", exact=False).first).to_be_visible()
        legacy_api = page.get_by_role("radio", name="Gmail 接口").first
        await legacy_api.click()
        await expect(legacy_api).to_be_checked()
        await page.get_by_role("button", name="预览邮件", exact=True).first.click()
        await page.locator(".ant-modal").get_by_role("checkbox").check()
        await page.get_by_role("button", name="确认发送", exact=True).click()
        await expect(page.get_by_text("排队中", exact=True)).to_be_visible()
        # Confirmation automatically starts a fresh composer while preserving the previous send.
        await expect(
            page.get_by_role("textbox", name="文案内容", exact=True).first
        ).to_have_value("")
        await page.get_by_role("button", name="记录回复", exact=True).click()
        await page.get_by_label("回复原文／备注").fill(
            "Thanks, our manager will get back to you."
        )
        await page.get_by_role("button", name="保存回复", exact=True).click()
        await expect(
            page.get_by_label("会话消息记录").get_by_text("Thanks, our manager will get back to you.", exact=True)
        ).to_be_visible()
        await page.locator(".conversation-toolbar .ant-select-selector").click()
        await page.get_by_text(
            "Facebook · https://facebook.com/testcafe", exact=True
        ).click()
        legacy = page.locator(".conversation-message").filter(has_text="Historical Facebook message")
        await legacy.get_by_text("执行详情／截图", exact=True).click()
        await legacy.get_by_role("button", name="查看发送进度", exact=True).click()
        drawer = page.get_by_role("dialog")
        await drawer.get_by_role("radio", name="未发出", exact=True).check()
        await drawer.get_by_role("radio", name="手机执行", exact=True).check()
        await drawer.get_by_role("textbox", name="核对依据").fill("已在 Facebook 会话核对，未发现这条消息。")
        await drawer.get_by_role("checkbox", name="我已在原平台核对实际发送结果").check()
        await drawer.get_by_role("button", name="保存核对结果", exact=True).click()
        await expect(page.get_by_text("历史发送结果已核对，请在当前会话查看任务。", exact=True)).to_be_visible()
        await expect(drawer).to_be_hidden()
        await expect(legacy.get_by_role("button", name="查看发送进度", exact=True)).to_have_count(0)
        await expect(legacy.get_by_role("button", name="手机执行／查看结果", exact=True)).to_be_visible()
        await page.get_by_role("button", name="写消息／继续草稿").click()
        await expect(page.get_by_role("radio", name="手机触达")).to_be_checked()
        await page.get_by_role("radio", name="人工触达").click()
        await expect(page.get_by_role("radio", name="人工触达")).to_be_checked()
        await expect(
            page.get_by_text(
                "复制消息，打开对方主页后自行粘贴发送。不需要连接手机或配置社媒 API。",
                exact=True,
            )
        ).to_be_visible()
        await page.get_by_role("textbox", name="文案内容", exact=True).last.fill(
            "Hello from our Facebook conversation."
        )
        await expect(page.get_by_text("草稿已保存", exact=True).last).to_be_visible()
        await page.locator(".conversation-toolbar .ant-select-selector").click()
        await page.get_by_text("邮件 · hello@cafe.example", exact=True).click()
        await expect(
            page.get_by_role("textbox", name="文案内容", exact=True).first
        ).to_have_value("")
        await page.get_by_role("button", name="客户资料", exact=True).click()
        out = Path("data/devchecks/customer-conversations")
        out.mkdir(parents=True, exist_ok=True)
        for width in [1440, 1920]:
            await page.set_viewport_size({"width": width, "height": 1100})
            await page.wait_for_timeout(200)
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            ), "页面被长消息撑宽"
            assert await page.locator(".customer-list").evaluate(
                "el => el.getBoundingClientRect().height < 900"
            ), "客户列表必须内部滚动"
        await page.screenshot(path=str(out / "desktop.png"), full_page=True)
        await page.set_viewport_size({"width": 850, "height": 1100})
        await page.wait_for_timeout(200)
        assert await page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        ), "窄屏横向溢出"
        await page.screenshot(path=str(out / "narrow.png"), full_page=True)
        await page.set_viewport_size({"width":1600,"height":1150})
        # Delete one record with explicit confirmation; other history remains visible.
        await page.locator(".conversation-message").filter(has_text="Previous menu enquiry").get_by_role("button",name="删除记录",exact=True).click()
        await expect(page.get_by_text("删除这条记录？",exact=True).last).to_be_visible()
        await page.locator(".ant-modal-confirm").get_by_role("button",name="删除记录",exact=True).click()
        await expect(page.locator(".conversation-history").get_by_text("Previous menu enquiry",exact=True)).to_have_count(0)
        await expect(page.locator(".conversation-history").get_by_text("Please contact our manager.",exact=True)).to_be_visible()
        # Archive one contact, then recover it through the archived view.
        await page.get_by_role("button",name="归档会话",exact=True).click()
        await page.locator(".ant-modal-confirm").get_by_role("button",name="归档会话",exact=True).click()
        await expect(page.get_by_text("会话已归档，可在已归档列表中恢复",exact=True)).to_be_visible()
        await page.get_by_role("checkbox",name="查看已归档",exact=True).click()
        await expect(page.get_by_role("checkbox",name="查看已归档",exact=True)).to_be_checked()
        await expect(page.get_by_role("button",name="恢复会话",exact=True)).to_be_visible()
        await expect(page.locator(".conversation-history").get_by_text("Please contact our manager.",exact=True)).to_be_visible()
        await page.get_by_role("button",name="恢复会话",exact=True).click()
        await page.locator(".ant-modal-confirm").get_by_role("button",name="恢复会话",exact=True).click()
        await expect(page.get_by_text("会话已恢复",exact=True)).to_be_visible()
        assert not archived
        # A phone prefill is reviewed in-place. No second send or generic task cancellation.
        tasks.append(
            {
                "id": "phone-gmail",
                "lead_id": f.ID,
                "channel": "email",
                "eligibility_id": "email1",
                "execution_mode": "mobile",
                "status": "pending",
            }
        )
        messages["email1"].append(
            {
                "id": "mail-handoff",
                "task_id": "phone-gmail",
                "channel": "email",
                "direction": "outbound",
                "at": "2027-01-01T08:00:00Z",
                "arrived_at": "2027-01-01T08:00:00Z",
                "body": "Prefilled only",
                "status": "unknown",
                "source": "mobile",
                "mobile_engine": "gmail-compose-v3",
                "mobile_reason_code": "gmail_draft_opened",
                "error": "旧版提示，请处理后回手机继续工作。",
                "mobile_sender": None,
                "deliveries": [],
            }
        )
        for status, reason in [("sent", "gmail_sent_confirmed"), ("unknown", "execution_error")]:
            task_id = f"gmail-app-{status}"
            tasks.append({**tasks[-1], "id": task_id, "status": "sent_manual" if status == "sent" else "pending"})
            messages["email1"].append(
                {
                    **messages["email1"][-1],
                    "id": task_id,
                    "task_id": task_id,
                    "body": f"Gmail App {status}",
                    "status": status,
                    "mobile_engine": "gmail-app-v4",
                    "mobile_reason_code": reason,
                    "error": "手机 Gmail 已确认发送" if status == "sent" else "请核对结果",
                }
            )
        for result, status, reason, detail in [
            ("sent", "sent", "thunderbird_sent_confirmed", "手机 Thunderbird 已确认发送"),
            ("folder", "sent", "thunderbird_sent_folder_confirmed", "已在 Thunderbird「已发送」中核对本次邮件"),
            ("manual", "sent", "send_unconfirmed", "已在原账号核实这封邮件"),
            ("needs_action", "needs_action", "thunderbird_not_clicked", "请核对发件身份"),
            ("unknown", "unknown", "send_unconfirmed", "请在原应用核对结果"),
            ("failed", "failed", "thunderbird_send_failed", "Thunderbird 提示发送失败"),
            ("open", "unknown", "thunderbird_compose_open", "请检查手机上的写信窗口"),
            ("interrupted", "unknown", "thunderbird_interrupted", "本次操作已中断"),
            ("submitted", "submitted", "thunderbird_submitted", "已提交给 Thunderbird"),
        ]:
            task_id = f"thunderbird-{result}"
            task_status = {"sent": "sent_manual", "submitted": "completed"}.get(status, "pending")
            tasks.append({**tasks[-1], "id": task_id, "status": task_status})
            messages["email1"].append({
                **messages["email1"][-1],
                "id": task_id,
                "task_id": task_id,
                "body": f"Thunderbird App {result}",
                "status": status,
                "mobile_engine": "thunderbird-app-v1",
                "mobile_reason_code": reason,
                "mobile_manually_resolved": result == "manual",
                "error": detail,
            })
        await page.goto(
            os.environ.get("BEACON_UI_BASE", "http://localhost:3001") + f"/tasks?lead={f.ID}&contact=email1"
        )
        handoff = page.locator(".conversation-message").filter(has_text="Prefilled only")
        await expect(handoff).to_contain_text("已交给 Gmail · 待核对")
        await expect(handoff).to_contain_text("这封邮件仅预填")
        await expect(handoff).not_to_contain_text("继续工作")
        await expect(handoff.get_by_role("button", name="手机执行／查看结果")).to_be_visible()
        await expect(handoff).not_to_contain_text("结束此消息")
        await expect(handoff).not_to_contain_text("已发送")
        sent = page.locator(".conversation-message").filter(has_text="Gmail App sent")
        await expect(sent).to_contain_text("已发送")
        await expect(sent).to_contain_text("手机 Gmail")
        await expect(sent).not_to_contain_text("待核对")
        await expect(sent.locator(".ant-typography-warning")).to_have_count(0)
        unknown = page.locator(".conversation-message").filter(has_text="Gmail App unknown")
        await expect(unknown).to_contain_text("结果待核对")
        await expect(unknown).not_to_contain_text("已交给 Gmail")
        await expect(unknown).not_to_contain_text("已发送")
        await expect(unknown.get_by_role("button", name="手机执行／查看结果")).to_be_visible()
        evidence = {"sent": "应用提示", "folder": "自动核对「已发送」", "manual": "人工核对"}
        expected = {
            **dict.fromkeys(evidence, "已发送"),
            "needs_action": "未点击发送",
            "unknown": "发送结果待核对",
            "open": "写信窗口未关闭 · 需要检查",
            "interrupted": "发送结果待核对",
            "failed": "发送失败",
            "submitted": "已提交发送",
        }
        await expect(page.get_by_text("已提交发送 1 条", exact=False)).to_be_visible()
        for result, label in expected.items():
            row = page.locator(".conversation-message").filter(has_text=f"Thunderbird App {result}")
            await expect(row).to_contain_text(label)
            await expect(row).to_contain_text("手机 Thunderbird")
            await expect(row).not_to_contain_text(re.compile("Gmail|截图|预填|已送达"))
            if result not in evidence:
                await expect(row).not_to_contain_text("已发送")
            else:
                await expect(row).to_contain_text(evidence[result])
                await expect(row.locator(".ant-typography-warning")).to_have_count(0)
            if result == "manual":
                await expect(row).to_contain_text("已在原账号核实这封邮件")
            if result == "submitted":
                await expect(row).to_contain_text("写信窗口已关闭")
                await expect(row).not_to_contain_text(re.compile("待核对|结束此消息|确认已发出|改为人工"))
                await expect(row.locator(".ant-typography-warning")).to_have_count(0)
                await row.screenshot(path=str(out / "thunderbird-submitted.png"), animations="disabled")
            if result in {"unknown", "open", "interrupted"}:
                await expect(row.get_by_role("button", name="手机执行／查看结果")).to_be_visible()
            else:
                await expect(row).to_contain_text("Thunderbird 执行详情")
        assert not errors, errors
        assert len([x for x in writes if x[0].endswith("/confirm")]) == 1
        assert [body for path, body in writes if path.endswith("/resolve")] == [{
            "status": "not_sent", "next_mode": "mobile", "confirmed": True,
            "reason": "已在 Facebook 会话核对，未发现这条消息。",
        }]
        assert all(not path.endswith("/send") for path, _ in writes)
        await browser.close()
    print(
        "PASS: per-contact drafts, history, preview-confirm-next message, reply, responsive layout; APIs mocked"
    )


if __name__ == "__main__":
    asyncio.run(main())
