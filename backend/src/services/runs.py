import json

from fastapi import HTTPException
from sqlalchemy import select

from src.constants.workflow import Decision, Role, RunStatus
from src.domain.spec import PARAMETERS
from src.models.plan_revision import PlanRevision
from src.models.review import Review
from src.models.run import Run
from src.services.audit import record, utc_stamp
from src.services.catalog import get_dataset
from src.services.queue import notify_worker


def run_info(run, review):
    fields = ('id', 'label', 'dataset_id', 'created_at', 'status', 'settings')
    revision = run.plan_revision
    return {**{key: getattr(run, key) for key in fields}, 'decision': review.decision if review else None,
            'signed_run_id': revision.signed_run_id if revision else None}


def list_runs(session, actor):
    statement = select(Run, Review).outerjoin(Review, Run.id == Review.run_id).order_by(Run.id.desc()).limit(100)
    if actor.role == Role.VIEWER:
        statement = statement.where(Review.decision == Decision.APPROVED)
    return [run_info(run, review) for run, review in session.execute(statement)]


def get_run(session, run_id, actor):
    run = session.get(Run, run_id)
    review = session.get(Review, run_id)
    if run is None or (actor.role == Role.VIEWER and (not review or review.decision != Decision.APPROVED)):
        raise LookupError('找不到可查看的运行')
    return run, review


def create_run(session, payload, actor):
    get_dataset(session, payload.dataset_id)
    if payload.settings.keys() - PARAMETERS.keys():
        raise ValueError('存在本项目未定义的运行参数')
    json.dumps(payload.settings, allow_nan=False)
    run = Run(label=payload.label, dataset_id=payload.dataset_id, created_by=actor.id,
              created_at=utc_stamp(), status=RunStatus.QUEUED, settings=payload.settings)
    session.add(run)
    session.flush()
    record(session, 'run.queued', run.id, actor.id)
    session.commit()
    notify_worker()
    return run_info(run, None)


def export_table(session, run_id, key, actor):
    run, review = get_run(session, run_id, actor)
    if review is None or review.decision != Decision.APPROVED:
        raise HTTPException(409, '复核通过后可下载正式 CSV')
    if key == 'items':
        rows = run.result['items']
        columns = list(dict.fromkeys(column for row in rows for column in row))
        return {'key': key, 'columns': columns, 'rows': rows}
    if key == 'metrics':
        rows = [{'metric': metric, 'value': value if type(value) in (int, float) else json.dumps(value, ensure_ascii=False)}
                for metric, value in run.result['metrics'].items()]
        return {'key': key, 'columns': ['metric', 'value'], 'rows': rows}
    if key in ('group_changes', 'shortfall'):
        return _revision_table(run, key)
    raise LookupError('找不到结果表')


def _revision_table(run, key):
    result = run.result or {}
    if 'group_changes' not in result:
        raise LookupError('该运行不是更正重排清单')
    if key == 'group_changes':
        rows = result['group_changes']
        columns = ['batch_id', 'original_timing_group', 'revised_timing_group',
                   'recomputed_timing_group', 'rack_pinned', 'rack_bank', 'rack_wave', 'vest_count']
    else:
        rows = result['delivery_shortfall']
        columns = ['rack_bank', 'at_min', 'original_delivered_vest_count',
                   'revised_delivered_vest_count', 'fewer_vest_count', 'vest_delta']
    return {'key': key, 'columns': columns, 'rows': [{column: row.get(column) for column in columns} for row in rows]}
