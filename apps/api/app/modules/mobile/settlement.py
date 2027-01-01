"""设备结果与人工核对同步更新执行记录和任务。路由负责锁、身份校验和事务。"""

from typing import TYPE_CHECKING

from fastapi import HTTPException

from app.modules.mobile import mail
from app.modules.mobile.models import Execution
from app.modules.mobile.results import screenshot_jpeg
from app.modules.sales import service
from app.modules.sales.models import ManualTask, TaskStatus

if TYPE_CHECKING:
    from app.modules.mobile.routes import Resolution, ResultIn


def checked_result(j: Execution, body: "ResultIn") -> "ResultIn":
    """按网页确认时的快照核对回执。手机升级、降级均不能改变这次授权。"""
    code = body.reason_code
    app = mail.BY_RECEIPT.get(code or "")
    if not mail.is_mail(j.snapshot):
        if app or code == mail.DRAFT_OPENED or body.status == "submitted":
            raise HTTPException(422, "此任务不接受手机邮件回执")
        return body
    if body.screenshot:
        raise HTTPException(422, "手机邮件不接受截图")
    if app:
        if (
            j.snapshot.get("channel") != app.channel
            or j.snapshot.get("engine") != app.engine
            or j.snapshot.get("protocol") != app.protocol
            or j.snapshot.get("action") != mail.MAIL_ACTION
            or j.snapshot.get("sender_mode") != "current_app"
        ):
            raise HTTPException(422, f"此邮件没有授权 {app.label} 自动发送")
        if not j.started_at:
            raise HTTPException(409, "未完成发送前检查，不能记录手机邮件发送结果")
        if code and code in mail.THUNDERBIRD_RESULTS:
            status, detail = mail.THUNDERBIRD_RESULTS[code]
            if body.status != status:
                raise HTTPException(422, "Thunderbird 执行结果与回执不一致")
            return body.model_copy(update={"detail": detail})
        if code == app.folder_sent and body.status == "sent":
            # 只收本次尝试的回执，已发送文件夹内容和账号信息均留在手机。
            return body.model_copy(update={"detail": f"已在 {app.label}「已发送」中核对本次邮件"})
        if code == app.sent and body.status == "sent":
            return body.model_copy(update={"detail": f"{app.label} 已确认发送"})
        if code == app.not_clicked and body.status == "needs_action":
            return body
        raise HTTPException(422, f"{app.label} 发送结果与回执不一致")
    if code == mail.DRAFT_OPENED:
        if (
            j.snapshot.get("channel") != "gmail"
            or j.snapshot.get("protocol") != mail.COMPOSE_PROTOCOL
            or j.snapshot.get("engine") != mail.COMPOSE_ENGINE
            or body.status != "unknown"
            or not j.started_at
        ):
            raise HTTPException(422, "仅允许通过开始检查的手机 Gmail 预填任务报告已打开写信页")
        return body.model_copy(update={"detail": "已请求打开 Gmail 写信页。" + mail.DRAFT_INSTRUCTIONS})
    if body.status not in {"unknown", "failed", "needs_action"} or code in {"sent", "request_submitted"}:
        raise HTTPException(422, "缺少有效的手机邮件发送回执，不能记录已发送")
    if j.started_at and body.status != "unknown":
        raise HTTPException(409, "已进入发件阶段，需核对原邮件")
    return body


def apply_result(j: Execution, t: ManualTask, body: "ResultIn", owner: str) -> None:
    payload = {"status": body.status, "detail": body.detail}
    if body.reason_code:
        payload["reason_code"] = body.reason_code
    if body.screenshot:
        try:
            payload["screenshot"] = screenshot_jpeg(body.screenshot)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    if j.result and "resolution" in j.result:
        prior = j.result.get("late_result")
        if prior:
            if prior != payload:
                raise HTTPException(409, "迟到结果已归档，请核对")
            return
        # 设备重传此前的未知结果时，人工结论继续有效。
        if body.status == "unknown":
            return
        j.result = {**j.result, "late_result": payload}
        # 已人工确认发出的邮件收到迟到的提交记录时保留人工结论，反之须再次核对。
        if j.result["resolution"]["sent"] != (body.status in {"sent", "submitted"}):
            j.status, j.error = "unknown", "设备迟到结果与人工核对不一致，请再次核对"
            if j.result["resolution"]["sent"] and t.status == TaskStatus.sent_manual and t.execution_mode == "mobile":
                # 撤回由这次人工结算写入的统计，保留其他渠道独立发送的事实。
                t.sent_at = t.sent_recorded_at = t.sent_by = None
                t.status = TaskStatus.paused
                t.status_reason = j.error
        return
    if j.result and "status" in j.result:
        if {key: j.result.get(key) for key in payload} != payload:
            raise HTTPException(409, "该尝试已有结果，请人工核对，不能覆盖")
        return
    if body.status in {"sent", "submitted", "request_submitted"} and not j.started_at:
        raise HTTPException(409, "未完成发送前检查，不能记录已发送")
    j.status, j.result, j.finished_at, j.error = (
        body.status,
        {**(j.result or {}), **payload},
        service.now(),
        body.detail or None,
    )
    if body.status == "unknown" and (
        body.reason_code == mail.DRAFT_OPENED or body.reason_code in mail.THUNDERBIRD_RESULTS
    ):
        # 设备已回报本次动作结束。仅释放人工核对等待，保留尝试凭据和跨渠道防重。
        j.lease_until = None
    if body.status == "request_submitted" and j.snapshot.get("action", "direct_message") not in {
        "direct_message",  # The app may present a message request after navigation.
        "message_request",
        "connection_request",
        "inmail",
    }:
        raise HTTPException(409, "本次快照不是请求动作，不能记录请求已提交")
    if body.status == "sent" and j.snapshot.get("action") in {"connection_request", "contact_discovery"}:
        raise HTTPException(409, "此动作不能记录为私信已发送")
    if body.status in {"needs_action", "unavailable", "request_submitted"}:
        t.status_reason = (
            body.detail
            or {
                "needs_action": "请在手机处理",
                "unavailable": "该目标暂不可联系",
                "request_submitted": "联系请求已提交，等待对方接受",
            }[body.status]
        )
    if body.status == "unavailable":
        t.status = TaskStatus.completed
        t.status_reason = "已完成 · " + (body.detail or "目标无法联系")
    if body.status == "submitted":
        t.status = TaskStatus.completed
        t.status_reason = body.detail
    if body.status == "sent":
        t.status, t.sent_at, t.sent_recorded_at, t.sent_by = (
            TaskStatus.sent_manual,
            j.started_at,
            service.now(),
            owner,
        )
        t.status_reason = "通过绑定手机执行，设备已核对发送结果"


def reconcile(j: Execution, t: ManualTask, body: "Resolution", username: str) -> None:
    if j.lease_until and j.lease_until > service.now():
        raise HTTPException(409, "领取后 5 分钟内暂不能保存这条核对结果，其他任务可以继续执行")
    data = dict(j.result or {})
    if data.get("resolution"):
        data["previous_resolution"] = data["resolution"]
    j.result = {**data, "resolution": {"by": username, "reason": body.reason, "sent": body.sent}}
    j.status, j.finished_at, j.error = "sent" if body.sent else "failed", service.now(), body.reason
    if t.execution_mode != "mobile" and t.status == TaskStatus.sent_manual:
        return
    if body.sent:
        # 手机邮件由确认人本人的设备执行，代为核对的人单独记在 resolution.by。
        sender = j.confirmed_by if mail.is_mail(j.snapshot) else username
        t.status, t.sent_recorded_at, t.sent_by = TaskStatus.sent_manual, service.now(), sender
        # 写信页打开的时间不能作为发件时间。人工发送没有服务商时间戳，按核对时间登记。
        t.sent_at = (
            t.sent_recorded_at if j.snapshot.get("engine") == mail.COMPOSE_ENGINE else j.started_at or j.finished_at
        )
        t.status_reason = "人工核对手机发送结果：" + body.reason
    elif t.status == TaskStatus.paused and t.status_reason == "设备迟到结果与人工核对不一致，请再次核对":
        t.status_reason = "人工核对未发出，恢复前请复核联系条件"
