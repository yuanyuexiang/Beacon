"""单家销售工作区端到端回归；全部 API 模拟，无真实模型、商户请求或发送。"""

import asyncio
import copy
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect

ID = "11111111-1111-4111-8111-111111111111"
role = "admin"
website = "https://old.example"
assets, analyses, writes, errors, extra_contacts = [], [], [], [], []
piece = None
created_draft = False
chosen_contact = None
selected_content = None
state = "not_started"
fail_menus = False
revision = 0
empty_contacts = False
held_phones = []
fail_ai = False
CONTACT = {
    "id": "email1",
    "channel": "email",
    "contact_ref": "hello@cafe.example",
    "contact_source": "官网",
    "contact_usable": "unknown",
    "eligibility": "allowed",
    "suppressed": False,
    "recommendation": {
        "recommendation": "recommended",
        "affiliation": "target",
        "owner": "Audit Cafe",
        "purpose": "general",
        "reason": "门店联系页列出",
        "citations": [],
    },
}


def lead():
    return {
        "id": ID,
        "name": "DOBBIES GARDEN WORLD – RESTAURANT & BAKERY",
        "address": "1 Test Road",
        "postcode": "AB1 1AA",
        "website": website,
        "source_key": "fsa:123",
        "screening_class": "candidate",
        "screening_reason": None,
        "contact_count": 0 if empty_contacts else 1 + len(extra_contacts),
        "communication_progress": {"status": state, "task_id": "task1" if state in {"pending", "replied"} else None},
        "list_summary": {
            "menu_status": "needs_review" if analyses else "missing",
            "channels": [] if empty_contacts else ["email"],
            "unconfirmed_phones": held_phones,
            "unconfirmed_sources": len(held_phones),
        },
    }


def context():
    return {
        "lead": lead(),
        "contacts": [] if empty_contacts else [CONTACT] + extra_contacts,
        "contents": [piece] if piece else [],
        "analyses": [],
        "tasks": [{"id": "task1", "status": "pending", "channel": "email"}] if state in {"pending", "replied"} else [],
        "progress": lead()["communication_progress"],
    }


def draft():
    return {
        "id": "draft1",
        "lead_id": ID,
        "channel": "email",
        "execution_mode": "manual",
        "eligibility_id": chosen_contact,
        "content_id": selected_content,
        "assigned_to": "ui",
        "follow_up_at": None,
        "purpose": "initial",
        "notes": None,
        "status": "converted" if state in {"pending", "replied"} else "draft",
        "task_id": "task1" if state in {"pending", "replied"} else None,
        "blockers": ([] if chosen_contact else ["尚未选择联系方式"])
        + ([] if piece and piece["approved"] else ["尚未准备已审批文案"]),
        "context": context(),
    }


async def handle(route):
    global website, created_draft, chosen_contact, selected_content, piece, state, revision
    request = route.request
    url = urlsplit(request.url)
    path, method = url.path, request.method
    body = request.post_data_json if method in {"POST", "PATCH"} and request.post_data else {}
    if method != "GET":
        writes.append((method, path, body, url.query))
    if path == "/api/auth/me":
        data = {"id": "ui", "username": "ui", "role": role, "must_change_password": False}
    elif path == "/api/outreach-identity":
        data = {
            "sender_identity": "Alice\nExample Studio",
            "opt_out_text": "Please let me know if you would prefer not to hear from us again.",
        }
    elif path == f"/api/leads/{ID}":
        if method == "PATCH":
            assert body.get("expected_website", website) == website
            website = body.get("website", website)
        data = lead()
    elif path.endswith("/menu-workspace"):
        if fail_menus:
            await route.fulfill(
                status=503, content_type="application/json", body=json.dumps({"detail": "测试：菜单读取暂不可用"})
            )
            return
        data = {"assets": assets, "analyses": {"asset1": analyses} if assets else {}}
    elif path.endswith("/enrichment-history"):
        data = []
    elif path.endswith("/enrichment"):
        data = {"items": [], "task": None}
    elif path.endswith("/sales-brief"):
        data = {"result": None, "stale": False}
    elif path.endswith("/eligibility"):
        data = [] if empty_contacts else [CONTACT] + extra_contacts
    elif path in {f"/api/leads/{ID}/content", f"/api/leads/{ID}/outreach-message"}:
        if method == "POST":
            if fail_ai:
                await route.fulfill(
                    status=503,
                    content_type="application/json",
                    body=json.dumps({"detail": "AI 起草暂不可用，已有消息未修改"}),
                )
                return
            assert path.endswith("/outreach-message")
            assert body["channel"] == "email"
            piece = {
                "id": "content1",
                "version": 1,
                "mode": "menu_inquiry",
                "body_text": "Could you share your menu?\n" + body["sender_identity"] + "\n" + body["opt_out_text"],
                "subject": "Menu design collaboration",
                "rationale": "结合门店与真实服务，询问菜单负责人",
                "missing": ["当前菜单"],
                "sources": [
                    {"id": "services", "text": '{"company": "Test Company", "services": "Menu design and printing"}'}
                ],
                "approved": False,
                "reason": "待审批",
                "kind": "message_short",
                "approval_valid": False,
                "html_url": None,
                "png_url": None,
            }
            data = piece
        else:
            data = [piece] if piece else []
    elif path == f"/api/communication/leads/{ID}":
        data = {**context(), "drafts": [draft()] if created_draft and state not in {"pending", "replied"} else []}
    elif path == "/api/communication/assignees":
        data = [{"username": "ui", "display_name": "UI Tester"}]
    elif path == "/api/communication/prepare":
        created_draft, state = True, "preparing"
        chosen_contact = body.get("eligibility_id", chosen_contact)
        data = {"items": [{"lead_id": ID, "name": "DOBBIES GARDEN WORLD – RESTAURANT & BAKERY", "draft": draft()}]}
    elif path == "/api/communication/drafts/draft1":
        chosen_contact = body.get("eligibility_id", chosen_contact)
        selected_content = body.get("content_id", selected_content)
        data = draft()
    elif path == "/api/content/content1/approve":
        piece.update(approved=True, approval_valid=True, reason=None)
        data = piece
    elif path == "/api/communication/activate":
        assert chosen_contact and piece["approved"]
        state = "pending"
        data = {"items": [{"draft_id": "draft1", "task_id": "task1", "reused": False}]}
    elif path.endswith("/website-review"):
        revision += 1
        website = f"https://new{revision}.example"
        data = {**lead(), "website_research": {"status": "verified", "reason": "测试官网已更新", "website": website}}
    elif path.endswith("/auto-research"):
        data = {"configured": False, "run": None}
    elif path.endswith("/maps-menu"):
        data = {"configured": False, "worker_online": False, "run": None}
    elif path.endswith("/google-places"):
        data = {"configured": False, "link": None}
    elif path.endswith("/menu-candidates"):
        data = {
            "website": website,
            "pages": [],
            "notice": "测试菜单候选",
            "candidates": [{"url": website + "/menu.pdf", "kind": "pdf", "label": "Test Menu", "source_url": website}],
        }
    elif path.endswith("/assets"):
        assert method == "POST"
        assets.append(
            {
                "id": "asset1",
                "kind": "pdf",
                "source_url": body["url"],
                "original_filename": "Menu.pdf",
                "fetch_status": "fetched",
                "fetch_error": None,
                "storage_path": None,
            }
        )
        data = assets[-1]
    elif path == "/api/assets/asset1/analyses":
        assert method == "POST"
        if analyses:
            assert parse_qs(url.query).get("force") == ["true"]
        analyses.append(
            {
                "id": f"analysis{len(analyses) + 1}",
                "version": len(analyses) + 1,
                "status": "needs_review",
                "review_state": None,
                "items": [{"name": "Soup", "price_text": "5.00", "evidence": {"page": 1}}],
                "issues": [
                    {
                        "issue_code": "typo",
                        "fact": "A possible typo",
                        "severity": "candidate",
                        "confirmed": None,
                        "note": None,
                        "evidence": {"page": 1, "region": "top"},
                    }
                ],
                "measurements": {},
                "error": None,
            }
        )
        data = analyses[-1]
    elif path.startswith("/api/analyses/"):
        updated = copy.deepcopy(analyses[-1])
        updated.update(id=f"analysis{len(analyses) + 1}", version=len(analyses) + 1)
        updated["issues"][0]["confirmed"] = body["corrections"][0]["new_value"]
        analyses.append(updated)
        data = updated
    elif path.endswith("/contacts"):
        item = body["items"][0]
        extra_contacts.append(
            {
                "id": "phone1",
                "channel": item["channel"],
                "contact_ref": item["contact_ref"],
                "contact_source": item["contact_source"],
                "contact_usable": "unknown",
                "eligibility": "unknown",
                "suppressed": False,
            }
        )
        data = {"created": 1, "skipped": 0}
    elif path.endswith("/auto-admission"):
        assert parse_qs(url.query).get("refresh") == ["false"]
        data = {"summary": {"allowed": 1, "blocked": 0, "unknown": 0, "manual_preserved": 0}, "ai": None}
    else:
        errors.append(path)
        data = {}
    await route.fulfill(status=200, content_type="application/json", body=json.dumps(data))


async def main():
    global fail_menus, role, state, empty_contacts, fail_ai, website
    output = Path("data/devchecks")
    output.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1440, "height": 1000})
        page.on("pageerror", lambda e: errors.append(str(e)))

        async def workspace_api(route):
            global state
            request = route.request
            path = urlsplit(request.url).path
            if path in {"/api/mobile/devices", "/api/mobile/notifications"} and request.method == "GET":
                return await route.fulfill(json=[])
            if path == "/api/communication/drafts/draft1/preview":
                assert request.method == "POST" and chosen_contact == "email1" and selected_content == "content1"
                assert not piece["approved"] and state == "preparing"
                data = {
                    "issues": [],
                    "preview_hash": "b" * 64,
                    "payload": {
                        "mode": "manual",
                        "to": CONTACT["contact_ref"],
                        "subject": piece["subject"],
                        "body": piece["body_text"],
                    },
                }
            elif path == "/api/communication/drafts/draft1/confirm":
                assert request.method == "POST" and request.post_data_json == {
                    "confirmed": True,
                    "preview_hash": "b" * 64,
                }
                assert state == "preparing" and writes[-1][1].endswith("/preview")
                piece.update(approved=True, approval_valid=True, reason=None)
                state = "pending"
                data = {"task_id": "task1", "status": "manual", "message": "人工联系任务已准备"}
            elif path == "/api/communication/tasks/task1/manual-open":
                assert request.method == "POST" and piece["approved"] and state == "pending"
                data = {"text": piece["body_text"], "url": None}
            else:
                return await handle(route)
            writes.append((request.method, path, request.post_data_json if request.post_data else {}, ""))
            return await route.fulfill(json=data)

        await page.route("**/api/**", workspace_api)
        await page.goto(f"http://localhost:3000/leads/{ID}")
        await expect(
            page.get_by_text("请从左侧选择一个联系方式，开始准备消息。渠道会自动确定，无需重复选择。", exact=True)
        ).to_be_visible()
        empty_contacts = True
        await page.reload()
        await expect(page.get_by_text("先找到合适的联系人", exact=True)).to_be_visible()
        await expect(page.get_by_role("button", name="查看全部（0）", exact=True)).to_have_count(0)
        await page.screenshot(path=str(output / "detail-workspace-empty.png"), full_page=True, animations="disabled")
        assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        left = await page.locator("#customer-contacts").bounding_box()
        right = await page.locator("#sales-composer").bounding_box()
        assert left and right and right["x"] > left["x"] + left["width"]
        held_phones.append("+441632960111")
        await page.reload()
        card = page.locator("#customer-contacts")
        await expect(card).to_contain_text("来源号码待核对")
        await expect(card.locator('a[href^="tel:"]')).to_have_count(0)
        await expect(card.get_by_role("button", name="准备触达")).to_have_count(0)
        await card.get_by_role("button", name="核对并添加").click()
        manual = page.get_by_role("dialog", name="手动添加联系方式")
        await expect(manual.locator("#manual-contact_contact_ref")).to_have_value(held_phones[0])
        await expect(manual.locator("#manual-contact_contact_source")).to_have_value("Google Places 来源候选")
        await manual.locator(".ant-modal-close").click()
        assert not writes, writes
        held_phones.clear()
        empty_contacts = False
        fail_menus = True
        await page.reload()
        await expect(page.get_by_role("button", name="重试加载", exact=True)).to_be_visible()
        assert not writes, writes
        await expect(page.get_by_role("tab", name="销售准备", exact=True)).to_be_visible()
        await page.get_by_role("tab", name="来源与历史", exact=True).click()
        await page.get_by_role("button", name="查看网站与来源", exact=True).click()
        source = page.get_by_role("dialog")
        await expect(source.get_by_role("link", name=website)).to_have_attribute("href", website)
        await source.locator(".ant-modal-close").click()
        # 模拟后台同步后重读。未编辑时刷新网址，正在编辑时不应覆盖输入。
        website = "https://new1.example"
        await page.get_by_role("button", name="重试加载", exact=True).click()
        await expect(page.locator("#website")).to_have_value(website)
        await page.locator("#website").fill("https://typed.example")
        website, fail_menus = "https://new2.example", False
        await page.get_by_role("button", name="重试加载", exact=True).click()
        await expect(page.get_by_text("网站已有更新，当前输入尚未保存", exact=True)).to_be_visible()
        await expect(page.get_by_role("button", name=re.compile(r"^保\s*存$"))).to_be_disabled()
        await expect(page.locator("#website")).to_have_value("https://typed.example")
        await page.get_by_role("button", name="采用最新网站", exact=True).click()
        await expect(page.locator("#website")).to_have_value(website)
        assert not writes, writes
        await page.get_by_role("tab", name="菜单资料", exact=True).click()
        await page.get_by_role("button", name="查找官网菜单", exact=True).click()
        await page.get_by_role("button", name="核对并抓取", exact=True).click()
        await page.get_by_role("button", name="已核对，抓取菜单", exact=True).click()
        await expect(page.get_by_text("核对菜单事实 · pdf · 分析 v1", exact=False)).to_be_visible()
        assert sum(x[1].endswith("/analyses") for x in writes) == 1
        await page.get_by_label("问题 1 核对结果", exact=True).first.click()
        await page.get_by_title("不属实", exact=True).click()
        await expect(page.get_by_text("核对菜单事实 · pdf · 分析 v2", exact=False)).to_be_visible()
        assert analyses[-1]["issues"][0]["confirmed"] is False
        await page.get_by_role("button", name="重新分析", exact=True).click()
        await page.locator(".ant-popconfirm-buttons .ant-btn-primary").click()
        await expect(page.get_by_text("核对菜单事实 · pdf · 分析 v3", exact=False)).to_be_visible()
        await page.screenshot(path=str(output / "detail-workspace-menus.png"), full_page=True, animations="disabled")
        await page.get_by_role("tab", name="销售准备", exact=True).click()
        await page.get_by_role("button", name="手动添加", exact=True).click()
        manual = page.get_by_role("dialog", name="手动添加联系方式", exact=True)
        await manual.locator(".ant-select-selector").first.click()
        await page.get_by_title("电话", exact=True).click()
        await manual.get_by_label("联系方式", exact=True).fill("+441234567890")
        await manual.get_by_label("来源（选填）", exact=True).fill("客户提供的名片")
        await manual.get_by_role("button", name="保存联系方式", exact=True).click()
        await expect(manual).not_to_be_visible()
        await expect(page.get_by_role("link", name="+441234567890", exact=True)).to_be_visible()
        await page.get_by_role("button", name="准备触达", exact=True).first.click()
        await expect(page.get_by_label("当前收件人")).to_contain_text(CONTACT["contact_ref"])
        assert chosen_contact == "email1"
        before_reload = len(writes)
        await page.reload()
        await expect(page.get_by_label("当前收件人")).to_contain_text(CONTACT["contact_ref"])
        assert len(writes) == before_reload, "读取已有草稿不得自动写入"

        await page.get_by_text("署名设置", exact=True).click()
        await page.get_by_label("发件身份", exact=True).fill("Test Company")
        sender_box = await page.get_by_label("发件身份", exact=True).bounding_box()
        optout_box = await page.get_by_label("退出说明", exact=True).bounding_box()
        assert sender_box and optout_box and abs(sender_box["width"] - optout_box["width"]) < 2
        assert sender_box["width"] > 500
        await page.get_by_label("发件身份", exact=True).scroll_into_view_if_needed()
        await page.wait_for_timeout(400)
        await page.screenshot(path="data/devchecks/outreach-signature-layout.png")
        await page.get_by_text("署名设置", exact=True).click()
        await page.get_by_role("button", name="AI 起草消息", exact=True).click()
        await expect(page.get_by_label("文案内容", exact=True)).to_have_value(re.compile("Could you share your menu"))
        await expect(page.get_by_label("邮件主题", exact=True)).to_have_value("Menu design collaboration")
        await page.get_by_text("AI 起草依据", exact=True).click()
        await expect(page.get_by_text("结合门店与真实服务，询问菜单负责人", exact=True)).to_be_visible()
        fail_ai = True
        await page.get_by_role("button", name=re.compile("AI 重新起草")).click()
        await expect(page.get_by_text("AI 起草暂不可用，已有消息未修改", exact=True)).to_be_visible()
        await expect(page.get_by_label("文案内容", exact=True)).to_have_value(re.compile("Could you share your menu"))
        fail_ai = False
        await page.get_by_text("AI 起草依据", exact=True).click()
        assert chosen_contact == "email1" and piece["body_text"].endswith(
            "Test Company\nPlease let me know if you would prefer not to hear from us again."
        )
        await page.get_by_role("button", name="预览人工触达", exact=True).click()
        preview = page.get_by_role("dialog", name="确认联系内容")
        await expect(preview).to_contain_text(CONTACT["contact_ref"])
        await expect(preview).to_contain_text(piece["subject"])
        await expect(preview).to_contain_text(piece["body_text"])
        confirm = preview.get_by_role("button", name="确认并准备联系", exact=True)
        await expect(confirm).to_be_disabled()
        await preview.get_by_role("checkbox", name="我已核对收件人和完整内容，确认用于本次联系").check()
        await expect(confirm).to_be_enabled()
        assert not piece["approved"] and state == "preparing"
        await page.screenshot(path=str(output / "detail-workspace-sales.png"), full_page=True, animations="disabled")
        await confirm.click()
        await expect(page.get_by_label("人工触达消息")).to_have_value(piece["body_text"])
        await expect(page.get_by_role("link", name="查看沟通记录", exact=True)).to_have_attribute(
            "href", re.compile(r"^/tasks\?.*task=task1")
        )
        assert state == "pending" and piece["approved"]
        assert sum(path.endswith("/confirm") for _, path, *_ in writes) == 1
        assert all("send" not in path and not path.endswith("/sent") for _, path, *_ in writes)
        state = "replied"
        await page.reload()
        await expect(page.get_by_role("button", name="处理客户回复", exact=True)).to_be_visible()
        await page.screenshot(path=str(output / "detail-workspace-task.png"), full_page=True, animations="disabled")
        fail_menus = True
        await page.reload()
        await expect(page.get_by_text("部分资料未能加载，已读取的结果仍可使用", exact=True)).to_be_visible()
        await expect(
            page.locator("#customer-contacts").get_by_role("link", name=CONTACT["contact_ref"], exact=True)
        ).to_be_visible()
        fail_menus, role = False, "viewer"
        before = len(writes)
        await page.reload()
        await expect(page.get_by_role("button", name="处理客户回复", exact=True)).to_be_enabled()
        await expect(page.get_by_role("button", name="准备触达", exact=True).first).to_be_disabled()
        await page.get_by_role("tab", name="菜单资料", exact=True).click()
        await expect(page.get_by_label("当前菜单", exact=True).first).to_be_enabled()
        assert len(writes) == before
        role, state = "admin", "suppressed"
        await page.reload()
        await expect(page.get_by_text("该客户已停止触达", exact=True)).to_be_visible()
        await expect(page.get_by_role("button", name="预览人工触达", exact=True)).to_have_count(0)
        await expect(page.get_by_label("文案内容")).to_have_count(0)
        assert len(writes) == before
        assert not errors, errors
        await browser.close()
        print(
            "Detail workspace passed: read-only view, website conflict, menu import/versions, "
            "inline contact/draft/inquiry/approval/task, reply, partial failure and viewer"
        )


if __name__ == "__main__":
    asyncio.run(main())
