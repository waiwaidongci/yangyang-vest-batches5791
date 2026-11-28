import hashlib
import json

from sqlalchemy import select

from src.domain.records import parse_rows
from src.domain.spec import COLUMNS
from src.models.dataset import Dataset
from src.services.audit import record
from src.utils.csv_files import read_rows


def overview(dataset):
    return {'id': dataset.id, 'name': dataset.name, 'checksum': dataset.checksum, 'count': len(dataset.rows)}


def list_datasets(session):
    statement = select(Dataset).order_by(Dataset.id.desc()).limit(100)
    return [overview(dataset) for dataset in session.scalars(statement)]


def get_dataset(session, dataset_id):
    dataset = session.get(Dataset, dataset_id)
    if dataset is None:
        raise LookupError('找不到来源台账')
    return dataset


def add_dataset(session, name, rows, owner):
    cells = [{column: str(row[column]) if row[column] is not None else '' for column in COLUMNS} for row in rows]
    parse_rows(cells)
    encoded = json.dumps(cells, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    dataset = Dataset(name=name, rows=cells, checksum=hashlib.sha256(encoded).hexdigest(), created_by=owner)
    session.add(dataset)
    session.flush()
    return dataset


def import_dataset(session, payload, owner):
    dataset = add_dataset(session, payload.name, read_rows(payload.csv, COLUMNS), owner)
    record(session, 'dataset.imported', dataset.id, owner)
    session.commit()
    return overview(dataset)
