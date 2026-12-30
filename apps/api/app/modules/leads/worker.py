"""名单后台调度：数据库检查点恢复，名单 advisory lock 跨 commit 互斥。"""

import logging
import threading
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_sessionmaker
from app.core.models import Operator
from app.modules.leads import workflows
from app.modules.leads.models import Batch, Lead


def tick(db: Session) -> bool:
    tasks = db.scalars(
        select(workflows.Workflow)
        .where(
            workflows.Workflow.status.in_(["pending", "running"]),
            workflows.Workflow.params["background"].as_boolean() == True,  # noqa: E712
        )
        .order_by(workflows.Workflow.updated_at, workflows.Workflow.id)
        .limit(20)
    ).all()
    for task in tasks:
        batch = db.get(Batch, task.batch_id)
        if batch is None:
            continue
        try:
            with workflows.lock(db, batch):
                db.refresh(task)
                if task.status not in {"pending", "running"}:
                    continue
                actor = db.scalar(select(Operator).where(Operator.username == task.started_by))
                single = task.kind == "single"
                lead = db.get(Lead, uuid.UUID(task.params["lead_ids"][0])) if single else None
                member_allowed = bool(
                    single and actor and lead and actor.role == "member" and lead.assigned_to == actor.username
                )
                if (
                    not actor
                    or not actor.is_active
                    or actor.must_change_password
                    or (single and lead is None)
                    or (actor.role not in {"admin", "director"} and not member_allowed)
                ):
                    task.status = "failed"
                    task.error = "发起人的管理权限已失效，请由管理员重新继续任务"
                    workflows.save_progress(db, task)
                elif single:
                    from app.modules.leads import enrichment

                    if actor.role == "member":
                        from app.core.access import set_scope

                        set_scope(db, actor.username)
                        scoped_task = db.get(workflows.Workflow, task.id)
                        assert scoped_task is not None
                        task = scoped_task
                    enrichment.advance(db, batch, task, actor)
                else:
                    workflows.advance(db, batch, task)
                return True
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            db.rollback()
    return False


def run(stop: threading.Event) -> None:
    from app.modules.leads.source_import import backfill_next

    history_pending = True
    while not stop.is_set():
        worked = False
        try:
            with get_sessionmaker()() as db:
                worked = tick(db)
                if not worked and history_pending:
                    history_pending = backfill_next(db)
                    worked = history_pending
        except Exception:
            # 不打印可能包含网页/凭据的异常内容；检查点在下一轮恢复。
            logging.warning("名单后台调度失败，稍后从检查点恢复")
        stop.wait(1 if worked else 5)


def main() -> None:
    """可选独立进程，接到停止信号后让当前工作块完成检查点。"""
    import signal

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    run(stop)


if __name__ == "__main__":
    main()
