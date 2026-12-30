"""本地生产界面回归：拦截全部 API 使用脱敏夹具，不写真实名单、不访问外部数据服务。

仓库根目录运行：
uv run --project apps/api --extra maps-worker python scripts/verify_list_workflows_ui.py
需 localhost:3000 已运行并安装本机 Chrome；截图保存在受控 data/devchecks/。
"""

import asyncio
import copy
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect

batches = []
tasks = {}
leads = {}
requests = []
advances = []
errors = []
history = []
runs = {}
cancel_fail_once = True
fail_overture = True
hold = False
release = asyncio.Event()


def make_task(key, body):
    task = {
        "id": f"task-{len(tasks)}-{len(requests)}",
        "batch_id": key,
        "kind": body["kind"],
        "status": "pending",
        "step": 0,
        "steps": (
            ["google_sync", "screen", "contacts"]
            if body.get("phase") == "review"
            else (["pool"] if body["kind"] != "enrich" else []) + ["overture", "google_sync"]
        ),
        "params": {**body, "seed": None},
        "results": [],
        "error": None,
    }
    if body.get("phase") == "email_backfill":
        task["steps"] = ["email_backfill"]
    tasks[key] = task
    return task


async def handle(route):
    global cancel_fail_once
    request = route.request
    path = urlsplit(request.url).path
    body = (
        request.post_data_json
        if request.method == "POST" and request.headers.get("content-type", "").startswith("application/json")
        else None
    )
    requests.append((request.method, path, body))
    status = 200
    if path == "/api/auth/me":
        result = {
            "id": "ui",
            "username": "ui-test",
            "role": "admin",
            "display_name": None,
            "must_change_password": False,
        }
    elif path == "/api/outreach-identity":
        result = {
            "sender_identity": "UI Test",
            "opt_out_text": "Please let me know if you would prefer not to hear from us again.",
        }
    elif path.endswith("/enrichment-history"):
        result = history if path == "/api/batches/ui-workflow/enrichment-history" else []
    elif path.startswith("/api/runs/") and request.method == "GET":
        result = runs[path.split("/")[-1]]
    elif path == "/api/directory/regions":
        result = [
            {
                "id": 277,
                "name": "Adur",
                "region": "South East",
                "count": 464,
                "pool_count": 3,
                "last_success_at": "2026-10-15T00:00:00Z",
                "type_versions": {"1": {}, "7843": {}, "7844": {}},
            }
        ]
    elif path == "/api/batches" and request.method == "GET":
        result = batches
    elif path in ["/api/batches", "/api/lists"]:
        batch = {**body, "id": body["batch_key"], "candidate_count": 0}
        batches.insert(0, batch)
        leads[body["batch_key"]] = []
        result = (
            {"batch": batch, "workflow": make_task(body["batch_key"], body["workflow"])}
            if path == "/api/lists"
            else batch
        )
        status = 201
    elif path == "/api/leads":
        query = parse_qs(urlsplit(request.url).query)
        assert query.get("paged") == ["true"]
        key = query.get("batch_key", [None])[0]
        all_rows = leads.get(key, []) if key else [row for stores in leads.values() for row in stores]
        rows = [
            row
            for row in all_rows
            if query.get("missing") != ["email"] or "email" not in row.get("list_summary", {}).get("channels", [])
        ]
        result = {
            "items": rows,
            "all_ids": [row["id"] for row in all_rows],
            "matching_ids": [row["id"] for row in rows],
            "owners": [],
            "offset": 0,
            "stats": {
                "total": len(all_rows),
                "website": sum(bool(r["website"]) for r in all_rows),
                "candidate": 0,
                "unchecked": len(all_rows),
            },
        }
    elif "/workflow" in path:
        key = path.split("/")[3]
        if request.method == "GET":
            result = tasks.get(key)
        elif path.endswith("/workflow"):
            result = make_task(key, body)
            status = 201
        elif path.endswith("/cancel"):
            if cancel_fail_once:
                cancel_fail_once = False
                status, result = 409, {"detail": "这份名单正在处理，请稍后查看进度"}
            else:
                tasks[key]["status"] = "cancelled"
                result = tasks[key]
        elif path.endswith("/resume"):
            t = tasks[key]
            t["params"]["background"] = True
            t["status"] = "pending"
            result = copy.deepcopy(t)
            asyncio.create_task(background(key))
        else:
            raise AssertionError(path)
    elif path == "/api/imports":
        result = {"created_count": 1, "linked_count": 0, "error_count": 0}
    else:
        raise AssertionError(path)
    await route.fulfill(status=status, content_type="application/json", body=json.dumps(result))


async def background(key):
    global fail_overture
    while tasks[key]["status"] in ("pending", "running"):
        t = tasks[key]
        stage = t["steps"][t["step"]]
        advances.append((key, t["id"], stage))
        if hold:
            t["status"] = "running"
            await release.wait()
        if t["status"] == "cancelled":
            return
        if stage == "overture" and fail_overture:
            fail_overture = False
            t.update(status="failed", error="模拟网络中断；已保存检查点")
        else:
            if stage == "pool":
                previous = len(leads[key])
                count = 3 if not previous else 2
                leads[key] += [
                    {
                        "id": str(i),
                        "source_key": f"fsa:{i}",
                        "name": f"Restaurant {i}",
                        "postcode": "BN1",
                        "website": None,
                        "screening_class": "unchecked",
                        "entity_status": "unknown",
                        "contact_count": 0,
                        "business_type_id": 1,
                    }
                    for i in range(previous, previous + count)
                ]
                for b in batches:
                    if b["batch_key"] == key:
                        b["candidate_count"] = len(leads[key])
                r = {
                    "fetched": previous + count,
                    "already_in_list": previous,
                    "pool": count,
                    "selected": count,
                    "created": count,
                    "linked": 0,
                }
            elif stage == "overture":
                r = {
                    "leads": len(leads[key]),
                    "matched": 2,
                    "website_set": 2,
                    "phone_found": 1,
                }
            elif stage == "google_sync":
                r = {
                    "synced": 2,
                    "retry": 1,
                    "remaining": 1,
                    "done": True,
                    "note": "Google quota; list available",
                    "source_contacts_created": 2,
                    "source_phones_held": 1,
                }
            elif stage == "screen":
                r = {"counts": {"unchecked": len(leads[key])}}
            elif stage == "email_backfill":
                ids = t["params"]["lead_ids"]
                single = len(ids) == 1
                run_id = "run-" + t["id"]
                totals = {
                    "total": 1 if single else 3,
                    "emails_added": 2 if single else 1,
                    "stores_added": 1,
                    "skipped": 0 if single else 1,
                    "read_complete": 1 if single else 2,
                    "pending": 0,
                    "running": 0,
                    "failed": 0,
                }
                r = {"run_id": run_id, "scope_count": len(ids), "totals": totals}
                lead = leads[key][0 if single else 1]
                assert lead["id"] in ids
                lead.update(contact_count=1, list_summary={"menu_status": "missing", "channels": ["email"]})
                runs[run_id] = {
                    "totals": totals,
                    "jobs": [
                        {
                            "id": run_id + "-1",
                            "lead_id": lead["id"],
                            "step": "contacts",
                            "status": "succeeded",
                            "contact_result": {"recorded": totals["emails_added"]},
                        }
                    ],
                }
                history.insert(
                    0,
                    {
                        **t,
                        "status": "completed",
                        "operator": "ui-test",
                        "phase": stage,
                        "scope": "selected",
                        "scope_count": r["scope_count"],
                        "step": 1,
                        "results": [r],
                        "created_at": "2026-12-30T01:01:00Z",
                        "finished_at": "2026-12-30T01:02:00Z",
                    },
                )
            else:
                r = {
                    "totals": {
                        "succeeded": 2,
                        "failed": 0,
                        "pending": 0,
                        "running": 0,
                    }
                }
            t["results"] = t["results"][: t["step"]] + [r]
            t["step"] += 1
            t.update(
                status="completed" if t["step"] == len(t["steps"]) else "pending",
                error=None,
            )
        await asyncio.sleep(0.05)


async def more_actions(page):
    menu = page.get_by_role("button", name=re.compile("^更多操作"))
    if await menu.get_attribute("aria-expanded") != "true":
        await menu.click()


async def verify_email_backfill(page):
    """已勾选与明确选择整份名单分别建任务，验证筛选和关闭重开均不会自动扩大范围。"""
    key = "ui-workflow"
    endpoint = f"/api/batches/{key}/workflow"
    first_request = len(requests)
    before = len(advances)
    for item in leads[key][:-1]:
        item["website"] = f"https://restaurant-{item['id']}.example"
        item["list_summary"] = {"menu_status": "missing", "channels": []}
    await page.goto(f"http://localhost:3000/leads?batch={key}")
    row = page.locator('tr[data-row-key="0"]')
    await row.get_by_role("checkbox").check()
    drawer = page.get_by_role("dialog")
    open_button = page.get_by_role("button", name="完善名单", exact=True)
    phase = drawer.get_by_role("radio", name="补查缺失邮箱", exact=True)
    await open_button.click()
    await phase.check()
    await expect(drawer.get_by_role("radio", name="已勾选 1 家")).to_be_checked()
    start = drawer.get_by_role("button", name="补查缺失邮箱", exact=True)
    await drawer.get_by_role("button", name="补查缺失邮箱 · 1 家", exact=True).click()
    await expect(drawer.get_by_text("邮箱补查完成", exact=True)).to_be_visible(timeout=15000)
    await expect(drawer).to_contain_text("新增 2 个邮箱，涉及 1 家门店")
    await drawer.get_by_text("查看新增邮箱的门店（1 家）", exact=True).click()
    await expect(drawer.get_by_role("link", name="Restaurant 0", exact=True)).to_have_attribute(
        "href", re.compile(r"^/leads/0\?section=contacts&returnTo=.+$")
    )
    await drawer.locator(".ant-drawer-close").click()
    await expect(drawer).not_to_be_visible()

    await row.get_by_role("checkbox").uncheck()
    await page.get_by_role("combobox", name="资料缺项", exact=True).click()
    async with page.expect_response(lambda r: "/api/leads?" in r.url and "missing=email" in r.url):
        await page.locator(".ant-select-item-option:visible").filter(has_text="缺邮箱").click()
    await expect(row).not_to_be_visible()
    await expect(page.locator('tr[data-row-key="1"]')).to_be_visible()
    await open_button.click()
    await phase.check()
    filtered = drawer.get_by_role("radio", name="当前筛选结果 4 家")
    whole = drawer.get_by_role("radio", name="整份名单 5 家")
    await expect(filtered).not_to_be_checked()
    await expect(whole).not_to_be_checked()
    await expect(start).to_be_disabled()
    await filtered.check()
    await expect(drawer.get_by_role("button", name="补查缺失邮箱 · 4 家", exact=True)).to_be_enabled()
    await whole.check()
    await expect(drawer).to_contain_text("将包含当前筛选结果之外的门店")
    whole_start = drawer.get_by_role("button", name="补查缺失邮箱 · 5 家", exact=True)
    await expect(whole_start).to_be_enabled()
    await drawer.locator(".ant-drawer-close").click()
    await expect(drawer).not_to_be_visible()
    await open_button.click()
    await phase.check()
    await expect(start).to_be_disabled()
    await expect(whole).not_to_be_checked()
    await whole.check()
    await page.screenshot(path="data/devchecks/list-email-backfill-scope.png", animations="disabled")
    await whole_start.click()
    await expect(drawer.get_by_text("邮箱补查完成", exact=True)).to_be_visible(timeout=15000)
    await expect(drawer).to_contain_text("范围 5 家，安排扫描 3 家")
    await expect(drawer).to_contain_text("执行时跳过 1 家")
    await expect(drawer).not_to_contain_text("暂无 AI 调用记录")
    await drawer.locator(".ant-drawer-close").click()
    await expect(drawer).not_to_be_visible()

    await page.get_by_role("button", name="查看记录", exact=True).click()
    await expect(drawer).to_contain_text("所选门店 · 5 家")
    await drawer.locator(".ant-collapse-header").filter(has_text="补查缺失邮箱").first.click()
    await expect(drawer).to_contain_text("新增 1 个邮箱，涉及 1 家门店")
    await page.screenshot(path="data/devchecks/list-email-backfill-history.png", animations="disabled")
    await drawer.locator(".ant-drawer-close").click()
    await expect(drawer).not_to_be_visible()

    writes = [(path, body) for method, path, body in requests[first_request:] if method != "GET"]
    assert [body for path, body in writes if path == endpoint] == [
        {"kind": "enrich", "phase": "email_backfill", "lead_ids": ["0"]},
        {"kind": "enrich", "phase": "email_backfill", "lead_ids": ["0", "1", "2", "3", "4"]},
    ], writes
    assert len(writes) == 4 and all(path == endpoint or path.endswith("/resume") for path, _ in writes), writes
    assert [stage for _, _, stage in advances[before:]] == [
        "email_backfill",
        "email_backfill",
    ]
    print("PASS: selected and explicitly confirmed batch email backfill, progress and history")


async def verify_lead_toolbar(page):
    """管理员拥有最多的操作和筛选项，检查可见文字与卡片边界。"""
    await more_actions(page)
    policy = page.get_by_role("link", name="配置筛选策略", exact=True)
    export = page.get_by_role("link", name="导出 CSV", exact=True)
    progress = page.get_by_role("link", name="查看沟通进展", exact=True)
    await expect(policy).to_have_attribute("href", "/settings?section=screen")
    await expect(export).to_have_attribute("href", "/api/batches/ui-workflow/export.csv")
    await expect(progress).to_have_attribute("href", re.compile(r"^/tasks\?batch=ui-workflow&"))
    await expect(progress).to_have_css("background-color", "rgb(255, 255, 255)")
    original = page.viewport_size
    for width in (1470, 1280, 992, 768, 390):
        await page.set_viewport_size({"width": width, "height": 950})
        # 侧栏折叠有过渡动画，完成后检查实际可用宽度。
        await page.wait_for_timeout(350)
        toggle = page.get_by_role("button", name="更多筛选")
        if await toggle.is_visible():
            await toggle.click()
        await expect(page.get_by_role("combobox", name="联系方式渠道")).to_be_visible()
        for link in (policy, export, progress):
            await link.click(trial=True)
        issues = await policy.evaluate(
            """policy => {
              const issues = [];
              const card = document.querySelector('.lead-list-panel');
              const header = policy.closest('.sales-header');
              const title = header.querySelector('h1');
              if (title.scrollWidth > title.clientWidth) issues.push('线索标题截断');
              if (document.documentElement.scrollWidth > innerWidth) issues.push('整页横向溢出');
              for (const group of [card, header]) {
                const outer = group.getBoundingClientRect();
                for (const item of group.querySelectorAll('.ant-btn,.ant-select,.ant-input-search')) {
                  if (item.closest('.ant-table-wrapper') || !item.getClientRects().length) continue;
                  const rect = item.getBoundingClientRect();
                  if (rect.left < outer.left || rect.right > outer.right || item.scrollWidth > item.clientWidth + 1) {
                    issues.push('控件超出边界 ' + item.innerText);
                  }
                }
              }
              const text = document.createTreeWalker(policy, NodeFilter.SHOW_TEXT);
              while (text.nextNode()) {
                if (!text.currentNode.textContent.includes('配置筛选策略')) continue;
                const range = document.createRange();
                range.selectNodeContents(text.currentNode);
                if (range.getClientRects().length !== 1) issues.push('配置筛选策略被折行');
              }
              return issues;
            }"""
        )
        assert not issues, (width, issues)
        await policy.scroll_into_view_if_needed()
        await page.screenshot(path=f"data/devchecks/list-toolbar-{width}.png", animations="disabled")
    await page.set_viewport_size(original)
    print("PASS: lead list toolbar at 1470, 1280, 992, 768 and 390 px")


async def main():
    global hold
    Path("data/devchecks").mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1500, "height": 1100})
        await page.route("**/api/**", handle)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "console",
            lambda m: errors.append(m.text) if m.type == "error" and "409" not in m.text else None,
        )
        await page.goto("http://localhost:3000/leads")
        await page.get_by_text("ui-test", exact=True).wait_for()
        await more_actions(page)
        await page.get_by_role("button", name="建立名单", exact=True).click()
        await page.get_by_label("地区", exact=True).click()
        await page.locator(".ant-select-item-option").filter(has_text="Adur").click()
        assert await page.get_by_label("获取餐厅数量", exact=True).count() == 0
        await expect(page.get_by_text("从门店池选入所选类型的全部商户", exact=True)).to_be_visible()
        await page.get_by_label("商户类型", exact=True).click()
        await page.locator(".ant-select-item-option").filter(has_text="外卖店、三明治店").click()
        await page.locator(".ant-select-item-option").filter(has_text="酒吧、Pub、夜店").click()
        await page.get_by_label("名单名称", exact=True).fill("ui-workflow")
        await expect(page.get_by_role("dialog", name="建立名单")).to_contain_text(
            "自动记录可识别的电话、邮箱和社媒账号"
        )
        await page.get_by_role("button", name="创建并开始获取", exact=True).click()
        await page.get_by_role("button", name="重试未完成步骤", exact=True).wait_for()
        await expect(
            page.get_by_text(
                "本次补充已停止。关闭面板即可继续操作名单；重试只处理未完成项。",
                exact=True,
            )
        ).to_be_visible()
        await expect(page.get_by_role("button", name="追加商户", exact=True)).to_be_enabled()
        await expect(page.get_by_role("button", name="建立名单", exact=True)).to_be_enabled()
        assert len([s for _, _, s in advances if s == "pool"]) == 1
        assert tasks["ui-workflow"]["params"]["sample_n"] is None
        assert sorted(tasks["ui-workflow"]["params"]["business_type_ids"]) == [
            1,
            7843,
            7844,
        ]
        await page.locator(".ant-drawer-close").click()
        await page.reload()
        await more_actions(page)
        await page.get_by_role("button", name="查看 / 继续任务", exact=True).click()
        await page.get_by_role("button", name="重试未完成步骤", exact=True).click()
        await page.get_by_text("处理完成", exact=True).wait_for()
        assert len([s for _, _, s in advances if s == "pool"]) == 1
        await page.locator(".ant-drawer-close").click()
        await page.get_by_role("button", name="完善名单", exact=True).click()
        before = len(advances)
        hold = True
        await expect(page.get_by_role("button", name="开始同步资料")).to_be_disabled()
        await expect(page.get_by_text("本次不读取官网页面")).to_be_visible()
        await page.get_by_role("radio", name="当前筛选结果 3 家").check()
        await page.get_by_role("button", name="开始同步资料 · 3 家", exact=True).click()
        await expect(page.get_by_role("dialog").get_by_role("button", name=re.compile("继续任务"))).to_be_disabled()
        await expect(page.get_by_role("button", name="追加 CSV", exact=True)).to_be_disabled()
        await expect(page.get_by_role("button", name="批量抓取 + 分析", exact=True)).to_be_disabled()
        await expect(page.get_by_role("button", name="删除批次", exact=True)).to_be_disabled()
        # Switching lists no longer controls server execution.
        hold = False
        release.set()
        await page.get_by_text("处理完成", exact=True).wait_for()
        assert [s for _, _, s in advances[before:]] == [
            "overture",
            "google_sync",
        ]
        assert tasks["ui-workflow"]["params"]["phase"] == "sync"
        await expect(page.get_by_role("dialog")).to_contain_text("新增联系方式 2 项，1 个号码待核对")
        assert tasks["ui-workflow"]["params"]["lead_ids"] == ["0", "1", "2"]
        await page.locator(".ant-drawer-close").click()
        await page.get_by_role("button", name="查找联系方式", exact=True).click()
        await expect(page.get_by_role("radio", name="筛选与联系方式", exact=True)).to_be_checked()
        await expect(page.get_by_role("button", name="开始筛选与联系方式")).to_be_disabled()
        await page.get_by_role("radio", name="当前筛选结果 3 家").check()
        await page.screenshot(path="data/devchecks/list-review-phase.png", full_page=True)
        before_review = len(advances)
        await page.get_by_role("button", name="开始筛选与联系方式 · 3 家", exact=True).click()
        await page.get_by_text("处理完成", exact=True).wait_for()
        assert [stage for _, _, stage in advances[before_review:]] == [
            "google_sync",
            "screen",
            "contacts",
        ]
        assert tasks["ui-workflow"]["params"]["phase"] == "review"
        assert tasks["ui-workflow"]["params"]["lead_ids"] == ["0", "1", "2"]
        await page.locator(".ant-drawer-close").click()
        await page.get_by_role("button", name="追加商户", exact=True).click()
        await expect(page.get_by_role("dialog").get_by_label("地区", exact=True)).to_be_disabled()
        await expect(page.get_by_role("dialog").get_by_label("地区", exact=True)).to_have_value("Adur")
        assert await page.get_by_label("追加商户数量", exact=True).count() == 0
        await page.wait_for_timeout(400)
        await page.screenshot(path="data/devchecks/list-workflow-append.png", full_page=True)
        await page.get_by_role("button", name="追加并完善", exact=True).click()
        await page.get_by_text("处理完成", exact=True).wait_for()
        assert tasks["ui-workflow"]["params"]["sample_n"] is None
        assert len(leads["ui-workflow"]) == 5
        await page.wait_for_timeout(400)
        await page.screenshot(path="data/devchecks/list-workflow-complete.png", full_page=True)
        await page.locator(".ant-drawer-close").click()
        # 刷新后保存的 pending 任务可以结束；确认框必须在抽屉之上且可点击。
        tasks["ui-workflow"]["status"] = "pending"
        await page.reload()
        await page.get_by_role("button", name="查看 / 继续任务", exact=True).click()
        await page.get_by_role("button", name="结束任务", exact=True).click()
        confirm = page.get_by_role("dialog", name="结束这个未完成任务？")
        await expect(confirm).to_be_visible()
        await confirm.get_by_role("button", name=re.compile(r"返\s*回")).click()
        await expect(confirm).not_to_be_visible()
        assert tasks["ui-workflow"]["status"] == "pending"
        await page.get_by_role("button", name="结束任务", exact=True).click()
        await confirm.get_by_role("button", name="结束任务", exact=True).click(timeout=5000)
        await expect(confirm.get_by_text("未能结束任务", exact=True)).to_be_visible()
        assert tasks["ui-workflow"]["status"] == "pending"
        await page.screenshot(path="data/devchecks/list-workflow-cancel-retry.png", full_page=True)
        await confirm.get_by_role("button", name="结束任务", exact=True).click(timeout=5000)
        await expect(page.get_by_role("dialog")).to_have_count(0)
        assert tasks["ui-workflow"]["status"] == "cancelled"
        assert len(leads["ui-workflow"]) == 5
        await page.reload()
        await expect(page.get_by_role("button", name="完善名单", exact=True)).to_be_enabled()
        await verify_lead_toolbar(page)
        await verify_email_backfill(page)
        # 完整保留 CSV、空名单创建路径。
        await more_actions(page)
        await page.get_by_role("button", name="建立名单", exact=True).click()
        await page.get_by_role("radio", name="导入 CSV", exact=True).check()
        await page.get_by_label("名单名称", exact=True).fill("ui-csv")
        await (
            page.get_by_role("dialog")
            .locator("input[type=file]")
            .set_input_files(
                {
                    "name": "test.csv",
                    "mimeType": "text/csv",
                    "buffer": b"source_key,name\nfsa:123,Test Restaurant\n",
                }
            )
        )
        await page.get_by_role("button", name=re.compile("创建并导入$")).click()
        await expect(page.get_by_role("dialog")).to_have_count(0)
        await expect(page.get_by_role("button", name="建立名单", exact=True)).to_be_enabled()
        await page.get_by_role("button", name="建立名单", exact=True).click()
        await page.get_by_role("radio", name="仅建空名单", exact=True).check()
        await page.get_by_label("名单名称", exact=True).fill("ui-empty")
        await page.get_by_role("button", name=re.compile("创建空名单$")).click()
        await expect(page.get_by_role("dialog")).to_have_count(0)
        assert len([r for r in requests if r[:2] == ("POST", "/api/imports")]) == 1
        assert not errors, errors
        print(
            "PASS: list creation, persisted refresh/retry, cached pool, enrichment without FSA, "
            "fixed-region append, running controls locked, CSV and empty list. Zero page errors."
        )
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
