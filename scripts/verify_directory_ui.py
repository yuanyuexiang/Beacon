"""门店池界面回归，拦截全部 API，不读取 FSA、不写实际数据。

仓库根目录运行：uv run --project apps/api --extra maps-worker python scripts/verify_directory_ui.py
需本机 Chrome 和 localhost:3000；截图在受控 data/devchecks/。
"""

import asyncio
import copy
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect

regions = []
runs = []
entries = []
requests = []
errors = []
online = True
role = "admin"
conflict = False
base = os.environ.get("BEACON_UI_BASE", "http://localhost:3000")
lists = [{"id": "winter", "batch_key": "Adur Winter", "country": "GB", "region": "Adur", "candidate_count": 1}]
NOW = "2026-10-15T00:00:00Z"


def entry(identity, name, kind, present=True, discovered="baseline"):
    return {
        "fhrsid": identity,
        "name": name,
        "address": "Test Road",
        "postcode": "BN1",
        "business_type_id": kind,
        "present": present,
        "discovery_kind": discovered,
        "last_change_kind": discovered,
        "first_seen_at": NOW,
        "last_seen_at": NOW,
        "last_changed_at": NOW,
        "inspection_pending": False,
        "lead_id": "shop-1" if identity == 1 else None,
        "assigned_to": "ian" if identity == 1 else None,
        "batch_keys": ["Adur Winter"] if identity == 1 else [],
    }


def queued():
    run = {
        "id": f"sync-{len(runs) + 1}",
        "status": "queued",
        "business_type_ids": [1, 7843, 7844],
        "created_at": NOW,
        "finished_at": None,
        "error": None,
        "counts": None,
    }
    runs.insert(0, run)
    regions[0]["latest_sync"] = run
    return run


def complete(changed=False):
    global entries
    if changed:
        entries = [
            entry(1, "Alpha revised", 1),
            entry(2, "Beta Pub", 7843, False),
            entry(3, "Gamma Takeaway", 7844),
            entry(4, "New Delta", 1, discovered="added"),
        ]
        entries[0]["last_change_kind"] = "changed"
    else:
        entries = [
            entry(1, "Alpha Restaurant", 1),
            entry(2, "Beta Pub", 7843),
            entry(3, "Gamma Takeaway", 7844),
        ]
    runs[0].update(
        status="completed",
        finished_at=NOW,
        counts={
            "baseline": 0 if changed else 3,
            "added": 1 if changed else 0,
            "changed": 1 if changed else 0,
            "missing": 1 if changed else 0,
            "reappeared": 0,
            "total": 3,
        },
    )
    regions[0].update(
        last_success_at=NOW,
        pool_count=3,
        counts={"1": 2 if changed else 1, "7843": 0 if changed else 1, "7844": 1},
        type_versions={str(k): {"synced_at": NOW} for k in [1, 7843, 7844]},
    )


def matches(view, q="", kind=None, ids=None):
    return [
        e
        for e in entries
        if (ids is None or e["fhrsid"] in ids)
        and (kind is None or e["business_type_id"] == int(kind))
        and q.lower() in e["name"].lower()
        and (
            view == "all"
            or (view == "current" and e["present"])
            or (view == "missing" and not e["present"])
            or (view == "added" and e["discovery_kind"] == "added")
            or (view == "changed" and e["last_change_kind"] == "changed")
        )
    ]


def preview(body):
    rows = matches(body["view"], body["q"], body.get("business_type_id"), body.get("fhrsids"))
    existing = [e["lead_id"] for e in rows if body["batch_key"] in e["batch_keys"]]
    fresh = [e for e in rows if e["present"] and e["lead_id"] not in existing]
    linked = len([e for e in fresh if e["lead_id"]])
    return {
        "token": "test-snapshot",
        "total": len(rows),
        "selected": len(fresh),
        "created": len(fresh) - linked,
        "linked": linked,
        "already_in_list": len(existing),
        "existing_lead_ids": existing,
        "skipped": len(rows) - len(existing) - len(fresh),
        "skipped_reason": None,
        "unassigned": len(fresh) - linked,
        "owner_counts": {"ian": 1} if linked else {},
    }


async def handle(route):
    global conflict
    request = route.request
    url = urlsplit(request.url)
    path = url.path
    query = parse_qs(url.query)
    body = request.post_data_json if request.method in {"POST", "PATCH"} and request.post_data else None
    requests.append((request.method, path, body))
    status = 200
    if path == "/api/auth/me":
        result = {"id": "ui", "username": "ui-test", "role": role, "display_name": None, "must_change_password": False}
    elif path == "/api/directory/status":
        result = {"online": online}
    elif path == "/api/directory/authorities":
        result = [{"id": 277, "name": "Adur", "region": "South East", "count": 464}]
    elif path == "/api/directory/authorities/refresh":
        result = {"count": 1}
    elif path == "/api/directory/regions" and request.method == "GET":
        result = regions
    elif path == "/api/directory/regions":
        regions.append(
            {
                "id": body["authority_id"],
                "name": "Adur",
                "region": "South East",
                "count": 464,
                "business_type_ids": body["business_type_ids"],
                "auto_sync": body["auto_sync"],
                "interval_hours": body["interval_hours"],
                "next_sync_at": NOW,
                "last_success_at": None,
                "pool_count": 0,
                "counts": {},
                "type_versions": {},
                "latest_sync": None,
            }
        )
        queued()
        result = regions[0]
        status = 201
    elif path == "/api/directory/regions/277":
        regions[0].update(body)
        result = regions[0]
    elif path.endswith("/sync"):
        result = queued()
        status = 202
    elif path.endswith("/syncs"):
        result = runs
    elif path == "/api/directory/entries":
        selected = matches(query["view"][0], query.get("q", [""])[0], query.get("business_type_id", [None])[0])
        offset = (int(query["page"][0]) - 1) * 100
        result = {"total": len(selected), "items": selected[offset : offset + 100]}
    elif path == "/api/directory/regions/277/batches" or path == "/api/batches":
        result = lists
    elif path == "/api/assignment/members":
        result = [{"username": "lee", "display_name": "李晓"}]
    elif path == "/api/directory/join/preview":
        result = preview(body)
    elif path == "/api/directory/join":
        prev = next(r[2] for r in reversed(requests) if r[1] == "/api/directory/join/preview")
        assert body == {**prev, "token": "test-snapshot"}
        if conflict:
            status, result = 409, {"detail": "模拟数据已变化"}
            conflict = False
        else:
            result = {**preview(body), "batch_key": body["batch_key"], "workflow_id": "wf" if body["lookup"] else None}
    elif path.endswith("/enrichment-history"):
        result = []
    elif path.endswith("/workflow"):
        result = None
    elif path in ("/api/leads", "/api/leads/selection"):
        result = {
            "items": [],
            "matching_ids": [],
            "all_ids": [],
            "owners": [],
            "offset": 0,
            "stats": {"total": 0, "website": 0, "candidate": 0, "unchecked": 0},
        }
    elif path == "/api/outreach-identity":
        result = {"sender_identity": "Example"}
    elif path.endswith("/changes"):
        result = {
            "total": 3,
            "items": [
                {
                    "fhrsid": 1,
                    "name": "Alpha revised",
                    "kind": "changed",
                    "diff": {"name": {"before": "Alpha Restaurant", "after": "Alpha revised"}},
                },
                {"fhrsid": 2, "name": "Beta Pub", "kind": "missing", "diff": {}},
                {"fhrsid": 4, "name": "New Delta", "kind": "added", "diff": {}},
            ],
        }
    else:
        raise AssertionError(path)
    await route.fulfill(
        status=status,
        content_type="application/json",
        body=json.dumps(copy.deepcopy(result)),
    )


async def exercise_join(page):
    global role, conflict
    await page.goto(f"{base}/directory")
    await expect(page.get_by_text("ian", exact=True)).to_be_visible()
    await page.get_by_role("checkbox", name="选择 Alpha revised").check()
    await page.get_by_role("button", name="加入销售名单 · 1 家").click()
    await expect(page.get_by_text("保留原分配 · ian 1 家")).to_be_visible()
    await expect(page.get_by_text("自动记录 Overture 和 Google Places 提供的联系方式")).to_be_visible()
    selected = next(r[2] for r in reversed(requests) if r[1].endswith("/join/preview"))
    assert selected["scope"] == "selected" and selected["fhrsids"] == [1]
    assert selected["mode"] == "create" and selected["lookup"]
    assert not any(r[1] == "/api/directory/join" for r in requests)
    await page.locator(".ant-drawer-footer").get_by_role("button").first.click()
    await expect(page.get_by_text("加入预览", exact=True)).to_have_count(0)
    await page.locator(".ant-select-selector").nth(2).click()
    await page.locator(".ant-select-item-option:visible").filter(has_text="外卖店").click()
    await expect(page.get_by_text("已勾选 1 家", exact=True)).to_have_count(0)
    await page.get_by_placeholder("搜索门店名称").fill("Gamma")
    await page.get_by_role("button", name="加入销售名单 · 1 家").click()
    await page.get_by_label("名单名称", exact=True).fill("Adur Cafe & Kitchen")
    await page.get_by_role("checkbox", name="同时查找联系方式").uncheck()
    await expect(page.get_by_text("保留已有资料，不发起查询")).to_be_visible()
    await page.locator(".ant-drawer .ant-select-selector").click()
    await page.locator(".ant-select-item-option:visible").filter(has_text="李晓").click()
    await expect(page.get_by_text("分配给 lee · 1 家")).to_be_visible()
    await page.screenshot(path="data/devchecks/directory-join.png", animations="disabled")
    conflict = True
    await page.get_by_role("button", name="确认加入 1 家").click()
    await page.get_by_text("模拟数据已变化", exact=False).wait_for()
    await expect(page.get_by_role("button", name="确认加入", exact=True)).to_be_disabled()
    await page.get_by_role("button", name="重新预览").click()
    await page.get_by_role("button", name="确认加入 1 家").click()
    await page.wait_for_url("**/leads?batch=*")
    assert parse_qs(urlsplit(page.url).query)["batch"] == ["Adur Cafe & Kitchen"]
    body = next(r[2] for r in reversed(requests) if r[1] == "/api/directory/join")
    assert body["scope"] == "filtered" and "fhrsids" not in body
    assert body["business_type_id"] == 7844 and body["q"] == "Gamma"
    assert body["assigned_to"] == "lee" and body["lookup"] is False

    role = "director"
    await page.goto(f"{base}/directory?batch=Adur+Winter")
    await page.get_by_text("追加到「Adur Winter」", exact=False).wait_for()
    await expect(page.get_by_role("button", name="添加地区")).to_have_count(0)
    await page.get_by_role("button", name="加入销售名单 · 3 家").click()
    await expect(page.get_by_role("button", name="确认加入 2 家")).to_be_enabled()
    await expect(page.get_by_role("button", name="在原名单查看这 1 家")).to_be_visible()
    await page.screenshot(path="data/devchecks/directory-append.png", animations="disabled")
    await page.get_by_role("button", name="确认加入 2 家").click()
    await page.wait_for_url("**/leads?batch=*")
    body = next(r[2] for r in reversed(requests) if r[1] == "/api/directory/join")
    assert body["mode"] == "append" and body["batch_key"] == "Adur Winter" and body["lookup"]

    await page.goto(f"{base}/directory?batch=Adur+Winter")
    await page.get_by_role("checkbox", name="选择 Alpha revised").check()
    await page.get_by_role("button", name="加入销售名单 · 1 家").click()
    await page.get_by_role("button", name="在原名单查看这 1 家").wait_for()
    await expect(page.get_by_role("button", name="确认加入", exact=True)).to_be_disabled()
    await page.get_by_role("button", name="在原名单查看这 1 家").click()
    await page.wait_for_url("**/leads?batch=*&subset=*")
    subset = parse_qs(urlsplit(page.url).query)["subset"][0]
    saved = await page.evaluate("(k) => JSON.parse(sessionStorage.getItem(k))", f"beacon-pool:ui:{subset}")
    assert saved == {"batch": "Adur Winter", "ids": ["shop-1"]}
    assert len([r for r in requests if r[1] == "/api/directory/join"]) == 3

    # 第 1 页与第 2 页各选一家，确认只预览这两家，清空后再预览全部分页。
    entries.extend(entry(i, f"Demo Cafe {i}", 1) for i in range(5, 105))
    regions[0].update(pool_count=103, counts={"1": 102, "7844": 1})
    await page.goto(f"{base}/directory")
    await page.get_by_role("checkbox", name="选择 Alpha revised").check()
    await page.locator(".ant-pagination-item-2").click()
    await page.get_by_role("checkbox", name="选择 Demo Cafe 104").check()
    await page.get_by_role("button", name="加入销售名单 · 2 家").click()
    await expect(page.get_by_role("button", name="确认加入 2 家")).to_be_enabled()
    selected = next(r[2] for r in reversed(requests) if r[1].endswith("/join/preview"))
    assert selected["scope"] == "selected" and sorted(selected["fhrsids"]) == [1, 104]
    await page.locator(".ant-drawer-footer").get_by_role("button").first.click()
    await page.get_by_role("button", name="清空勾选").click()
    await page.get_by_role("button", name="加入销售名单 · 103 家").click()
    await expect(page.get_by_role("button", name="确认加入 103 家")).to_be_enabled()
    selected = next(r[2] for r in reversed(requests) if r[1].endswith("/join/preview"))
    assert selected["scope"] == "filtered" and "fhrsids" not in selected
    assert len([r for r in requests if r[1] == "/api/directory/join"]) == 3

    role = "viewer"
    await page.goto(f"{base}/directory")
    await page.get_by_text("Alpha revised", exact=True).wait_for()
    await expect(page.get_by_role("button", name="加入销售名单", exact=False)).to_have_count(0)
    await expect(page.get_by_role("checkbox")).to_have_count(0)


async def main():
    global online
    Path("data/devchecks").mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1550, "height": 1100})
        await page.route("**/api/**", handle)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "console", lambda m: errors.append(m.text) if m.type == "error" and "409 (Conflict)" not in m.text else None
        )
        await page.goto(f"{base}/directory")
        await page.get_by_text("ui-test", exact=True).wait_for()
        await page.get_by_role("button", name="添加地区", exact=True).click()
        await page.get_by_role("button", name="更新地区名录", exact=True).click()
        await page.get_by_label("地区", exact=True).click()
        await page.locator(".ant-select-item-option").filter(has_text="Adur").click()
        await expect(page.get_by_role("switch")).to_be_checked()
        await page.get_by_role("button", name="添加并首次同步", exact=True).click()
        await page.get_by_text("等待同步", exact=True).wait_for()
        post = next(r[2] for r in requests if r[:2] == ("POST", "/api/directory/regions"))
        assert (
            sorted(post["business_type_ids"]) == [1, 7843, 7844]
            and post["auto_sync"] is True
            and post["interval_hours"] == 24
        )
        complete()
        await page.get_by_text("Alpha Restaurant", exact=True).wait_for()
        assert await page.get_by_text("后续新增", exact=True).count() == 0
        await page.get_by_role("button", name="来源管理", exact=True).click()
        await page.get_by_role("button", name="同步设置", exact=True).click()
        await page.get_by_role("switch").click()
        await page.get_by_role("button", name="保存设置", exact=True).click()
        await page.get_by_text("定期同步已关闭", exact=True).wait_for()
        await page.get_by_role("button", name="立即同步", exact=True).click()
        await page.get_by_text("等待同步", exact=True).wait_for()
        runs[0].update(status="failed", error="模拟连接中断")
        await page.get_by_text("本次同步失败，继续使用最后成功的数据", exact=True).wait_for()
        await expect(page.get_by_text("Alpha Restaurant", exact=True)).to_be_visible()
        online = False
        await page.get_by_text("同步服务暂不可用，排队任务会保留", exact=True).wait_for()
        await page.get_by_role("button", name="立即同步", exact=True).click()
        await page.get_by_text("等待同步", exact=True).wait_for()
        online = True
        complete(changed=True)
        await page.get_by_text("Alpha revised", exact=True).wait_for()
        await expect(page.get_by_text("New Delta", exact=True)).to_be_visible()
        await expect(page.get_by_text("Beta Pub", exact=True)).to_have_count(0)
        await page.get_by_role("button", name="收起来源管理", exact=True).click()
        hero = page.locator(".beacon-hero")
        await expect(hero.get_by_role("heading", name="门店池", exact=True)).to_be_visible()
        await expect(hero.locator(".beacon-hero-kicker")).to_have_text("DIRECTORY")
        await expect(page.get_by_text("来源门店", exact=True)).to_be_visible()
        await expect(page.get_by_text("同步完成", exact=True)).to_be_visible()
        for width in (390, 768, 1550):
            await page.set_viewport_size({"width": width, "height": 1100})
            await page.wait_for_timeout(400)  # 等待导航栏收放结束
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            if width == 390:
                await expect(page.get_by_role("columnheader", name="门店与名单")).to_be_visible()
                entry = page.get_by_role("row").filter(has_text="Alpha revised")
                await expect(entry.get_by_role("link", name="Adur Winter")).to_be_visible()
                await expect(entry).to_contain_text("负责人")
                await expect(entry.get_by_role("checkbox")).to_be_enabled()
                assert await entry.evaluate("el => el.getBoundingClientRect().right <= innerWidth")
            assert await hero.evaluate("""
                el => {
                    const box = el.getBoundingClientRect();
                    return [...el.querySelectorAll('button,.ant-select')].every(item => {
                        const rect = item.getBoundingClientRect();
                        return rect.left >= box.left && rect.right <= box.right && rect.bottom <= box.bottom;
                    });
                }
            """), width
            path = "directory-pool" if width == 1550 else f"directory-pool-{width}"
            await page.screenshot(path=f"data/devchecks/{path}.png", full_page=True, animations="disabled")
        await page.locator(".ant-select-selector").nth(1).click()
        await page.locator(".ant-select-item-option").filter(has_text="后续新增发现").click()
        await expect(page.get_by_text("Alpha revised", exact=True)).to_have_count(0)
        await expect(page.get_by_text("New Delta", exact=True)).to_be_visible()
        await page.locator(".ant-select-selector").nth(1).click()
        await page.locator(".ant-select-item-option").filter(has_text="本次未发现").click()
        await expect(page.get_by_text("Beta Pub", exact=True)).to_be_visible()
        await expect(page.get_by_role("button", name="加入销售名单 · 1 家")).to_be_disabled()
        await page.get_by_role("button", name="来源管理", exact=True).click()
        await page.get_by_role("button", name="同步记录", exact=True).click()
        await page.get_by_text("查看新增与变更", exact=True).first.click()
        await page.get_by_text("名称：Alpha Restaurant → Alpha revised", exact=True).wait_for()
        await page.wait_for_timeout(400)
        await page.screenshot(path="data/devchecks/directory-history.png", full_page=True)
        await exercise_join(page)
        assert not errors, errors
        print(
            "Verified directory UI: sync, history, filtered/selected join, preview conflict, assignment, append, "
            "existing-only subset, viewer permissions and navigation. No unexpected browser errors."
        )
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
