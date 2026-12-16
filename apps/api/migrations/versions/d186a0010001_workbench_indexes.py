"""Communication, batch reporting and cleanup indexes."""

from alembic import op

revision = "d186a0010001"
down_revision = "d185a0010001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_manual_task_lead_id_updated_at", "manual_task", ["lead_id", "updated_at"])
    op.create_index("ix_event_lead_id_recorded_at", "event", ["lead_id", "recorded_at"])
    op.create_index("ix_audit_log_entity_action_entity_id", "audit_log", ["entity", "action", "entity_id"])
    op.create_index("ix_menu_asset_lead_id_updated_at", "menu_asset", ["lead_id", "updated_at"])
    op.create_index("ix_channel_eligibility_lead_id_updated_at", "channel_eligibility", ["lead_id", "updated_at"])
    op.create_index("ix_suppression_lead_id_scope", "suppression", ["lead_id", "scope"])
    op.create_index("ix_email_delivery_status_checked_at", "email_delivery", ["status", "checked_at"])
    op.create_index(
        "ix_mobile_reply_notification_status_created_at", "mobile_reply_notification", ["status", "created_at"]
    )
    op.create_index(
        "ix_mobile_execution_device_id_status_created_at", "mobile_execution", ["device_id", "status", "created_at"]
    )
    op.create_index("ix_batch_lead_lead_id_batch_id", "batch_lead", ["lead_id", "batch_id"])


def downgrade():
    op.drop_index("ix_manual_task_lead_id_updated_at", table_name="manual_task")
    op.drop_index("ix_event_lead_id_recorded_at", table_name="event")
    op.drop_index("ix_audit_log_entity_action_entity_id", table_name="audit_log")
    op.drop_index("ix_menu_asset_lead_id_updated_at", table_name="menu_asset")
    op.drop_index("ix_channel_eligibility_lead_id_updated_at", table_name="channel_eligibility")
    op.drop_index("ix_suppression_lead_id_scope", table_name="suppression")
    op.drop_index("ix_email_delivery_status_checked_at", table_name="email_delivery")
    op.drop_index("ix_mobile_reply_notification_status_created_at", table_name="mobile_reply_notification")
    op.drop_index("ix_mobile_execution_device_id_status_created_at", table_name="mobile_execution")
    op.drop_index("ix_batch_lead_lead_id_batch_id", table_name="batch_lead")
