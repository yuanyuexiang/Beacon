"""销售线索浏览器回归。仅使用虚构门店和拦截的 API，任何未声明请求均视为出错。"""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect

ROOT = os.environ.get("BEACON_UI_BASE", "http://localhost:3000")
OUT = Path("data/devchecks")
NAMES = ["North Pier Kitchen", "Birch & Bay", "Firth Oven", "Lime & Rye", "Kettle House", "Cove Supper", "Blue", "Hill"]


def record(key, channel, address, enabled=True):
    return dict(
        id=key,
        channel=channel,
        contact_ref=address,
        contact_source="官网联系页",
        contact_collected_at="2026-12-29T01:02:03Z",
        selectable=enabled,
        recommended=key == "main",
        reason=None if enabled else "该联系方式已拒收或退订",
    )


def store(i, contacts, status="found", progress="not_started"):
    return dict(
        id=str(i),
        name=NAMES[i],
        source_key=f"fsa:{i}",
        postcode=f"AB1{i} 1XX",
        website=None,
        assigned_to="alice" if i in [0, 1] else None,
        screening_class="unchecked",
        contact_count=len(contacts),
        communication_progress=dict(
            status=progress, last_contact_at="2026-12-28T02:03:04Z" if progress == "replied" else None
        ),
        list_summary=dict(
            menu_status="missing",
            channels=[r["channel"] for r in contacts],
            contacts=contacts,
            contact_state=status,
            needs_lookup=status in ["partial", "failed", "unsearched"],
            activity_times=dict(contacts="2026-12-29T00:00:00Z"),
        ),
    )


def touch_records(rows):
    now = datetime.now(UTC)
    older = (now - timedelta(days=5)).isoformat()
    recent = (now - timedelta(minutes=25)).isoformat()
    email = dict(
        channel="email",
        result="submitted",
        at=older,
        task_id="mail",
        contact_id="recipient",
        contact_ref="sales@example.org",
        operator="alice",
        source="手机 Thunderbird",
    )
    reply = dict(
        channel="whatsapp",
        result="replied",
        at=recent,
        task_id=None,
        contact_id="whatsapp-contact",
        contact_ref="+441632960128",
        operator="alice",
        source="手机通知",
    )
    rows[1]["communication_progress"].update(
        touchpoints=[reply, email],
        touched_channels=["whatsapp", "email"],
        contact_id="whatsapp-contact",
        last_contact_at=recent,
        last_reply_at=recent,
    )
    rows[2]["communication_progress"].update(
        status="waiting_reply",
        touchpoints=[dict(email, at=recent, task_id="fresh")],
        touched_channels=["email"],
        task_id="fresh",
        last_contact_at=recent,
    )
    rows[3]["communication_progress"].update(
        status="follow_due",
        touchpoints=[email],
        touched_channels=["email"],
        task_id="mail",
        unanswered_over_3d=True,
        unanswered_days=5,
        last_contact_at=older,
    )
    rows[4]["communication_progress"].update(
        status="send_unknown",
        unknown_channels=["whatsapp"],
        touched_channels=["email"],
        touchpoints=[dict(reply, result="unknown", source="手机助手"), email],
        unanswered_over_3d=True,
        last_contact_at=older,
    )


async def verify_touch_controls(page, button, row, queries):
    await expect(row(2)).to_contain_text("等待回复")
    await expect(row(2)).to_contain_text("已提交发送")
    await expect(row(2)).not_to_contain_text("处理执行异常")
    await expect(row(3)).to_contain_text("待跟进")
    await expect(row(3)).to_contain_text("5 天未回复")
    await expect(row(1).get_by_role("img", name="已用渠道 WhatsApp、邮件")).to_be_visible()
    await expect(row(4)).to_contain_text("核对发送结果")
    trigger = row(1).get_by_role("button", name="查看渠道明细")
    dialog = page.get_by_role("dialog", name="各渠道最近记录")
    await trigger.click()
    await expect(dialog).to_contain_text("WhatsApp")
    await expect(dialog).to_contain_text("手机 Thunderbird")
    await expect(dialog).to_contain_text("sales@example.org")
    history = await dialog.get_by_role("link", name="查看完整沟通记录").get_attribute("href")
    assert parse_qs(urlsplit(history).query)["contact"] == ["whatsapp-contact"]
    await page.wait_for_timeout(350)
    await page.screenshot(path=OUT / "sales-touch-details.png", animations="disabled")
    await page.keyboard.press("Escape")
    await expect(dialog).not_to_be_visible()

    await page.get_by_role("button", name="触达筛选").click()
    for key, label in [("触达情况", "超过 3 天未回复"), ("已用渠道", "邮件"), ("未用渠道", "WhatsApp")]:
        await page.get_by_role("combobox", name=key, exact=True).click()
        # 等待本次展开的选项就位，避免命中上一项下拉层的退场动画。
        option = page.locator(".ant-select-dropdown:visible").get_by_text(label, exact=True)
        await expect(option).to_be_in_viewport(ratio=0.8)
        await option.click()
        await expect(page.locator(".ant-select-dropdown:visible")).to_have_count(0)
    await button("应用筛选").click()
    await expect(row(3)).to_be_visible()
    await expect(row(4)).to_have_count(0)
    await expect(page.locator("tr[data-row-key]")).to_have_count(1)
    args = {"touch_state": "overdue", "touch_channel": "email", "untouched_channel": "whatsapp"}
    assert args.items() <= queries[-1].items()
    tags = page.get_by_role("group", name="当前触达条件")
    await expect(tags).to_contain_text("未用渠道 · WhatsApp")
    follow = await row(3).get_by_role("link", name="继续跟进").get_attribute("href")
    params = parse_qs(urlsplit(follow).query)
    assert params["task"] == ["mail"]
    back = params["returnTo"][0]
    assert all(parse_qs(urlsplit(back).query)[k] == [v] for k, v in args.items())
    await page.screenshot(path=OUT / "sales-touch-filter.png", animations="disabled")
    await page.goto(ROOT + back)
    await expect(row(3)).to_be_visible()
    await expect(row(4)).to_have_count(0)
    await tags.locator(".ant-tag").filter(has_text="未用渠道").locator(".ant-tag-close-icon").click()
    await expect(row(4)).to_be_visible()
    await button("重置筛选").click()
    await expect(tags).to_have_count(0)
    await expect(row(1)).to_be_visible()
    await page.get_by_role("button", name="常用视图").click()
    await page.get_by_text("已发邮件 · 未用 WhatsApp · 超过 3 天未回复", exact=True).click()
    await expect(row(3)).to_be_visible()
    await expect(row(4)).to_have_count(0)
    assert args.items() <= queries[-1].items() and queries[-1]["sort"] == "follow_up"


async def main():
    OUT.mkdir(exist_ok=True, parents=True)
    rows = [
        store(
            0,
            [
                record("main", "email", "hello@pier.example"),
                record("phone", "phone", "01632 960 102"),
                record("second", "email", "team@pier.example"),
                record("profile", "facebook", "https://www.facebook.com/pier.example"),
            ],
        ),
        store(1, [record("other", "phone", "01632 960 128")], "partial", "replied"),
        store(2, [], "unsearched"),
        store(3, [], "empty"),
        store(4, [], "failed"),
        store(5, [record("stop", "email", "hi@cove.example", False)], "found", "suppressed"),
        store(6, [], "unsearched"),
        store(7, [], "unsearched"),
    ]
    touch_records(rows)
    rows[0]["list_summary"]["scan_kind"] = "source"
    rows[0]["list_summary"]["contacts"][0]["contact_source"] = "Overture"
    rows[0]["list_summary"]["contacts"][1]["contact_source"] = "Google Places"
    for i in [6, 7]:
        rows[i]["website"] = f"https://store{i}.example"
        rows[i]["list_summary"]["scan_kind"] = "source"
    rows[6]["list_summary"].update(unconfirmed_phones=["+441632960111", "+441632960112"], unconfirmed_sources=2)
    history = dict(
        id="sync",
        phase="sync",
        status="completed",
        scope="batch",
        scope_count=len(rows),
        step=2,
        steps=["overture", "google_sync"],
        finished_at="2026-12-30T07:12:34Z",
        results=[{}, {"source_contacts_created": 4, "source_phones_held": 2}],
    )
    supports_touch = True
    role = "admin"
    member_rows = rows[:2]
    errors, writes, queries = [], [], []

    async def handle(route):
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        if req.method != "GET":
            writes.append((path, req.post_data_json))
        if path.startswith("/api/avatars/"):
            await route.fulfill(status=204)
            return
        if path == "/api/auth/me":
            result = dict(
                id=role, username="alice" if role == "member" else "admin", role=role, must_change_password=False
            )
        elif path == "/api/communication/today":
            result = {}
        elif path == "/api/batches/Aberdeen/summary":
            # 仪表盘读取不到统计时，选店和进入我的门店仍可用。
            result = None
        elif path == "/api/batches":
            result = [
                dict(
                    id="1",
                    batch_key="Aberdeen",
                    country="GB",
                    region="Aberdeen City",
                    source_name="fsa",
                    candidate_count=len(rows),
                )
            ]
        elif path.endswith("/workflow"):
            result = None
        elif path.endswith("/enrichment-history"):
            result = [history]
        elif path in ["/api/communication/assignees", "/api/mobile/devices"]:
            result = []
        elif path == "/api/outreach-identity":
            result = dict(sender_identity="Demo", opt_out_text="Opt out")
        elif path in ["/api/leads", "/api/leads/selection"]:
            queries.append(params)
            visible = member_rows if role == "member" else rows
            if path.endswith("/selection"):
                visible = [r for r in visible if r["id"] in req.post_data_json["lead_ids"]]
            matches = visible
            if params.get("channel"):
                matches = [r for r in matches if params["channel"] in r["list_summary"]["channels"]]
            if params.get("q"):
                matches = [r for r in matches if params["q"] in str(r)]
            if params.get("follow_up") == "uncontacted":
                matches = [r for r in matches if r["communication_progress"]["status"] == "not_started"]
            if supports_touch:
                if params.get("touch_state") == "overdue":
                    matches = [r for r in matches if r["communication_progress"].get("unanswered_over_3d")]
                if channel := params.get("touch_channel"):
                    matches = [r for r in matches if channel in r["communication_progress"].get("touched_channels", [])]
                if unused := params.get("untouched_channel"):
                    matches = [
                        r
                        for r in matches
                        if unused not in r["communication_progress"].get("touched_channels", [])
                        and unused not in r["communication_progress"].get("unknown_channels", [])
                    ]
            stats = dict(
                total=len(matches),
                recorded=sum(bool(r["contact_count"]) for r in matches),
                selectable=sum(any(c["selectable"] for c in r["list_summary"]["contacts"]) for r in matches),
                pending=sum(r["list_summary"]["needs_lookup"] for r in matches),
            )
            if params.get("contact_state") == "pending":
                matches = [r for r in matches if r["list_summary"]["needs_lookup"]]
            result = dict(
                items=matches,
                touch_filters_supported=supports_touch,
                offset=0,
                matching_ids=[r["id"] for r in matches],
                all_ids=[r["id"] for r in visible],
                owners=["alice"],
                stats=dict(total=len(visible), website=0, candidate=0, unchecked=len(visible)),
                contact_stats=stats,
            )
        elif path == "/api/leads/contacts.csv":
            await route.fulfill(content_type="text/csv", body="name,email\nNorth Pier Kitchen,hello@pier.example\n")
            return
        elif path == "/api/communication/leads/0":
            result = dict(
                lead=rows[0],
                contacts=rows[0]["list_summary"]["contacts"],
                progress=dict(status="not_started"),
                tasks=[],
                drafts=[],
                contents=[],
                analyses=[],
            )
        elif path == "/api/communication/prepare":
            result = dict(items=[dict(lead_id="0", existing_task=dict(id="sample"))])
        else:
            errors.append((req.method, path))
            await route.abort()
            return
        await route.fulfill(content_type="application/json", body=json.dumps(result))

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1470, "height": 970})
        await page.route("**/api/**", handle)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(6000)

        def button(name):
            return page.get_by_role("button", name=name, exact=True)

        def row(i):
            return page.locator(f'tr[data-row-key="{i}"]')

        await page.goto(ROOT + "/")
        await expect(page.get_by_role("link", name="从门店池选店")).to_have_attribute("href", "/directory")
        hero = page.locator(".beacon-hero")
        await expect(hero.locator(".beacon-hero-kicker")).to_have_text("DASHBOARD")
        await page.goto(ROOT + "/leads")
        await expect(hero.get_by_role("heading", name="销售线索")).to_be_visible()
        await expect(hero.locator(".beacon-hero-kicker")).to_have_text("LEADS")
        await expect(row(0)).to_contain_text("hello@pier.example")
        await expect(page.locator(".sales-counters .beacon-stat button")).to_have_count(4)
        await expect(page.locator(".sales-counters button[aria-pressed=true]")).to_contain_text("当前门店")
        await page.screenshot(path=OUT / "sales-workspace-all.png", animations="disabled")
        await verify_touch_controls(page, button, row, queries)
        supports_touch = False
        await page.reload()
        await expect(page.get_by_text("当前服务不支持触达筛选", exact=False)).to_be_visible()
        await expect(page.locator("tr[data-row-key]")).to_have_count(0)
        supports_touch = True
        await page.goto(ROOT + "/leads?batch=Aberdeen")
        await expect(row(0)).to_contain_text("hello@pier.example")
        await expect(row(0)).to_contain_text("01632 960 102")
        await expect(row(0)).to_contain_text("来源已同步")
        await expect(page.locator(".enrichment-summary")).to_contain_text("本轮新增联系方式 4 项，2 个号码待核对")
        await expect(row(6)).to_contain_text("待核对电话")
        await expect(row(6)).to_contain_text("+441632960111")
        await expect(row(6)).not_to_contain_text("尚未查找")
        await expect(row(6)).not_to_contain_text("选择联系方式")
        await expect(row(7)).to_contain_text("来源未提供联系方式，可查官网")
        await expect(row(1)).to_contain_text("部分页面失败")
        await expect(row(2)).to_contain_text("尚未查找")
        await expect(row(3)).to_contain_text("已查未找到")
        await expect(row(4)).to_contain_text("读取失败")
        for w in [1470, 1080, 768, 390]:
            await page.set_viewport_size({"width": w, "height": 970})
            await page.wait_for_timeout(330)
            assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth"), w
            assert await hero.evaluate("""
                el => {
                  const box = el.getBoundingClientRect();
                  return [...el.querySelectorAll('h1,button,a')].every(item => {
                    const rect = item.getBoundingClientRect();
                    return rect.left >= box.left && rect.right <= box.right && rect.bottom <= box.bottom;
                  });
                }
            """), w
            if w == 390:
                first = row(0).locator(".sales-values")
                await expect(first).to_contain_text("hello@pier.example")
                bounds = await first.bounding_box()
                assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= w
                await button("更多筛选").click()
                await expect(page.get_by_role("combobox", name="联系方式渠道")).to_be_visible()
                await expect(page.get_by_role("button", name="触达筛选")).to_be_visible()
                await button("收起筛选").click()
                await expect(page.get_by_role("button", name="触达筛选")).not_to_be_visible()
                await row(1).get_by_role("button", name="查看渠道明细").click()
                details = page.get_by_role("dialog", name="各渠道最近记录")
                await expect(details).to_be_visible()
                await page.wait_for_timeout(350)
                bounds = await details.bounding_box()
                assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= w
                await page.screenshot(path=OUT / "sales-touch-mobile.png", animations="disabled")
                await page.keyboard.press("Escape")
                await page.evaluate("scrollTo(0, 0)")
            await page.screenshot(path=OUT / f"sales-workspace-{w}.png", animations="disabled")
        await page.set_viewport_size({"width": 1470, "height": 970})
        dialog = page.get_by_role("dialog")
        await button("查看候选号码").click()
        await expect(dialog).to_contain_text("+441632960112")
        await expect(dialog.locator('a[href^="tel:"]')).to_have_count(0)
        await expect(dialog.get_by_role("button", name="准备消息")).to_have_count(0)
        await dialog.locator(".ant-drawer-close").click()
        await button("全部 4 项").click()
        await expect(dialog).to_contain_text("Google Places")
        await expect(dialog).to_contain_text("team@pier.example")
        await button("下一家").click()
        await expect(dialog).to_contain_text("Birch & Bay")
        await button("上一家").click()
        await expect(dialog).to_contain_text("team@pier.example")
        await page.wait_for_timeout(380)
        await page.screenshot(path=OUT / "sales-contact-side.png", animations="disabled")
        assert not writes
        await (
            dialog.locator("section")
            .filter(has_text="team@pier.example")
            .get_by_role("button", name="准备消息")
            .click()
        )
        await expect(dialog).to_contain_text("查看任务与会话")
        assert len(writes) == 1 and writes[0][0] == "/api/communication/prepare"
        assert writes[0][1]["eligibility_id"] == "second" and writes[0][1]["lead_ids"] == ["0"]
        await dialog.locator(".ant-drawer-close").click()
        await row(5).get_by_text("查看联系方式", exact=True).click()
        await expect(dialog).to_contain_text("已拒收")
        await expect(dialog.get_by_text("准备消息", exact=True)).to_have_count(0)
        await dialog.locator(".ant-drawer-close").click()
        await button("查找联系方式").click()
        await expect(dialog.get_by_text("当前筛选结果 8 家", exact=True)).to_be_visible()
        await expect(dialog.get_by_role("button", name="开始筛选与联系方式")).to_be_disabled()
        await dialog.locator(".ant-drawer-close").click()
        await page.locator(".sales-counters button").filter(has_text="待补查").click()
        await expect(row(0)).to_have_count(0)
        await expect(row(2)).to_be_visible()
        await expect(page.locator(".sales-counters button[aria-pressed=true]")).to_contain_text("待补查")
        await button("查找联系方式").click()
        await dialog.get_by_role("radio", name="当前筛选结果 5 家").check()
        await expect(dialog.get_by_role("button", name="开始筛选与联系方式 · 5 家")).to_be_enabled()
        await dialog.locator(".ant-drawer-close").click()
        await button("重置筛选").click()
        search = page.get_by_label("搜索门店或联系方式")
        await search.fill("team@pier")
        await search.press("Enter")
        await expect(row(0)).to_contain_text("team@pier.example")
        await page.get_by_role("button", name="常用视图").click()
        await page.get_by_text("有邮箱 · 未联系", exact=True).click()
        await expect(row(0)).to_contain_text("hello@pier.example")
        assert queries[-1]["channel"] == "email" and queries[-1]["follow_up"] == "uncontacted"
        await page.get_by_role("button", name="常用视图").click()
        await page.get_by_text("保存与管理视图", exact=True).click()
        await page.get_by_label("视图名称").fill("今日开发")
        await button("保存当前筛选").click()
        await expect(page.get_by_role("button", name="今日开发")).to_be_visible()
        await row(0).get_by_role("checkbox").check()
        await page.get_by_role("button", name="更多操作").click()
        await button("导出联系方式").click()
        async with page.expect_download() as download:
            await button("导出 1 家").click()
        assert (await download.value).suggested_filename.endswith(".csv")
        assert writes[-1] == ("/api/leads/contacts.csv", {"lead_ids": ["0"]})
        await page.evaluate(
            """sessionStorage.setItem("beacon-pool:admin:demo",JSON.stringify({batch:"Aberdeen",ids:["1","2"]}))"""
        )
        history["results"] = [{}, {"synced": 2}]
        await page.goto(ROOT + "/leads?batch=Aberdeen&subset=demo")
        await expect(page.locator(".enrichment-summary")).to_contain_text("本轮未记录新增联系方式数量")
        await expect(row(1)).to_be_visible()
        await expect(row(0)).to_have_count(0)
        assert writes[-1] == ("/api/leads/selection", {"lead_ids": ["1", "2"]})
        count = len(queries)
        await page.goto(ROOT + "/leads?batch=Aberdeen&subset=expired")
        await expect(page.get_by_text("选店范围已失效", exact=False)).to_be_visible()
        assert len(queries) == count
        role = "member"
        await page.goto(ROOT + "/")
        await expect(page.get_by_role("link", name="从门店池选店")).to_have_count(0)
        await page.get_by_role("link", name="我的门店", exact=True).click()
        await expect(hero.get_by_role("heading", name="我的门店")).to_be_visible()
        await expect(hero.locator(".beacon-hero-kicker")).to_have_text("MY STORES")
        await expect(row(0)).to_be_visible()
        await expect(row(2)).to_have_count(0)
        assert "batch_key" not in queries[-1] and queries[-1]["owner_view"] == "mine"
        await expect(button("分配门店")).to_have_count(0)
        assert len(writes) == 3 and not errors, (writes, errors)
        await page.screenshot(path=OUT / "sales-member.png", animations="disabled")
        await button("全部 4 项").click()
        await expect(dialog).to_contain_text("team@pier.example")
        member_rows.pop(0)
        await page.evaluate("window.dispatchEvent(new Event('focus'))")
        await expect(row(0)).to_have_count(0)
        await expect(row(1)).to_be_visible()
        await expect(dialog).to_have_count(0)
        assert len(writes) == 3 and not errors, (writes, errors)
        # 在批量入口只准备手机邮件草稿，不预览、不确认，也不切换至 Gmail 服务。
        role = "admin"
        await page.goto(ROOT + "/leads?batch=Aberdeen")
        await row(0).get_by_role("checkbox").check()
        await row(1).get_by_role("checkbox").check()
        await button("准备触达").click()
        await button("继续准备 2 家").click()
        preparation = page.get_by_role("dialog", name="准备触达 · 2 家")
        await expect(preparation.get_by_text("手机邮件", exact=True)).to_be_visible()
        await preparation.get_by_role("button", name="准备选中客户").click()
        await expect(preparation.get_by_text("查看任务与会话", exact=True)).to_be_visible()
        assert len(writes) == 4 and not errors, (writes, errors)
        path, payload = writes[-1]
        assert path == "/api/communication/prepare" and set(payload["lead_ids"]) == {"0", "1"}
        assert payload["execution_mode"] == "mobile" and payload["channel"] == "email"
        await browser.close()
        print("PASS: touch history and filters, contacts, suppression, range, views, export, subset, role and layout")


if __name__ == "__main__":
    asyncio.run(main())
