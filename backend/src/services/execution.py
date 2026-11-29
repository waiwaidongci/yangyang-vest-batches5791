import json
import logging

from sqlalchemy import select, update

from src.config.database import Session
from src.constants.workflow import RunStatus
from src.domain.evaluation import analyze, effective_options
from src.domain.records import parse_rows
from src.domain.revisions import Correction, revise
from src.models.dataset import Dataset
from src.models.plan_revision import PlanRevision
from src.models.run import Run
from src.services.audit import record


def recover_jobs():
    with Session.begin() as session:
        session.execute(update(Run).where(Run.status == RunStatus.RUNNING).values(status=RunStatus.QUEUED))


def claim():
    with Session.begin() as session:
        run = session.scalar(select(Run).where(Run.status == RunStatus.QUEUED)
                             .order_by(Run.id).limit(1).with_for_update(skip_locked=True))
        if run is None:
            return None
        run.status = RunStatus.RUNNING
        dataset = session.get(Dataset, run.dataset_id)
        revision = session.get(PlanRevision, run.id)
        signed = session.get(Run, revision.signed_run_id) if revision else None
        record(session, 'run.started', run.id)
        job = {
            'run_id': run.id,
            'rows': dataset.rows,
            'settings': run.settings,
            'revision': None if revision is None else {
                'signed_result': signed.result if signed else None,
                'signed_label': signed.label if signed else None,
                'corrections': revision.corrections,
                'now_min': revision.now_min,
                'hung_batch_ids': revision.hung_batch_ids,
            },
        }
    return job


def execute(job):
    run_id = job['run_id']
    result = None
    error_message = None
    try:
        parsed = parse_rows(job['rows'])
        revision = job.get('revision')
        if revision is None:
            result = analyze(parsed, job['settings'])
        else:
            if not revision['signed_result']:
                raise ValueError('原签核单没有可用的排架结果')
            corrections = [
                Correction(
                    batch_id=correction['batch_id'],
                    estimated_dry_min=correction.get('estimated_dry_min'),
                    wetness_pct=correction.get('wetness_pct'),
                )
                for correction in revision['corrections']
            ]
            result = revise(
                parsed,
                revision['signed_result'],
                effective_options(job['settings']),
                corrections,
                now_min=revision['now_min'],
                hung_batch_ids=revision['hung_batch_ids'] or (),
            )
            result['details']['signed_label'] = revision['signed_label']
        if not result['items']:
            raise ValueError('输入台账未生成可复核条目')
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except ValueError as error:
        result = None
        error_message = str(error)
    except Exception:
        logging.getLogger(__name__).exception('计算运行 %s 失败', run_id)
        result = None
        error_message = '计算遇到内部错误，请检查台账后重试。'
    with Session.begin() as session:
        run = session.get(Run, run_id)
        run.status = RunStatus.FAILED if error_message is not None else RunStatus.COMPLETED
        run.result = result
        run.error = error_message
        record(session, 'run.' + run.status, run.id)
