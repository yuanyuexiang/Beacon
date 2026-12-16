"""有界 AI 调用记录：不存提示词、原文、联系人或密钥。"""

import json
import os
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

from app.core.config import get_settings

_usage: ContextVar[dict | None] = ContextVar("workflow_usage", default=None)


@contextmanager
def track_workflow(previous: dict | None):
    token = _usage.set(dict(previous or {"calls": 0, "failed": 0, "tokens": 0, "reported": 0}))
    try:
        yield
    finally:
        _usage.reset(token)


def current_usage() -> dict | None:
    value = _usage.get()
    return value.copy() if value else None


def count_usage(row: dict):
    counters = _usage.get()
    if counters is None:
        return
    counters["calls"] += 1
    counters["failed"] += int(row["status"] == "failed")
    usage = row.get("usage") or {}
    if not isinstance(usage, dict):
        return
    total = usage.get("total_tokens")
    if total is None:
        first = usage.get("input_tokens", usage.get("prompt_tokens"))
        second = usage.get("output_tokens", usage.get("completion_tokens"))
        if isinstance(first, int) and isinstance(second, int):
            total = first + second
    if isinstance(total, int) and total >= 0:
        counters["tokens"] += total
        counters["reported"] += 1


def recent() -> list[dict]:
    directory = get_settings().data_dir / "ai-calls"
    rows = []
    for path in sorted(directory.glob("*.json"), reverse=True)[:100]:
        try:
            rows.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return rows


@contextmanager
def observe(purpose: str, model: str, version: str):
    start = time.monotonic()
    row: dict = {"purpose": purpose, "model": model, "version": version, "usage": {}, "status": "succeeded"}
    try:
        yield row
    except Exception as exc:
        row["status"] = "failed"
        row["error_type"] = type(exc).__name__
        from app.integrations.llm import OutputInterrupted, ProviderUnavailable

        if isinstance(exc, OutputInterrupted):
            row.update(output_stop_reason=exc.reason, output_token_limit=exc.output_limit, usage=exc.usage)

        if isinstance(exc, ProviderUnavailable):
            row["error"] = str(exc)[:500]
        else:
            row["error"] = "模型输出校验未通过，请检查输入资料或重试"
        raise
    finally:
        count_usage(row)
        row["at"] = datetime.now(UTC).isoformat()
        row["duration_ms"] = round((time.monotonic() - start) * 1000)
        try:
            directory = get_settings().data_dir / "ai-calls"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{time.time_ns()}-{uuid.uuid4().hex}.json"
            with path.open("x") as output:
                os.chmod(path, 0o600)
                json.dump(row, output)
            for old in sorted(directory.glob("*.json"), reverse=True)[500:]:
                old.unlink(missing_ok=True)
        except OSError:
            pass
