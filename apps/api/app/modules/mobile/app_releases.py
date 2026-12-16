"""Admin-reviewed Android releases and short-lived, APK-only phone downloads."""

import base64
import hashlib
import hmac
import json
import logging
import os
import shutil
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from app.core import audit
from app.core.auth import current_operator
from app.core.config import get_settings
from app.core.db import get_db
from app.core.models import AuditLog, Operator
from app.modules.mobile import apk_uploads, apktools

router = APIRouter(prefix="/mobile/app", tags=["mobile-app"])
public_router = APIRouter(prefix="/api/mobile/app-download", tags=["mobile-app"])
MAX_BYTES = 256 * 1024**2
LINK_SECONDS = 15 * 60
# Public certificate fingerprints from the distributed 1.0.0 APK and the dedicated release key.
LEGACY_DEBUG_SIGNER = "fac61745dc0903786fb9ede62a962b399f7348f0bb6f899b8332667591033b9c"
RELEASE_SIGNER = "036bccb24ab07939f3f23624dcf9ac8842f7ede795deda2454e699ab564984c9"
logger = logging.getLogger(__name__)


def admin(op: Operator) -> None:
    if op.role != "admin":
        raise HTTPException(403, "仅管理员可以上传或发布安装包")


def directory() -> Path:
    folder = get_settings().data_dir / "mobile-apps"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def uploads(db: Session) -> list[dict]:
    return [
        dict(r.after or {}, id=r.entity_id)
        for r in db.scalars(
            select(AuditLog).where(
                AuditLog.action == "mobile_app_uploaded",
                AuditLog.entity == "mobile_app",
            )
        )
    ]


def publications(db: Session) -> list[dict]:
    return sorted(
        [
            r.after or {}
            for r in db.scalars(
                select(AuditLog).where(
                    AuditLog.action == "mobile_app_published",
                    AuditLog.entity == "mobile_app",
                )
            )
        ],
        key=lambda r: r["published_at"],
        reverse=True,
    )


class ReleaseHistory:
    """Only the first publication or an explicit migration can establish a signing certificate."""

    def __init__(self, db: Session):
        self.history = publications(db)
        self.items = {r["id"]: r for r in uploads(db)}
        self.published_ids = {p["release_id"] for p in self.history}
        self.current = self.version(self.history[0]) if self.history else None
        migration = next((p for p in self.history if p.get("signer_migration")), None)
        self.migrated = migration is not None
        self.pinned = self.version(migration or self.history[-1])["signer_sha256"] if self.history else None

    def version(self, publication: dict) -> dict:
        return {**self.items[publication["release_id"]], **publication}

    def previous(self) -> dict | None:
        if self.current:
            for p in self.history:
                if p["release_id"] != self.current["id"]:
                    item = self.version(p)
                    return item if self.matches(item) else None
        return None

    def matches(self, item: dict) -> bool:
        return not self.pinned or hmac.compare_digest(self.pinned, item["signer_sha256"])

    def can_migrate(self, item: dict) -> bool:
        return (
            not self.migrated
            and self.pinned == LEGACY_DEBUG_SIGNER
            and self.current is not None
            and self.current["signer_sha256"] == LEGACY_DEBUG_SIGNER
            and item["package"] == apktools.PACKAGE
            and item["signer_sha256"] == RELEASE_SIGNER
            and not item.get("development_signature")
            and item["version_code"] > self.current["version_code"]
        )

    def check_signer(self, item: dict) -> None:
        if not self.matches(item) and not self.can_migrate(item):
            if self.pinned == LEGACY_DEBUG_SIGNER and item["signer_sha256"] == RELEASE_SIGNER:
                raise HTTPException(409, "切换正式签名需要更高构建号的正式安装包")
            raise HTTPException(409, "签名与已发布版本不一致，无法覆盖安装，请使用原签名密钥重新构建")


def artifact(item: dict) -> Path:
    path = directory() / (item["sha256"] + ".apk")
    if not path.is_file() or path.stat().st_size != item["size"]:
        raise HTTPException(409, "安装包文件缺失或不完整，请联系管理员重新上传")
    return path


@router.get("")
def catalog(db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    releases = ReleaseHistory(db)
    drafts = []
    if op.role == "admin":
        for item in releases.items.values():
            if item["id"] in releases.published_ids:
                continue
            migration = releases.can_migrate(item)
            if releases.matches(item) or migration:
                drafts.append({**item, "requires_signer_migration": migration})
    return {
        "current": releases.current,
        "previous": releases.previous(),
        "drafts": sorted(drafts, key=lambda r: r["uploaded_at"], reverse=True),
        "legacy_reinstall_required": releases.migrated,
        "max_bytes": MAX_BYTES,
        "server": get_settings().mobile_public_url,
        "validator_available": apktools.available() if op.role == "admin" else None,
    }


@router.post("/uploads", status_code=201)
async def upload(request: Request, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    admin(op)
    try:
        length = int(request.headers.get("content-length", "0"))
    except ValueError as exc:
        raise HTTPException(400, "上传长度无效") from exc
    if length > MAX_BYTES:
        raise HTTPException(413, "安装包不能超过 256 MB")
    fd, name = tempfile.mkstemp(prefix="upload-", suffix=".apk", dir=directory())
    temporary = Path(name)
    size, digest = 0, hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as stream:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, "安装包不能超过 256 MB")
                digest.update(chunk)
                stream.write(chunk)
        if not size:
            raise HTTPException(422, "安装包为空")
        return await save_upload(temporary, size, digest.hexdigest(), db, op)
    except ClientDisconnect as exc:
        logger.warning("APK upload interrupted: expected_bytes=%s received_bytes=%s", length, size)
        raise HTTPException(408, "安装包上传连接中断，请重新上传") from exc
    finally:
        temporary.unlink(missing_ok=True)


async def save_upload(temporary: Path, size: int, checksum: str, db: Session, op: Operator):
    info = await run_in_threadpool(apktools.inspect, temporary)
    db.execute(text("SELECT pg_advisory_xact_lock(71801801)"))
    releases = ReleaseHistory(db)
    releases.check_signer(info)
    existing = next((r for r in releases.items.values() if r["sha256"] == checksum), None)
    destination = directory() / (checksum + ".apk")
    # Atomic replace also repairs a missing file from an incomplete backup restore.
    os.replace(temporary, destination)
    if existing:
        return {**existing, "already_published": existing["id"] in releases.published_ids}
    identity = str(uuid.uuid4())
    item = {
        **info,
        "id": identity,
        "sha256": checksum,
        "size": size,
        "uploaded_at": datetime.now(UTC).isoformat(),
        "uploaded_by": op.username,
    }
    audit.record(db, op, "mobile_app_uploaded", "mobile_app", identity, after=item)
    db.commit()
    return item


class UploadStart(BaseModel):
    size: int = Field(gt=0, le=MAX_BYTES)


@router.post("/uploads/start", status_code=201)
def start_upload(body: UploadStart, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    admin(op)
    identity = apk_uploads.begin(directory(), str(op.id), body.size)
    return {"upload_id": identity, "chunk_bytes": apk_uploads.CHUNK_BYTES}


@router.put("/uploads/{identity}/chunks")
async def upload_chunk(
    identity: uuid.UUID,
    request: Request,
    offset: int,
    op: Operator = Depends(current_operator),
):
    admin(op)
    body = bytearray()
    try:
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > apk_uploads.CHUNK_BYTES:
                raise HTTPException(413, "上传分段不能超过 2 MB")
    except ClientDisconnect as exc:
        raise HTTPException(408, "该分段上传中断，请重新上传") from exc
    with apk_uploads.locked(directory(), identity, str(op.id)) as (path, meta):
        received = apk_uploads.append(path, meta["size"], offset, bytes(body))
        return {"received": received, "size": meta["size"]}


@router.post("/uploads/{identity}/finish", status_code=201)
async def finish_upload(
    identity: uuid.UUID,
    db: Session = Depends(get_db),
    op: Operator = Depends(current_operator),
):
    admin(op)
    with apk_uploads.locked(directory(), identity, str(op.id)) as (path, meta):
        temporary = path / "data.apk"
        if temporary.stat().st_size != meta["size"]:
            raise HTTPException(409, "安装包尚未上传完整")
        with temporary.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        result = await save_upload(temporary, meta["size"], checksum, db, op)
        shutil.rmtree(path)
        return result


@router.delete("/uploads/{identity}", status_code=204)
def cancel_upload(identity: uuid.UUID, op: Operator = Depends(current_operator)):
    admin(op)
    with apk_uploads.locked(directory(), identity, str(op.id)) as (path, _):
        shutil.rmtree(path)


class PublishIn(BaseModel):
    expected_current_id: uuid.UUID | None = Field(...)
    notes: str = Field(default="", max_length=3000)
    rollback: bool = False
    confirm_signer_migration: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.post("/{identity}/publish")
def publish(
    identity: uuid.UUID, body: PublishIn, db: Session = Depends(get_db), op: Operator = Depends(current_operator)
):
    admin(op)
    db.execute(text("SELECT pg_advisory_xact_lock(71801801)"))
    releases = ReleaseHistory(db)
    current = releases.current
    if (str(body.expected_current_id) if body.expected_current_id else None) != (current["id"] if current else None):
        raise HTTPException(409, "当前发布版本已变化，请刷新后重新确认")
    item = releases.items.get(str(identity))
    if not item:
        raise HTTPException(404, "安装包不存在")
    releases.check_signer(item)
    migrating = releases.can_migrate(item)
    if migrating:
        if body.rollback or body.confirm_signer_migration != item["signer_sha256"]:
            raise HTTPException(409, "请单独确认切换正式签名，旧签名手机需卸载重装并重新配对")
    elif body.confirm_signer_migration is not None:
        raise HTTPException(409, "当前版本无需切换签名，请刷新后重新确认")
    if body.rollback:
        previous = releases.previous()
        if not previous or str(identity) != previous["id"]:
            raise HTTPException(409, "只能回退到相同签名的上一发布版本")
    elif current and item["version_code"] < current["version_code"]:
        raise HTTPException(409, "不能将旧版本作为更新发布，请使用回退操作")
    path = artifact(item)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
            raise HTTPException(409, "安装包内容已变化，请重新上传")
    publication = {
        "release_id": str(identity),
        "notes": body.notes.strip(),
        "rollback": body.rollback,
        "published_at": datetime.now(UTC).isoformat(),
        "published_by": op.username,
    }
    if migrating and current:
        verified = apktools.inspect(path)
        if not releases.can_migrate(verified) or verified["version_code"] != item["version_code"]:
            raise HTTPException(409, "签名或构建号复核失败，请重新上传")
        publication["signer_migration"] = {
            "from_release_id": current["id"],
            "from_sha256": current["signer_sha256"],
            "to_sha256": verified["signer_sha256"],
        }
    audit.record(
        db,
        op,
        "mobile_app_published",
        "mobile_app",
        identity,
        after=publication,
    )
    db.commit()
    return {"ok": True}


def token_signature(value: str) -> str:
    return hmac.new(get_settings().secret_key.encode(), ("mobile-apk:" + value).encode(), hashlib.sha256).hexdigest()


@router.post("/download-link")
def download_link(db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    if op.role not in {"admin", "director", "member"}:
        raise HTTPException(403, "只读账号不能获取安装包下载链接")
    current = ReleaseHistory(db).current
    if not current:
        raise HTTPException(404, "管理员尚未发布安装包")
    identity = current["id"]
    artifact(current)
    expires = int(time.time()) + LINK_SECONDS
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "release_id": identity,
                    "issuer": str(op.id),
                    "session_version": op.session_version,
                    "expires": expires,
                },
                separators=(",", ":"),
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    token = payload + "." + token_signature(payload)
    return {
        "path": f"/api/mobile/app-download/{identity}?token={token}",
        "expires_at": datetime.fromtimestamp(expires, UTC),
    }


@public_router.get("/{identity}")
def download(identity: uuid.UUID, token: str, db: Session = Depends(get_db)):
    try:
        if len(token) > 2048:
            raise ValueError()
        payload, signature = token.split(".")
        if not hmac.compare_digest(signature, token_signature(payload)):
            raise ValueError()
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if data["release_id"] != str(identity) or int(data["expires"]) <= time.time():
            raise ValueError()
        issuer = db.get(Operator, uuid.UUID(data["issuer"]))
        if (
            not issuer
            or not issuer.is_active
            or issuer.must_change_password
            or issuer.role not in {"admin", "director", "member"}
        ):
            raise ValueError()
        if data["session_version"] != issuer.session_version:
            raise ValueError()
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(403, "下载链接已失效，请回到“我的手机”重新获取") from exc
    releases = ReleaseHistory(db)
    if str(identity) not in releases.published_ids:
        raise HTTPException(404, "安装包尚未发布")
    item = releases.items[str(identity)]
    if not releases.matches(item):
        raise HTTPException(403, "安装包签名已更换，请回到“我的手机”重新获取下载链接")
    return FileResponse(
        artifact(item),
        media_type="application/vnd.android.package-archive",
        filename=f"Beacon-{item['version_code']}-{item['sha256'][:8]}.apk",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Checksum-SHA256": item["sha256"],
            "Referrer-Policy": "no-referrer",
        },
    )
