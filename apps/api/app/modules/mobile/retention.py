"""周期清理通知和执行截图，不依赖再次收到通知或结果。"""

import logging
import threading
from datetime import datetime, timedelta

from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import Session

from app.core.db import get_sessionmaker
from app.modules.mobile.models import Execution, ReplyNotification
from app.modules.sales import service

PENDING_RETENTION = timedelta(days=3)
RETENTION = timedelta(days=30)


def expired(now: datetime):
    return ((ReplyNotification.status == "pending") & (ReplyNotification.created_at < now - PENDING_RETENTION)) | (
        (ReplyNotification.status != "pending") & (ReplyNotification.created_at < now - RETENTION)
    )


def clean(db: Session) -> None:
    db.execute(delete(ReplyNotification).where(expired(service.now())))


def cleanup(db: Session) -> None:
    clean(db)
    value = Execution.result
    db.execute(
        update(Execution)
        .where(
            Execution.finished_at < service.now() - RETENTION,
            value.has_key("screenshot") | value["late_result"].has_key("screenshot"),
        )
        .values(result=value.op("-")("screenshot").op("#-")(array(["late_result", "screenshot"])))
        .execution_options(synchronize_session=False)
    )
    db.commit()


def run(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            with get_sessionmaker()() as db:
                cleanup(db)
        except Exception:
            logging.warning("手机通知与截图清理失败，将在下个周期重试")
        stop.wait(1800)
