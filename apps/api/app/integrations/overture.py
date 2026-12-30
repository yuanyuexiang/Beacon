"""Overture Maps Places：按边界框下载 GeoParquet（overturemaps-py，CDLA-Permissive-2.0 数据），本地缓存；
按距离 + 名称相似度匹配 FSA 门店，补官网/电话/邮箱/社交。只保存许可允许的字段，并记录来源与置信度。"""

import hashlib
import json
import math
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

STOP = {"the", "ltd", "limited", "restaurant", "cafe", "bar", "london", "kitchen", "and", "amp", "co", "uk"}
BBox = tuple[float, float, float, float]


@dataclass
class Place:
    id: str
    name: str
    lon: float
    lat: float
    confidence: float | None
    websites: list[str]
    phones: list[str]
    socials: list[str]
    category: str | None
    postcode: str | None
    brand: str | None = None
    emails: list[str] = field(default_factory=list)


def normalized_emails(values: object) -> list[str]:
    """沿用官网的完整邮箱校验，过滤占位地址、平台邮箱和文件名。"""
    from app.integrations.website_contacts import _email

    if not isinstance(values, list):
        return []
    return sorted({email for value in values if isinstance(value, str) and (email := _email(value))})


def bbox_key(bbox: BBox) -> str:
    return hashlib.sha256(json.dumps([round(x, 4) for x in bbox]).encode()).hexdigest()[:12]


def cache_path(bbox: BBox, data_dir: Path) -> Path:
    return data_dir / "overture" / f"place_{bbox_key(bbox)}.parquet"


def ensure_places(bbox: BBox, data_dir: Path, release: str | None = None) -> Path:
    """下载（或复用缓存）边界框内的 place 数据。返回 parquet 路径。"""
    out = cache_path(bbox, data_dir)
    if out.exists():
        return out
    import pyarrow as pa
    import pyarrow.parquet as pq
    from overturemaps import core

    reader = (
        core.record_batch_reader("place", bbox) if release is None else core.record_batch_reader("place", bbox, release)
    )
    batches = list(reader)
    out.parent.mkdir(parents=True, exist_ok=True)
    tbl = pa.Table.from_batches(batches) if batches else pa.table({"id": pa.array([], pa.string())})
    pq.write_table(tbl, out)
    (out.with_suffix(".meta.json")).write_text(
        json.dumps({"bbox": bbox, "rows": tbl.num_rows, "release": release or "latest"})
    )
    return out


def read_cached_emails(path: Path, place_ids: set[str]) -> dict[str, list[str]]:
    """只读现有文件的两列。旧版无邮箱、缺失或损坏的缓存都按未命中处理。"""
    if not place_ids:
        return {}
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    found: dict[str, list[str]] = {}
    try:
        if not path.is_file():
            return {}
        with pq.ParquetFile(path) as source:
            if not {"id", "emails"} <= set(source.schema_arrow.names):
                return {}
            wanted = pa.array(sorted(place_ids))
            for batch in source.iter_batches(batch_size=4096, columns=["id", "emails"], use_threads=False):
                keys = batch.column("id").cast(pa.string())
                matches = pc.is_in(keys, value_set=wanted)
                for i in pc.indices_nonzero(matches).to_pylist():
                    if emails := normalized_emails(batch.column("emails")[i].as_py()):
                        found[keys[i].as_py()] = emails
                if len(found) == len(place_ids):
                    break
    except (OSError, pa.ArrowException, ValueError, TypeError):
        return {}
    return found


def _place_rows(path: Path) -> Iterator[dict]:
    import pyarrow.parquet as pq

    columns = [
        "id",
        "geometry",
        "names",
        "confidence",
        "websites",
        "phones",
        "emails",
        "socials",
        "basic_category",
        "addresses",
        "brand",
    ]
    with pq.ParquetFile(path) as source:
        if "geometry" not in source.schema_arrow.names:
            return
        for batch in source.iter_batches(batch_size=4096, columns=columns):
            yield from batch.to_pylist()


def load_places(path: Path) -> list[Place]:
    out: list[Place] = []
    for r in _place_rows(path):
        try:
            lon, lat = struct.unpack_from("<dd", r["geometry"], 5)  # WKB Point (little-endian)
        except Exception:
            continue
        addr = (r.get("addresses") or [None])[0] or {}
        out.append(
            Place(
                id=r.get("id") or "",
                name=((r.get("names") or {}).get("primary")) or "",
                lon=lon,
                lat=lat,
                confidence=r.get("confidence"),
                websites=list(r.get("websites") or []),
                phones=list(r.get("phones") or []),
                emails=normalized_emails(r.get("emails")),
                socials=list(r.get("socials") or []),
                category=r.get("basic_category"),
                postcode=addr.get("postcode") if isinstance(addr, dict) else None,
                brand=_brand(r.get("brand")),
            )
        )
    return out


def _brand(b: Any) -> str | None:
    if not isinstance(b, dict):
        return None
    names = b.get("names") or {}
    return names.get("primary") if isinstance(names, dict) else None


def _tokens(s: str) -> set[str]:
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return {t for t in s.split() if t not in STOP}


def similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return math.hypot((lon1 - lon2) * math.cos(math.radians(lat1)) * 111320, (lat1 - lat2) * 110540)


def match(
    name: str, lat: float, lon: float, places: list[Place], max_m: float = 200, min_sim: float = 0.5
) -> dict[str, Any] | None:
    best: tuple[float, float, Place] | None = None
    for p in places:
        d = distance_m(lat, lon, p.lat, p.lon)
        if d > max_m:
            continue
        s = similarity(name, p.name)
        if s >= min_sim and (best is None or (s, -d) > (best[0], -best[1])):
            best = (s, d, p)
    if best is None:
        return None
    s, d, p = best
    return {
        "place_id": p.id,
        "name": p.name,
        "similarity": round(s, 3),
        "distance_m": round(d),
        "confidence": p.confidence,
        "websites": p.websites,
        "phones": p.phones,
        "emails": p.emails,
        "socials": p.socials,
        "category": p.category,
        "postcode": p.postcode,
        "brand": p.brand,
    }
