"""Personal Gmail sender, separate from device heartbeats and shared Gmail OAuth."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "d187a0010001"
down_revision = "d186a0010001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mobile_gmail_binding",
        sa.Column("owner", sa.String(64), sa.ForeignKey("operator.username", ondelete="CASCADE"), primary_key=True),
        sa.Column(
            "device_id",
            UUID(as_uuid=True),
            sa.ForeignKey("mobile_device.id", ondelete="CASCADE"),
            unique=True,
            nullable=False,
        ),
        sa.Column("address", sa.String(254), unique=True, nullable=False),
        sa.Column("revision", UUID(as_uuid=True), nullable=False),
    )


def downgrade():
    op.drop_table("mobile_gmail_binding")
