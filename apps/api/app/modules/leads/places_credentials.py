"""Resolve the workspace's encrypted Places override or its deployment default."""

import hashlib
import os
import tempfile
from pathlib import Path

from cryptography.fernet import InvalidToken

from app.core.config import get_settings
from app.integrations.google_places import PlacesError
from app.modules.ai.configuration import cipher


def path() -> Path:
    # The existing AI directory is private to the server and backed up with the data volume.
    return get_settings().data_dir / "ai" / "places-key.enc"


def stored() -> bytes | None:
    try:
        return path().read_bytes()
    except FileNotFoundError:
        return None


def configured() -> bool:
    return path().is_file() or bool(get_settings().google_places_api_key)


def effective_key() -> str | None:
    try:
        value = stored()
        if value is None:
            return get_settings().google_places_api_key
        return cipher().decrypt(value).decode()
    except (InvalidToken, OSError, ValueError):
        raise PlacesError("无法读取已保存的 Google Places Key，请在设置中重新填写或联系管理员恢复备份", 503) from None


def version(value: bytes | None) -> str | None:
    return hashlib.sha256(value).hexdigest() if value is not None else None


def save(key: str) -> bytes:
    encrypted = cipher().encrypt(key.encode())
    destination = path()
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(encrypted)
            output.flush()
            os.fsync(output.fileno())
            output.close()
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    return encrypted
