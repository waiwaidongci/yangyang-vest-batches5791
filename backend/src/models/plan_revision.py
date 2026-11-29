from sqlalchemy import ForeignKey, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class PlanRevision(Base):
    """Corrected measurements that replan a signed rack plan without replacing it."""

    __tablename__ = 'plan_revisions'

    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), primary_key=True)
    signed_run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), index=True)
    corrections: Mapped[list] = mapped_column(JSON)
    now_min: Mapped[int] = mapped_column(default=0)
    hung_batch_ids: Mapped[list] = mapped_column(JSON)
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))
