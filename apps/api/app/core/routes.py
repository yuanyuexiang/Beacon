"""认证与受控文件路由。"""

import mimetypes
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core import audit, throttle
from app.core.auth import (
    DUMMY_HASH,
    clear_session_cookie,
    current_operator,
    hash_password,
    lock_current,
    make_session_token,
    set_session_cookie,
    verify_password,
)
from app.core.config import get_settings
from app.core.db import get_db
from app.core.files import UnsafePathError, resolve_within
from app.core.models import Operator

router = APIRouter()


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256, repr=False)


class MeOut(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str | None
    avatar_url: str | None
    role: str
    must_change_password: bool

    model_config = {"from_attributes": True}


@router.post("/auth/login", response_model=MeOut)
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)) -> Operator:
    ip, user = throttle.client_ip(request), body.username.casefold()
    keys = (
        (throttle.LOGIN_USER_IP, f"{user}|{ip}"),
        (throttle.LOGIN_IP, ip),
        (throttle.LOGIN_USER, user),
    )
    throttle.check(*keys)
    # 口令校验在全局锁外完成，避免并发错误登录拖住改密、退出等需要同一把锁的操作。
    candidate = db.scalar(select(Operator).where(Operator.username == body.username))
    verified_hash = candidate.password_hash if candidate is not None else DUMMY_HASH
    valid = verify_password(body.password, verified_hash) and candidate is not None
    db.rollback()
    db.execute(text("SELECT pg_advisory_xact_lock(70931248)"))
    op = db.scalar(select(Operator).where(Operator.username == body.username).execution_options(populate_existing=True))
    if not valid or op is None or not op.is_active or op.password_hash != verified_hash:
        for t, key in keys:
            t.fail(key)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "用户名或口令错误")
    throttle.LOGIN_USER_IP.reset(f"{user}|{ip}")
    set_session_cookie(response, make_session_token(str(op.id), op.session_version))
    audit.record(db, op, "login", "operator", op.id)
    db.commit()
    return op


@router.post("/auth/logout", status_code=204)
def logout(response: Response, db: Session = Depends(get_db), op: Operator = Depends(current_operator)) -> Response:
    lock_current(db, op)
    op.session_version += 1
    audit.record(db, op, "logout", "operator", op.id)
    db.commit()
    clear_session_cookie(response)
    response.status_code = 204
    return response


@router.get("/auth/me", response_model=MeOut)
def me(op: Operator = Depends(current_operator)) -> Operator:
    return op


class ProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, max_length=80)


class ChangePasswordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=256, repr=False)
    new_password: str = Field(min_length=8, max_length=128, repr=False)


@router.patch("/auth/profile", response_model=MeOut)
def profile(body: ProfileIn, db: Session = Depends(get_db), op: Operator = Depends(current_operator)) -> Operator:
    lock_current(db, op)
    previous = op.display_name
    op.display_name = (body.display_name or "").strip() or None
    audit.record(
        db,
        op,
        "profile_updated",
        "operator",
        op.id,
        before={"display_name": previous},
        after={"display_name": op.display_name},
    )
    db.commit()
    return op


@router.post("/auth/password", response_model=MeOut)
def password(
    body: ChangePasswordIn, response: Response, db: Session = Depends(get_db), op: Operator = Depends(current_operator)
) -> Operator:
    lock_current(db, op)
    if not verify_password(body.current_password, op.password_hash):
        raise HTTPException(400, "当前密码不正确")
    if verify_password(body.new_password, op.password_hash):
        raise HTTPException(422, "新密码不能与当前密码相同")
    op.password_hash = hash_password(body.new_password)
    op.must_change_password = False
    op.session_version += 1
    audit.record(db, op, "password_changed", "operator", op.id, after={"sessions_revoked": True})
    db.commit()
    # 当前窗口获得新会话，其他旧会话失效。
    set_session_cookie(response, make_session_token(str(op.id), op.session_version))
    return op


# 只开放菜单证据与样稿目录；密钥、安装包、网页缓存、AI 调用记录等目录一律不可下载。
SERVED_FOLDERS = {"evidence", "content"}
# 证据可能是外部网站原样保存的 HTML：以无脚本、独立来源的沙箱返回，避免在工作台同源执行。
# PDF 与图片不加 sandbox，否则浏览器内置 PDF 查看器会被拦截。
ACTIVE_TYPES = {"text/html", "application/xhtml+xml", "image/svg+xml", "text/xml", "application/xml"}
SANDBOX = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"


def file_headers(path: Path) -> dict[str, str]:
    headers = {"X-Content-Type-Options": "nosniff"}
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if media in ACTIVE_TYPES or media.startswith("text/"):
        headers["Content-Security-Policy"] = SANDBOX
    return headers


@router.get("/files/{rel_path:path}")
def get_file(rel_path: str, op: Operator = Depends(current_operator), db: Session = Depends(get_db)) -> FileResponse:
    """受控文件下载：需登录；路径限定在数据目录内。"""
    try:
        p = resolve_within(rel_path)
    except UnsafePathError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e
    parts = p.relative_to(get_settings().data_dir.resolve()).parts
    # 大小写不敏感的文件系统（macOS）上 AI/ 与 ai/ 是同一目录，按 casefold 比较。
    if len(parts) < 2 or parts[0].casefold() not in SERVED_FOLDERS:
        raise HTTPException(404, "文件不存在")
    if op.role == "member":
        from sqlalchemy import or_

        from app.modules.content.models import ContentPiece
        from app.modules.menus.models import MenuAsset

        key = p.relative_to(get_settings().data_dir.resolve()).as_posix()
        asset = db.scalar(select(MenuAsset.id).where(MenuAsset.storage_path == key))
        content = db.scalar(
            select(ContentPiece.id).where(
                or_(ContentPiece.storage_path_html == key, ContentPiece.storage_path_png == key)
            )
        )
        if not asset and not content:
            raise HTTPException(404, "文件不存在或无访问权限")
    if not p.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "文件不存在")
    return FileResponse(p, headers=file_headers(p))
