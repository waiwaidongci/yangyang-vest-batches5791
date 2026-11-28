from fastapi import APIRouter, Query
from fastapi.responses import Response

from src.controllers.dependencies import Actor, Db, Writer
from src.domain.fixtures import demo_rows
from src.domain.spec import COLUMNS
from src.schemas.datasets import DatasetImport, DatasetInfo
from src.services.catalog import get_dataset, import_dataset, list_datasets, overview
from src.utils.csv_files import write_rows

router = APIRouter(prefix='/datasets')


@router.get('', response_model=list[DatasetInfo])
def datasets(session: Db, actor: Actor):
    return list_datasets(session)


@router.get('/demo.csv')
def demo_template(actor: Writer):
    return Response(write_rows(COLUMNS, demo_rows(), protect_formulas=False), media_type='text/csv',
                    headers={'Content-Disposition': 'attachment; filename="demo-input.csv"'})


@router.get('/{dataset_id}')
def detail(dataset_id: int, session: Db, actor: Writer, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
    dataset = get_dataset(session, dataset_id)
    return {**overview(dataset), 'rows': dataset.rows[offset:offset + limit]}


@router.post('', response_model=DatasetInfo, status_code=201)
def insert(payload: DatasetImport, session: Db, actor: Writer):
    return import_dataset(session, payload, actor.id)
