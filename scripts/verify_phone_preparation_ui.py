"""客户沟通页电话准备回归。拦截全部 API，只预览，不确认、不拨号。"""

import asyncio
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import verify_detail_workspace_ui as fixture
from app.modules.sales import channel_conditions
from playwright.async_api import async_playwright, expect

BASE = os.environ.get("BEACON_UI_URL", "http://localhost:3000").rstrip("/")
OUT = Path("data/devchecks")
LEAD = fixture.ID
CONTACT = "22222222-2222-4222-8222-222222222222"
NUMBER = "+442079460123"
SCRIPT = "Hello, this is Alice from Example Studio. May I ask who looks after your menu?"
DRAFT = "/api/communication/drafts/draft1"
CONDITIONS = f"/api/leads/{LEAD}/contacts/{CONTACT}/conditions"
EXPIRED = "自动准入证据已过期，请重新核验"
DUE = "渠道准入复核已到期"
NEED_SCREENING = "尚未记录本渠道的联系依据，请分别记录 TPS 和 CTPS 的筛查结果，或针对本方的有效来电同意"


async def complete_conditions(page, dialog):
    """走实际表单，只有两份模拟核对记录均完整且人工勾选，才允许保存。"""
    await expect(dialog.get_by_role("radio", name="主动营销电话")).to_be_checked()
    await expect(dialog.get_by_text("AI 补查归属与依据", exact=True)).not_to_be_visible()
    await dialog.get_by_text("待补充依据", exact=True).click()
    await page.locator(".ant-select-item-option").get_by_text("依据已核对", exact=True).click()
    save = dialog.get_by_role("button", name="保存核对结果", exact=True)
    await expect(save).to_be_disabled()
    now = datetime.now(UTC)
    for key in ["TPS", "CTPS"]:
        section = dialog.get_by_role("region", name=f"{key} 筛查", exact=True)
        await section.get_by_label("证据来源／记录编号", exact=True).fill(f"MOCK-{key}-001")
        await section.get_by_label("原文及核对结果", exact=True).fill(f"模拟 {key} 记录，{NUMBER} 未登记")
        await section.locator(".ant-select").click()
        await page.locator(".ant-select-item-option:visible").filter(has_text="查询未登记").last.click()
        for label, days in [("实际核对时间", -1), ("下次复核／依据到期", 7)]:
            field = section.get_by_label(label, exact=True)
            date = (now + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
            await field.fill(date)
            await field.press("Enter")
            await expect(field).to_have_value(date)
    await dialog.get_by_label("本次联系目的与审核说明", exact=True).fill("模拟业务联系，已查两项筛查记录")
    await expect(save).to_be_disabled()
    await dialog.get_by_role("checkbox", name="我已核对上述真实依据及适用范围").check()
    await save.click()
    await expect(dialog).not_to_be_visible()


async def check_case(browser, scenario):
    page = await browser.new_page(viewport={"width": 1500, "height": 1050}, timezone_id="UTC", service_workers="block")
    page.set_default_navigation_timeout(90000)
    errors, events = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    refreshed = False
    record = None
    text = ""

    def conditions():
        return channel_conditions.public(
            SimpleNamespace(
                conditions=record,
                channel=SimpleNamespace(value="phone"),
                eligibility=SimpleNamespace(value="allowed" if record else "unknown"),
            )
        )

    def issues():
        gaps = ["客户或联系方式已被抑制，不能触达"] if scenario == "suppressed" else []
        if not refreshed and not record:
            # 历史接口在没有话术时同时给出四条提醒。
            gaps.extend([EXPIRED, "尚未记录本渠道的联系依据", DUE])
        elif not record:
            gaps.append(NEED_SCREENING)
        if not text:
            gaps.append("请先填写拨打话术" if refreshed else "尚未确认触达消息")
        return gaps

    def context():
        stale = not refreshed and not record
        contact = {
            **fixture.CONTACT,
            "id": CONTACT,
            "channel": "phone",
            "contact_ref": NUMBER,
            "eligibility": "allowed" if record else "unknown",
            "suppressed": scenario == "suppressed",
            "review_due_at": "2025-01-01T00:00:00Z" if stale else None,
            "auto_admission": {
                "method": "manual" if record else ("ai_rules" if scenario == "failure" else "ai"),
                "status": "allowed" if record else "unknown",
                "reason": EXPIRED if stale else ("以当前人工准入结果为准" if record else NEED_SCREENING),
                "needs_refresh": stale,
            },
            "contact_conditions": conditions(),
        }
        piece = {"id": "script1", "body_text": text, "subject": "", "version": 1, "approved": False}
        return {
            "lead": {**fixture.lead(), "name": "Example Cafe"},
            "contacts": [contact],
            "contents": [piece] if text else [],
            "tasks": [],
            "drafts": [],
            "analyses": [],
            "progress": {"status": "preparing"},
        }

    def draft():
        return {
            **fixture.draft(),
            "channel": "phone",
            "purpose": "message",
            "eligibility_id": CONTACT,
            "content_id": "script1" if text else None,
            "context": context(),
            "blockers": issues(),
        }

    async def handle(route):
        nonlocal refreshed, record, text
        req = route.request
        url = urlsplit(req.url)
        path, method = url.path, req.method
        if url.netloc != urlsplit(BASE).netloc:
            return await route.abort()
        if not path.startswith("/api/"):
            return await route.continue_()
        body = req.post_data_json if req.post_data else {}
        if method == "GET" and path in {"/api/auth/me", "/api/outreach-identity", "/api/communication/assignees"}:
            return await fixture.handle(route)
        if method == "GET" and path in {"/api/batches", "/api/mobile/devices", "/api/mobile/notifications"}:
            value = []
        elif path == "/api/communication/revision" and method == "GET":
            value = {"revision": "phone-mock"}
        elif path == "/api/communication/overview" and method == "GET":
            value = {"total": 1, "items": [{**context()["lead"], "progress": {"status": "preparing"}}]}
        elif path == f"/api/communication/leads/{LEAD}" and method == "GET":
            value = context()
        elif path == f"/api/communication/conversations/{LEAD}" and method == "GET":
            value = {"items": [{**context()["contacts"][0], "messages": [], "unread": 0, "archived": False}]}
        elif path == "/api/communication/prepare" and method == "POST":
            assert (
                body["channel"] == "phone" and body["execution_mode"] == "manual" and body["eligibility_id"] == CONTACT
            )
            value = {"items": [{"lead_id": LEAD, "draft": draft()}]}
        elif path == DRAFT and method == "GET":
            events.append("reload")
            value = draft()
        elif path == DRAFT + "/message" and method == "PUT":
            events.append("save")
            text = body["body_text"]
            value = draft()
        elif path == DRAFT + "/preview" and method == "POST":
            events.append("preview")
            value = {
                "preview_hash": "a" * 64,
                "issues": issues(),
                "payload": {"mode": "manual", "to": NUMBER, "from": "", "subject": "", "body": text},
            }
        elif path == f"/api/leads/{LEAD}/auto-admission" and method == "POST":
            events.append("refresh")
            assert parse_qs(url.query) == {"refresh": ["true"], "contact_id": [CONTACT]}, req.url
            if scenario == "failure":
                return await route.fulfill(status=503, json={"detail": "模拟复核暂不可用"})
            refreshed = True
            value = {"ai": {"status": "completed"}}
        elif path == CONDITIONS and method in {"GET", "POST"}:
            if method == "POST":
                events.append("review")
                review = channel_conditions.Review.model_validate(body)
                record = {**review.model_dump(mode="json"), "version": channel_conditions.VERSION}
                assert review.purpose == "business_marketing" and not channel_conditions.missing("phone", record)
            value = conditions()
        else:
            # 不为确认、创建任务或发送提供成功响应。
            errors.append(f"未预期的请求 {method} {path}")
            return await route.fulfill(status=400, json={"detail": errors[-1]})
        await route.fulfill(json=value)

    await page.route("**/*", handle)
    await page.goto(f"{BASE}/tasks?lead={LEAD}")
    await expect(page.get_by_text("准备电话联系", exact=True)).to_be_visible()
    await page.get_by_role("button", name="准备拨打／继续草稿").click()
    script = page.get_by_role("textbox", name="拨打话术", exact=True)
    preview = page.get_by_role("button", name="查看拨打准备", exact=True)
    review = page.get_by_role("button", name="核对电话依据", exact=True)
    dialog = page.get_by_role("dialog", name="核对本次业务联系条件")
    final = page.get_by_role("dialog", name="确认拨打准备")
    await expect(script).to_be_editable()
    if scenario == "failure":
        await script.fill(SCRIPT)
    assert "refresh" not in events
    await preview.click()
    await expect(preview).to_be_enabled()
    await expect(final).not_to_be_visible()
    if scenario == "suppressed":
        await expect(page.get_by_text("该客户已拒收，请勿拨打", exact=True)).to_be_visible()
        await expect(review).not_to_be_visible()
        assert "refresh" not in events
    elif scenario == "failure":
        await expect(review).to_be_enabled()
        await expect(script).to_have_value(SCRIPT)
        await expect(page.get_by_text("自动核验未完成，请人工核对号码归属。", exact=True)).to_be_visible()
        await page.get_by_text("查看检查详情", exact=True).click()
        await expect(page.get_by_text(EXPIRED, exact=True)).to_be_visible()
        await expect(page.get_by_text(DUE, exact=True)).to_have_count(0)
        await preview.click()
        await expect(review).to_be_enabled()
        await review.click()
        await expect(dialog.get_by_text("TPS 筛查", exact=True)).to_be_visible()
        await expect(dialog.get_by_text("CTPS 筛查", exact=True)).to_be_visible()
        assert events.count("refresh") == 1 and text == SCRIPT, events
    else:
        await expect(page.get_by_text("请先核对电话联系依据", exact=True)).to_be_visible()
        await expect(page.locator(".outreach-editor")).to_contain_text(re.compile("TPS.*CTPS", re.S))
        fill_script = page.get_by_role("button", name="请先填写拨打话术", exact=True)
        await expect(fill_script).to_be_visible()
        for old in [EXPIRED, DUE, "尚未确认触达消息"]:
            await expect(page.get_by_text(old, exact=True)).not_to_be_visible()
        assert events == ["preview", "refresh", "reload", "preview"], events
        await page.locator(".outreach-editor").screenshot(
            path=OUT / "phone-preparation-missing.png", animations="disabled"
        )
        await fill_script.click()
        await expect(script).to_be_focused()
        await script.fill(SCRIPT)
        await expect(fill_script).not_to_be_visible()
        await expect(review).to_be_visible()
        await preview.click()
        await expect(review).to_be_enabled()
        await review.click()
        await complete_conditions(page, dialog)
        assert events.count("review") == 1
        await expect(script).to_have_value(SCRIPT)
        await expect(final).not_to_be_visible()
        await preview.click()
        await expect(final).to_be_visible()
        await expect(final).to_contain_text(NUMBER)
        await expect(final).to_contain_text(SCRIPT)
        await expect(final.get_by_role("checkbox")).not_to_be_checked()
        await expect(final.get_by_role("button", name="确认并准备拨打", exact=True)).to_be_disabled()
        await final.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
        await expect(final).to_have_css("opacity", "1")
        await final.screenshot(path=OUT / "phone-preparation-preview.png", animations="disabled")
        assert events.count("refresh") == 1 and text == SCRIPT, events
    assert not errors, errors
    await page.close()


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    expect.set_options(timeout=15000)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome", headless=True)
        for scenario in ["expired", "failure", "suppressed"]:
            await check_case(browser, scenario)
        await browser.close()
    print("电话准备回归通过，已覆盖过期复核、人工筛查、话术保留、复核失败与拒收。仅使用模拟接口，未确认或拨打。")


if __name__ == "__main__":
    asyncio.run(main())
