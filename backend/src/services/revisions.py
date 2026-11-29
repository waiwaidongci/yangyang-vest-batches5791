"""Queue a replan of a signed rack plan after late supplemental readings."""

import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import select

from src.constants.workflow import Decision, Role, RunStatus
from src.models.plan_revision import PlanRevision
from src.models.review import Review
from src.models.run import Run
from src.services.audit import record, utc_stamp
from src.services.queue import notify_worker

_LIVE = (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.COMPLETED)


def create_revision(session, signed_run_id, payload, actor):
    """Queue a replan; replaying the same late readings returns the original run."""
    signed = session.scalar(select(Run).where(Run.id == signed_run_id).with_for_update())
    if signed is None:
        raise LookupError('找不到原签核单')
    review = session.get(Review, signed_run_id)
    if signed.status != RunStatus.COMPLETED or not review or review.decision != Decision.APPROVED:
        raise HTTPException(409, '只有签核通过且计算完成的排架单可以按更正读数重排')

    corrections = sorted(
        (correction.model_dump(exclude_none=True) for correction in payload.corrections),
        key=lambda correction: correction['batch_id'],
    )
    hung = sorted(set(payload.hung_batch_ids))
    _validate_batches(signed, corrections, hung)
    existing = _matching_revision(session, signed_run_id, corrections, payload.now_min, hung)
    if existing is not None:
        return existing

    run = Run(label=_revision_label(signed.label), dataset_id=signed.dataset_id, created_by=actor.id,
              created_at=utc_stamp(), status=RunStatus.QUEUED, settings=dict(signed.settings))
    session.add(run)
    session.flush()
    session.add(PlanRevision(run_id=run.id, signed_run_id=signed_run_id, corrections=corrections,
                             now_min=payload.now_min, hung_batch_ids=hung,
                             created_by=actor.id, created_at=run.created_at))
    record(session, 'revision.queued', run.id, actor.id)
    session.commit()
    notify_worker()
    return run


def _revision_label(label):
    """Keep the run label within the stored 140-character limit."""
    suffix = '（更正重排）'
    return label[:140 - len(suffix)] + suffix


def _validate_batches(signed, corrections, hung):
    """Reject late readings for batches outside the signed ledger, before queueing."""
    items = (signed.result or {}).get('items', [])
    known = {item['batch_id'] for item in items}
    placements = {item['batch_id']: item for item in items}
    seen = set()
    for correction in corrections:
        batch_id = correction['batch_id']
        if batch_id not in known:
            raise ValueError(f'更正读数指向原签核单没有的批次：{batch_id}')
        if batch_id in seen:
            raise ValueError(f'同一批次只接受一条更正读数：{batch_id}')
        seen.add(batch_id)
    for batch_id in hung:
        if batch_id not in known:
            raise ValueError(f'已上架批次不在原签核单中：{batch_id}')
        if placements[batch_id]['rack_wave'] is None:
            raise ValueError(f'批次 {batch_id} 在原签核单中没有架位，不能标记为已上架')


def _matching_revision(session, signed_run_id, corrections, now_min, hung):
    """Return a live revision with the identical correction set.

    Replaying the same late readings is idempotent. A different set becomes a new
    list, so several late records can be folded in over time.
    """
    candidates = session.scalars(
        select(Run).join(PlanRevision, PlanRevision.run_id == Run.id)
        .where(PlanRevision.signed_run_id == signed_run_id)
        .where(Run.status.in_(_LIVE))
        .order_by(Run.id)
    )
    for run in candidates:
        revision = session.get(PlanRevision, run.id)
        if (revision.corrections == corrections and revision.now_min == now_min
                and sorted(revision.hung_batch_ids or []) == hung):
            return run
    return None


def list_revisions(session, signed_run_id, actor):
    if session.get(Run, signed_run_id) is None:
        raise LookupError('找不到原签核单')
    statement = (
        select(Run, Review).join(PlanRevision, PlanRevision.run_id == Run.id)
        .outerjoin(Review, Review.run_id == Run.id)
        .where(PlanRevision.signed_run_id == signed_run_id)
        .order_by(Run.id)
    )
    if actor.role == Role.VIEWER:
        statement = statement.where(Review.decision == Decision.APPROVED)
    return [(run, review) for run, review in session.execute(statement)]


def revision_detail(session, run):
    """Request context for a queued replan, shown beside its results."""
    revision = session.get(PlanRevision, run.id)
    if revision is None:
        return None
    return {
        'signed_run_id': revision.signed_run_id,
        'now_min': revision.now_min,
        'hung_batch_ids': list(revision.hung_batch_ids or []),
        'corrections': revision.corrections,
        'corrections_digest': _digest(revision.corrections),
    }


def _digest(corrections):
    encoded = json.dumps(corrections, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode()).hexdigest()
