"""Retire the Meta API channel: cancel unsent social deliveries and move social drafts/tasks to manual.

Historical accounts, conversations and deliveries are kept for the timeline. Deliveries whose
result is unknown stay unknown and are settled by an administrator; they are never re-sent.
"""

from alembic import op
import sqlalchemy as sa

revision = "d185a0010001"
down_revision = "d184a0010001"
branch_labels = None
depends_on = None

RETIRED = "Meta API 已停用"


def upgrade():
    connection = op.get_bind()
    connection.execute(
        sa.text(
            "UPDATE outreach_delivery SET status = 'cancelled', approval_token = NULL, last_error = :reason "
            "WHERE status IN ('preview', 'ready', 'queued', 'blocked', 'expired')"
        ),
        {"reason": RETIRED},
    )
    connection.execute(
        sa.text(
            "UPDATE outreach_delivery SET status = 'unknown', "
            "last_error = :reason || '；发送结果未知，请管理员在平台核对后结案，不会自动重发' "
            "WHERE status = 'sending'"
        ),
        {"reason": RETIRED},
    )
    connection.execute(
        sa.text("UPDATE channel_account SET connected = false, sending_enabled = false, queue_enabled = false")
    )
    connection.execute(
        sa.text(
            "UPDATE communication_draft SET execution_mode = 'manual' WHERE execution_mode = 'social' AND status = 'draft'"
        )
    )
    connection.execute(
        sa.text(
            "UPDATE manual_task SET execution_mode = 'manual' "
            "WHERE execution_mode = 'social' AND status IN ('pending', 'opened', 'paused') "
            "AND NOT EXISTS (SELECT 1 FROM outreach_delivery d WHERE d.task_id = manual_task.id "
            "AND d.status IN ('sending', 'unknown', 'sent'))"
        )
    )


def downgrade():
    # Data-only retirement; previous statuses are not restorable and the Meta service no longer exists.
    pass
