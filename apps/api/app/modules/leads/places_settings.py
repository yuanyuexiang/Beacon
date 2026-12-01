"""Administrator-only Places key management."""

import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.auth import current_operator
from app.core.config import get_settings
from app.core.db import get_db
from app.core.models import Operator
from app.integrations.google_places import PlacesError
from app.modules.leads import google_places, places_credentials


def admin(op: Operator = Depends(current_operator)) -> Operator:
    if op.role != "admin":
        raise HTTPException(403, "Google Places 连接由管理员维护")
    return op


router = APIRouter(prefix="/google-places/settings", tags=["places-settings"], dependencies=[Depends(admin)])


class Status(BaseModel):
    source: Literal["web", "environment", "unconfigured"]
    version: str | None


class Probe(BaseModel):
    key: str | None = Field(default=None, max_length=256, repr=False)


class SaveKey(BaseModel):
    key: str = Field(min_length=1, max_length=256, repr=False)
    version: str | None = Field(max_length=64)


def status(value: bytes | None) -> Status:
    if value is not None:
        return Status(source="web", version=places_credentials.version(value))
    return Status(source="environment" if get_settings().google_places_api_key else "unconfigured", version=None)


def current() -> Status:
    try:
        return status(places_credentials.stored())
    except OSError:
        raise HTTPException(503, "无法读取 Google Places 配置，请检查服务器数据目录") from None


def normalize(value: str) -> str:
    key = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", key):
        raise HTTPException(422, "请填写有效的 Google Places API Key")
    return key


def check_connection(db: Session, op: Operator, key: str | None) -> None:
    try:
        # Fixed sample and normal Text Search route to exercise the same key, proxy and request accounting.
        google_places._client(db, op, None, key_override=key).search("British Museum, London")
    except PlacesError as error:
        detail = str(error) if error.status != 409 else "Google 拒绝了查询，请核对 Key、Places API (New) 和项目设置"
        raise HTTPException(error.status, detail) from None


@router.get("", response_model=Status)
def read_settings(response: Response) -> Status:
    response.headers["Cache-Control"] = "no-store"
    return current()


@router.post("/test")
def test_settings(
    body: Probe, response: Response, db: Session = Depends(get_db), op: Operator = Depends(admin)
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    check_connection(db, op, normalize(body.key) if body.key is not None else None)
    return {"ok": True}


@router.put("", response_model=Status)
def update_settings(
    body: SaveKey, response: Response, db: Session = Depends(get_db), op: Operator = Depends(admin)
) -> Status:
    response.headers["Cache-Control"] = "no-store"
    key = normalize(body.key)
    previous = current()
    if previous.version != body.version:
        raise HTTPException(409, "Google Places 配置已被修改，请刷新状态后重新保存")
    check_connection(db, op, key)
    db.execute(text("SELECT pg_advisory_xact_lock(70931249)"))
    if current().version != body.version:
        raise HTTPException(409, "Google Places 配置已被修改，请刷新状态后重新保存")
    try:
        updated = status(places_credentials.save(key))
    except (OSError, ValueError):
        raise HTTPException(503, "无法保存 Google Places Key，请检查服务器数据目录和加密密钥") from None
    return updated
