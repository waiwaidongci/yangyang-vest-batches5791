from fastapi import APIRouter
from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import JSONResponse

from src.controllers.dependencies import Admin, Db
from src.domain.project_info import PROJECT
from src.domain.spec import COLUMNS, EXAMPLE_OPTIONS, PARAMETERS
from src.models.audit import Audit
from src.services.queue import redis_client

router = APIRouter()


@router.get('/health')
def health(session: Db):
    try:
        session.execute(text('SELECT 1'))
        redis_client.ping()
    except (SQLAlchemyError, RedisError):
        return JSONResponse({'status': 'unavailable', 'project': PROJECT['id']}, status_code=503)
    return {'status': 'ok', 'project': PROJECT['id'], 'database': 'reachable', 'queue': 'reachable'}


@router.get('/spec')
def project_spec():
    return {**PROJECT, 'columns': COLUMNS, 'parameters': PARAMETERS, 'example_options': EXAMPLE_OPTIONS,
            'revision': {
                'endpoint': 'POST /api/runs/{run_id}/revise',
                'list_endpoint': 'GET /api/runs/{run_id}/revisions',
                'requires': 'signed (approved) plan of the same dataset',
                'correction_fields': ('batch_id', 'estimated_dry_min', 'wetness_pct'),
                'request_fields': ('corrections', 'now_min', 'hung_batch_ids'),
                'export_tables': ('items', 'metrics', 'group_changes', 'shortfall'),
                'example': {
                    'corrections': [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 300}],
                    'now_min': 485,
                    'hung_batch_ids': ['VEST-AM-01'],
                },
            }}


@router.get('/audit')
def events(session: Db, actor: Admin):
    fields = ('id', 'actor_id', 'action', 'object_id', 'created_at')
    return [{key: getattr(event, key) for key in fields} for event in session.scalars(
        select(Audit).order_by(Audit.id.desc()).limit(50))]
