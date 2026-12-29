"""汇总导入全部模型，供 Alembic 与测试使用。"""

from app.core.models import AuditLog, Operator  # noqa: F401
from app.core.models_base import Base
from app.modules.ai.models import AIConfiguration  # noqa: F401
from app.modules.content.models import Approval, ContentPiece  # noqa: F401
from app.modules.directory.models import Authority, Change, Entry, Region, SyncRun, WorkerStatus  # noqa: F401
from app.modules.gmail.models import EmailDelivery  # noqa: F401
from app.modules.leads.models import Batch, BatchLead, ImportRun, Lead  # noqa: F401
from app.modules.leads.runs import BatchJob, BatchRun  # noqa: F401
from app.modules.leads.workflows import Workflow  # noqa: F401
from app.modules.menus.models import AnalysisCorrection, MenuAnalysis, MenuAsset  # noqa: F401
from app.modules.outreach.models import ChannelAccount, Conversation, ConversationEvent, OutreachDelivery  # noqa: F401
from app.modules.sales.models import ChannelEligibility, CostEntry, Event, ManualTask, Suppression  # noqa: F401
from app.modules.sales.preparation import ConversationRead, Preparation  # noqa: F401

__all__ = ["Base"]

from app.modules.mobile.models import (  # noqa: F401, E402
    Device,
    Execution,
    GmailBinding,
    Pairing,
    ReplyNotification,
    ReplyThread,
)
