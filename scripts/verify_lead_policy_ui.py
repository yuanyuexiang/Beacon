"""策略设置浏览器回归：所有 API 模拟，不写实际数据或调用外部服务。"""

import asyncio
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

saved = {
    "version": "v1",
    "chain_action": "review",
    "institution_action": "review",
    "cafe_action": "keep",
    "pub_action": "keep",
    "brand_action": "review",
    "chain_names": ["Starbucks"],
    "institution_words": ["college"],
    "google_mode": "needed",
    "stale_days": 90,
}
places = {"source": "environment", "version": None}
places_calls = []
writes = []
errors = []


async def handle(route):
    global saved
    path = urlsplit(route.request.url).path
    status = 200
    if path == "/api/auth/me":
        data = {"id": "ui", "username": "ui-test", "role": "admin", "display_name": None, "must_change_password": False}
    elif path == "/api/google-places/settings":
        if route.request.method == "PUT":
            body = route.request.post_data_json
            assert body == {"key": "sample-customer-key-0001", "version": None}
            places_calls.append("save")
            places.update(source="web", version="v1")
        data = places
    elif path == "/api/google-places/settings/test":
        assert route.request.post_data_json == {"key": "sample-customer-key-0001"}
        places_calls.append("test")
        data = {"ok": True}
    elif path == "/api/lead-policy":
        if route.request.method == "PUT":
            body = route.request.post_data_json
            assert body["version"] == saved["version"]
            writes.append(body)
            saved = {**body, "version": "v2"}
        data = saved
    else:
        # 与邮件／社媒服务保持脱离，绝不访问真实服务。
        status, data = 503, {"detail": "UI fixture: service disabled"}
    await route.fulfill(status=status, content_type="application/json", body=json.dumps(data))


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1440, "height": 1100})
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.route("**/api/**", handle)
        await page.goto(os.environ.get("BEACON_UI_BASE", "http://localhost:3000") + "/settings?section=screen")
        card = page.locator(".ant-card").filter(has=page.get_by_text("客户筛选与准入", exact=True))
        await expect(card.get_by_role("button", name="保存策略")).to_be_enabled()
        await expect(card).to_contain_text("咖啡馆／面包店／Deli")
        await expect(card).to_contain_text("Google 优先：首次、过期或异常时查询")
        await page.get_by_role("navigation", name="设置分类").get_by_role("button", name="数据补充 来源查询与结果复用", exact=True).click()
        connection = page.locator(".ant-card").filter(has=page.get_by_text("Google Places", exact=True))
        await expect(connection.get_by_text("使用服务器配置")).to_be_visible()
        key = connection.get_by_label("Google Places API Key", exact=True)
        await expect(key).to_have_attribute("type", "password")
        await key.fill("sample-customer-key-0001")
        await connection.get_by_role("button", name="测试新 Key").click()
        await expect(connection.get_by_text("新 Key 测试通过，可以保存。")).to_be_visible()
        await connection.get_by_role("button", name="验证并保存").click()
        await expect(connection.get_by_text("使用网页配置")).to_be_visible()
        await expect(key).to_have_value("")
        assert places_calls == ["test", "save"]
        assert not writes
        card = page.locator(".ant-card").filter(has=page.get_by_text("数据补充", exact=True))
        await expect(card.get_by_label("每个任务最多 API 尝试次数")).to_have_count(0)
        await card.get_by_label("来源数据复用天数").fill("30")
        await page.get_by_role("navigation", name="设置分类").get_by_role("button", name=re.compile("客户筛选与准入")).click()
        card = page.locator(".ant-card").filter(has=page.get_by_text("客户筛选与准入", exact=True))
        await (
            card.locator(".ant-form-item")
            .filter(has=page.get_by_text("咖啡馆／面包店／Deli", exact=True))
            .locator(".ant-select-selector")
            .click()
        )
        await page.get_by_title("标记待复核，继续研究", exact=True).last.click()
        await card.get_by_role("button", name="保存策略").click()
        await page.get_by_text("策略已保存，新任务生效", exact=True).wait_for()
        assert "google_request_limit" not in writes[-1] and writes[-1]["stale_days"] == 30
        assert writes[-1]["cafe_action"] == "review"
        await page.get_by_role("navigation", name="设置分类").get_by_role("button", name=re.compile("数据补充")).click()
        await page.reload()
        await expect(page.get_by_label("每个任务最多 API 尝试次数")).to_have_count(0)
        await expect(page.get_by_label("来源数据复用天数")).to_have_value("30")
        await expect(page.get_by_role("button", name="保存策略", exact=True)).to_be_enabled()
        await expect(connection.get_by_role("button", name="测试当前连接")).to_be_enabled()
        await page.screenshot(path="data/devchecks/lead-policy-settings.png", full_page=True, animations="disabled")
        assert not errors, errors
        print(json.dumps({"saved_and_reloaded": True, "page_errors": errors, "real_api_calls": 0}))
        await browser.close()


Path("data/devchecks").mkdir(parents=True, exist_ok=True)
asyncio.run(main())
