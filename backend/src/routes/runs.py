from fastapi import APIRouter

from src.controllers.dependencies import Actor, Admin, Db, Writer
from src.controllers.report import report_csv, report_detail
from src.models.review import Review
from src.schemas.runs import ReviewCreate, ReviewInfo, RevisionCreate, RunCreate, RunInfo
from src.services import revisions, reviews, runs

router = APIRouter(prefix='/runs')


@router.get('', response_model=list[RunInfo])
def list_all(session: Db, actor: Actor):
    return runs.list_runs(session, actor)


@router.post('', response_model=RunInfo, status_code=202)
def create(payload: RunCreate, session: Db, actor: Writer):
    return runs.create_run(session, payload, actor)


@router.get('/{run_id}')
def detail(run_id: int, session: Db, actor: Actor):
    return report_detail(session, run_id, actor)


@router.post('/{run_id}/review', response_model=ReviewInfo, status_code=201)
def review(run_id: int, payload: ReviewCreate, session: Db, actor: Admin):
    return reviews.submit(session, run_id, payload, actor)


@router.post('/{run_id}/revise', response_model=RunInfo, status_code=202)
def revise(run_id: int, payload: RevisionCreate, session: Db, actor: Writer):
    run = revisions.create_revision(session, run_id, payload, actor)
    return runs.run_info(run, session.get(Review, run.id))


@router.get('/{run_id}/revisions', response_model=list[RunInfo])
def revisions_for(run_id: int, session: Db, actor: Actor):
    runs.get_run(session, run_id, actor)
    return [runs.run_info(run, review) for run, review in revisions.list_revisions(session, run_id, actor)]


@router.get('/{run_id}/export/{key}')
def export(run_id: int, key: str, session: Db, actor: Actor):
    return report_csv(session, run_id, key, actor)
