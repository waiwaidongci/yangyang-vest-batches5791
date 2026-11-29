import os
import tempfile

os.environ.setdefault('DATABASE_URL', 'sqlite:///' + tempfile.mktemp(suffix='.db'))
os.environ.setdefault('JWT_SECRET', 'test-only-signing-key')
os.environ.setdefault('REDIS_URL', 'redis://127.0.0.1:1/0')
os.environ.setdefault('SEED_DEMO', 'true')

import pytest
from fastapi.testclient import TestClient

from src.main import app
from src.services.execution import claim, execute

PASSWORDS = {
    'analyst': 'Demo-2611!',
    'admin': 'Demo-2611!',
    'viewer': 'Demo-2611!',
}


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def auth(client):
    def _auth(role):
        response = client.post(
            '/api/auth/login',
            json={'email': f'{role}@demo.local', 'password': PASSWORDS[role]},
        )
        assert response.status_code == 200, response.text
        return {'Authorization': f'Bearer {response.json()["access_token"]}'}

    return _auth


def drain():
    """Execute every queued job the way the worker does."""
    while True:
        job = claim()
        if job is None:
            return
        execute(job)


def signed_run(client, auth, label='交班试算', settings=None):
    response = client.post(
        '/api/runs',
        json={'dataset_id': 1, 'label': label, 'settings': settings or {}},
        headers=auth('analyst'),
    )
    assert response.status_code == 202, response.text
    run_id = response.json()['id']
    drain()
    reviewed = client.post(
        f'/api/runs/{run_id}/review',
        json={'decision': 'approved', 'note': '已核对输入与计算'},
        headers=auth('admin'),
    )
    assert reviewed.status_code == 201, reviewed.text
    return run_id


def revise(client, auth, signed_run_id, corrections, **extra):
    payload = {'corrections': corrections, **extra}
    response = client.post(f'/api/runs/{signed_run_id}/revise', json=payload, headers=auth('analyst'))
    if response.status_code != 202:
        return response
    drain()
    detail = client.get(f'/api/runs/{response.json()["id"]}', headers=auth('analyst'))
    assert detail.status_code == 200, detail.text
    return detail.json()


def items_by_batch(result):
    return {item['batch_id']: item for item in result['items']}
