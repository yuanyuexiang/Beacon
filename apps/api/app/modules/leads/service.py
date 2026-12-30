"""导入逻辑：稳定来源键；同批次同键重导不新增；已存在门店跨批次关联；坏行逐条记录；不按店名合并不同地址。"""

import csv
import hashlib
import io
import json
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.leads.models import Batch, BatchLead, ImportRun, Lead, ScreeningClass

REQUIRED_ANY_KEY = ("source_key", "source_id", "fhrsid")
OPTIONAL = ("address", "postcode", "lat", "lng", "website", "sample_order", "screening_class", "screening_reason")


def _source_key(row: dict[str, str], default_source: str) -> tuple[str, str]:
    if row.get("source_key"):
        key = row["source_key"].strip()
        if ":" not in key:
            raise ValueError("source_key 必须形如 <source>:<id>")
        return key.split(":", 1)[0], key
    if row.get("fhrsid"):
        return "fsa", f"fsa:{row['fhrsid'].strip()}"
    if row.get("source_id"):
        src = (row.get("source_name") or default_source).strip()
        return src, f"{src}:{row['source_id'].strip()}"
    raise ValueError("缺少 source_key / fhrsid / source_id")


def _float(v: str | None) -> float | None:
    v = (v or "").strip()
    return float(v) if v else None


def import_csv(db: Session, batch: Batch, content: bytes, file_name: str | None, operator: str | None) -> ImportRun:
    sha = hashlib.sha256(content).hexdigest()
    text = content.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    run = ImportRun(
        batch_id=batch.id,
        file_name=file_name,
        file_sha256=sha,
        operator=operator,
        errors=[],
        row_count=0,
        created_count=0,
        linked_count=0,
        skipped_count=0,
        error_count=0,
    )
    seen_in_file: set[str] = set()
    errors: list[dict] = []
    existing_members = {m.lead_id for m in db.scalars(select(BatchLead).where(BatchLead.batch_id == batch.id)).all()}
    for idx, row in enumerate(reader, start=2):  # 第 1 行是表头
        run.row_count += 1
        try:
            name = (row.get("name") or row.get("business_name") or "").strip()
            if not name:
                raise ValueError("缺少 name")
            src, key = _source_key(row, batch.source_name)
            if key in seen_in_file:
                raise ValueError(f"文件内重复来源键 {key}")
            seen_in_file.add(key)
            lat, lng = _float(row.get("lat")), _float(row.get("lng"))
            order = int(row["sample_order"]) if (row.get("sample_order") or "").strip() else None
            sc = row.get("screening_class")
            screening = ScreeningClass(sc.strip()) if sc and sc.strip() else None
        except Exception as e:
            errors.append({"row": idx, "reason": str(e)})
            continue
        lead = db.scalar(select(Lead).where(Lead.source_key == key))
        if lead is None:
            lead = Lead(
                source_key=key,
                source_name=src,
                name=name,
                address=(row.get("address") or None),
                postcode=(row.get("postcode") or None),
                lat=lat,
                lng=lng,
                website=(row.get("website") or None),
                screening_class=screening or ScreeningClass.unchecked,
                screening_reason=(row.get("screening_reason") or None),
            )
            db.add(lead)
            db.flush()
            run.created_count += 1
        elif lead.id in existing_members:
            run.skipped_count += 1
            continue
        else:
            run.linked_count += 1
        db.add(BatchLead(batch_id=batch.id, lead_id=lead.id, sample_order=order))
        existing_members.add(lead.id)
    run.error_count = len(errors)
    run.errors = errors
    db.add(run)
    batch.candidate_count = len(existing_members)
    db.commit()
    db.refresh(run)
    return run


def get_batch_by_key(db: Session, batch_key: str) -> Batch | None:
    return db.scalar(select(Batch).where(Batch.batch_key == batch_key))


def batch_members(batch_id: uuid.UUID, lead_ids: list[str] | None = None):
    """在数据库按已冻结的范围取成员，单店和小批任务不读取整份名单的原始资料。"""
    query = select(Lead).join(BatchLead, BatchLead.lead_id == Lead.id).where(BatchLead.batch_id == batch_id)
    if lead_ids is not None:
        query = query.where(Lead.id.in_([uuid.UUID(i) for i in lead_ids]))
    return query


def list_leads(
    db: Session,
    batch_id: uuid.UUID | None,
    screening: ScreeningClass | None,
    limit: int | None,
    offset: int,
    *,
    lead_ids: list[str] | None = None,
):
    q = select(Lead)
    if batch_id is not None:
        q = batch_members(batch_id, lead_ids)
        q = q.order_by(BatchLead.sample_order.nulls_last(), Lead.name, Lead.id)
    else:
        if lead_ids is not None:
            raise ValueError("指定门店范围时必须指定名单")
        q = q.order_by(Lead.name)
    if screening is not None:
        q = q.where(Lead.screening_class == screening)
    return db.scalars(q.limit(limit).offset(offset)).all()


# ---------- 来源同步：FSA ----------


def sync_fsa(
    db: Session,
    batch: Batch,
    authority_id: int,
    business_type_id: int = 1,
    exclude_awaiting: bool = False,
    sample_n: int | None = None,
    seed: int | None = None,
    operator: str | None = None,
    transport=None,
    business_type_ids: list[int] | None = None,
    only_new: bool = False,
    commit: bool = True,
    random_sample: bool = True,
) -> dict:
    """从 FSA 拉取经营者，去重后加入批次。客户全量／稳定顺序；研究保留固定种子抽样。"""
    import random
    import secrets

    from app.integrations import fsa

    seed = (seed if seed is not None else secrets.randbits(31)) if random_sample else None
    type_ids = sorted(set(business_type_ids if business_type_ids is not None else [business_type_id]))
    if not type_ids or not set(type_ids) <= {1, 7843, 7844}:
        raise ValueError("不支持的商户类型")
    # 所有类别获取成功后才写入，任一类别失败不留下部分名单。
    pages = {type_id: fsa.fetch_establishments(authority_id, type_id, transport=transport) for type_id in type_ids}
    versions = {str(type_id): page.extract_date for type_id, page in pages.items()}
    extract_date = next((page.extract_date for page in pages.values() if page.extract_date), None)
    unique_rows: dict[str, dict] = {}
    categories = []
    for type_id, page in pages.items():
        mapped = [fsa.to_lead_row(e) for e in page.establishments]
        if any(row["raw"].get("BusinessTypeID") != type_id for row in mapped):
            raise ValueError("FSA 返回的商户类型与请求不一致")
        available = [r for r in mapped if not exclude_awaiting or r["raw"].get("RatingValue") != "AwaitingInspection"]
        categories.append({"id": type_id, "fetched": page.total, "pool": len(available)})
        unique_rows.update((row["source_key"], row) for row in available)
    rows = sorted(unique_rows.values(), key=lambda row: row["source_key"])
    existing_members = {m.lead_id for m in db.scalars(select(BatchLead).where(BatchLead.batch_id == batch.id)).all()}
    existing_keys = (
        set(db.scalars(select(Lead.source_key).where(Lead.id.in_(existing_members))).all())
        if existing_members
        else set()
    )
    already_in_list = sum(row["source_key"] in existing_keys for row in rows)
    if only_new:
        rows = [row for row in rows if row["source_key"] not in existing_keys]
    if only_new:
        for category in categories:
            category["pool"] = sum(row["raw"]["BusinessTypeID"] == category["id"] for row in rows)
    pool = len(rows)
    sampled = sample_n is not None and sample_n < pool
    if sampled:
        assert sample_n is not None
        rows = random.Random(seed).sample(rows, sample_n) if random_sample else rows[:sample_n]
    for category in categories:
        category["selected"] = sum(row["raw"]["BusinessTypeID"] == category["id"] for row in rows)
    created = linked = skipped = 0
    for i, r in enumerate(rows, 1):
        lead = db.scalar(select(Lead).where(Lead.source_key == r["source_key"]))
        if lead is None:
            lead = Lead(
                source_key=r["source_key"],
                source_name="fsa",
                name=r["name"],
                address=r["address"],
                postcode=r["postcode"],
                lat=r["lat"],
                lng=r["lng"],
                screening_class=ScreeningClass.unchecked,
                raw=r["raw"],
            )
            db.add(lead)
            db.flush()
            created += 1
        elif lead.id in existing_members:
            skipped += 1
            continue
        else:
            linked += 1
        db.add(BatchLead(batch_id=batch.id, lead_id=lead.id, sample_order=i))
        existing_members.add(lead.id)
    batch.source_name = "fsa"
    batch.source_version = extract_date
    previous_types = {
        int(value)
        for value in (batch.business_type or "").removeprefix("fsa:").split(",")
        if (batch.business_type or "").startswith("fsa:") and value in {"1", "7843", "7844"}
    }
    batch.business_type = "fsa:" + ",".join(map(str, sorted(previous_types | set(type_ids))))
    batch.source_licence = batch.source_licence or "OGL-3.0"
    batch.sampling_method = (
        f"FSA localAuthorityId={authority_id} businessTypeIds={type_ids} versions={versions}"
        + ("，排除 AwaitingInspection" if exclude_awaiting else "")
        + (
            (
                f"，按 source_key 排序后 random.Random({seed}).sample({sample_n})"
                if random_sample
                else f"，按 source_key 顺序取前 {sample_n} 条"
            )
            if sampled
            else "，全量"
        )
    )
    batch.sampling_seed = seed
    batch.candidate_count = len(existing_members)
    db.add(
        ImportRun(
            batch_id=batch.id,
            file_name=f"fsa:{authority_id}:" + ",".join(map(str, type_ids)),
            file_sha256=hashlib.sha256(json.dumps([r["source_key"] for r in rows]).encode()).hexdigest(),
            operator=operator,
            errors=[],
            row_count=len(rows),
            created_count=created,
            linked_count=linked,
            skipped_count=skipped,
            error_count=0,
        )
    )
    if commit:
        db.commit()
    return {
        "already_in_list": already_in_list,
        "fetched": sum(page.total for page in pages.values()),
        "categories": categories,
        "business_type_ids": type_ids,
        "pool": pool,
        "selected": len(rows),
        "created": created,
        "linked": linked,
        "skipped": skipped,
        "source_version": extract_date,
        "sampling_seed": seed,
    }


# ---------- 补全：Overture ----------


def batch_bbox(
    db: Session, batch: Batch, margin: float = 0.01, lead_ids: list[str] | None = None
) -> tuple[float, float, float, float] | None:
    points = batch_members(batch.id, lead_ids).with_only_columns(Lead.lng, Lead.lat)
    pts = db.execute(points.where(Lead.lat.is_not(None), Lead.lng.is_not(None))).all()
    if not pts:
        return None
    lons, lats = [p[0] for p in pts], [p[1] for p in pts]
    return (min(lons) - margin, min(lats) - margin, max(lons) + margin, max(lats) + margin)


def enrich_overture(
    db: Session,
    batch: Batch,
    max_m: float = 200,
    min_sim: float = 0.5,
    overwrite: bool = False,
    places=None,
    lead_ids: list[str] | None = None,
) -> dict:
    """用 Overture Places 为批次内门店补官网/电话/邮箱/社交。
    只填空缺（overwrite=False）；来源写入 website_source 与 raw.overture。"""
    from datetime import UTC, datetime

    from app.core.config import get_settings
    from app.integrations import overture

    bbox = batch_bbox(db, batch, lead_ids=lead_ids)
    if bbox is None:
        return {"leads": 0, "matched": 0, "website_set": 0, "note": "批次内没有坐标"}
    if places is None:
        path = overture.ensure_places(bbox, get_settings().data_dir)
        places = overture.load_places(path)
    leads = list_leads(db, batch.id, None, None, 0, lead_ids=lead_ids)
    matched = website_set = phone_set = email_set = 0
    now = datetime.now(UTC).isoformat(timespec="seconds")
    for lead in leads:
        if lead.lat is None or lead.lng is None:
            continue
        m = overture.match(lead.name, lead.lat, lead.lng, places, max_m, min_sim)
        raw = dict(lead.raw or {})
        if m is None:
            raw["overture"] = {"matched": False, "checked_at": now}
            lead.raw = raw
            continue
        matched += 1
        previous = raw.get("overture")
        if (
            not m.get("emails")
            and m["place_id"]
            and isinstance(previous, dict)
            and previous.get("matched") is True
            and previous.get("place_id") == m["place_id"]
        ):
            # 同一地点的旧缓存可能缺少邮箱列；更换匹配地点时绝不沿用。
            m["emails"] = overture.normalized_emails(previous.get("emails"))
        raw["overture"] = {**m, "matched": True, "checked_at": now, "licence": "CDLA-Permissive-2.0"}
        lead.raw = raw
        from app.modules.leads import website_review

        replace_overture = overwrite and (lead.website_source or "").startswith(("overture:", "Overture"))
        if m["websites"] and not website_review.manual(lead) and (replace_overture or not lead.website):
            lead.website = m["websites"][0]
            lead.website_source = (
                f"overture:{m['place_id']} sim={m['similarity']} "
                f"dist={m['distance_m']}m conf={m['confidence']} at={now}"
            )
            website_set += 1
        if m["phones"]:
            phone_set += 1
        if m.get("emails"):
            email_set += 1
    db.commit()
    return {
        "leads": len(leads),
        "matched": matched,
        "website_set": website_set,
        "phone_found": phone_set,
        "email_found": email_set,
        "bbox": bbox,
        "places": len(places),
    }


# ---------- 自动筛选（名称规则 + Overture 品牌） ----------

SCREEN_RULES_VERSION = "name-rule-v2"
CAFE_WORDS = re.compile(
    r"\b(cafe|caf\u00e9|coffee|tearoom|tea room|espresso|bakery|patisserie|deli|juice|bubble tea)\b", re.I
)
CHAIN_NAMES = [
    "starbucks",
    "costa",
    "caffe nero",
    "pret",
    "greggs",
    "nando",
    "pizza express",
    "franco manca",
    "itsu",
    "wagamama",
    "leon",
    "five guys",
    "mcdonald",
    "kfc",
    "subway",
    "burger king",
    "pizza hut",
    "domino",
    "wasabi",
    "gail's",
    "gails",
    "taco bell",
    "chilango",
    "amorino",
    "wetherspoon",
    "zizzi",
    "prezzo",
    "byron",
    "honest burgers",
    "dishoom",
    "tortilla",
    "chipotle",
    "shake shack",
    "pizza pilgrims",
    "rosa's thai",
    "wingstop",
    "popeyes",
    "tim hortons",
    "black sheep coffee",
    "joe & the juice",
    "muffin break",
    "breakfast club",
    "bird & blend",
    "bird and blend",
    "the salad kitchen",
]
INSTITUTION_WORDS = re.compile(
    r"\b(school|college|university|hospital|nursery|care home|church|mosque|community|charity|canteen|staff)\b", re.I
)
PUB_WORDS = re.compile(r"\b(pub|tavern|arms|inn)\b", re.I)


def auto_screen(
    db: Session,
    batch: Batch,
    only_unchecked: bool = True,
    policy_data: dict | None = None,
    lead_ids: list[str] | None = None,
) -> dict:
    from app.modules.leads import policy

    selected = policy.Policy.model_validate(policy_data) if policy_data else policy.current(db)
    counts: dict[str, int] = {}
    preserved = 0
    for lead in list_leads(db, batch.id, None, None, 0, lead_ids=lead_ids):
        raw = dict(lead.raw or {})
        previous = raw.get("screening_auto")
        # 只重算仍与上次自动结果相同的记录；历史人工判断和手动修改保留。
        owned = (
            previous
            and previous.get("class") == lead.screening_class.value
            and previous.get("reason") == lead.screening_reason
        )
        legacy = (lead.screening_reason or "").startswith("name-rule-v2:")
        if raw.get("screening_manual") or (
            only_unchecked and lead.screening_class != ScreeningClass.unchecked and not owned and not legacy
        ):
            preserved += 1
            continue
        cls, reason, matches = policy.evaluate(lead, selected)
        lead.screening_class, lead.screening_reason = cls, reason
        raw["screening_auto"] = {"version": selected.version, "class": cls.value, "reason": reason, "matches": matches}
        lead.raw = raw
        counts[cls.value] = counts.get(cls.value, 0) + 1
    db.commit()
    return {"rules": selected.version, "counts": counts, "preserved": preserved}
