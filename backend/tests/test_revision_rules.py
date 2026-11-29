"""Guards and replan semantics for corrected readings."""

from conftest import drain, items_by_batch, revise, signed_run

from src.domain.evaluation import analyze
from src.domain.records import VestBatch
from src.domain.revisions import Correction, revise as revise_plan

OPTIONS = {
    'clusters': 3,
    'affinity_scale': 1.0,
    'standard_rack_slots': 18,
    'airflow_rack_slots': 12,
    'turnaround_buffer_min': 10,
}


def plan_rows():
    return [
        VestBatch('A', 0, 150, 20, 100, 3, 'standard'),
        VestBatch('B', 0, 150, 22, 100, 3, 'standard'),
        VestBatch('C', 0, 150, 50, 100, 4, 'standard'),
        VestBatch('D', 500, 900, 80, 100, 4, 'airflow'),
        VestBatch('E', 900, 1400, 85, 120, 4, 'airflow'),
    ]


def test_replaying_the_same_late_readings_returns_the_same_list(client, auth):
    signed_id = signed_run(client, auth)
    corrections = [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 120}]
    first = client.post(f'/api/runs/{signed_id}/revise', json={'corrections': corrections},
                        headers=auth('analyst'))
    second = client.post(f'/api/runs/{signed_id}/revise', json={'corrections': corrections},
                         headers=auth('analyst'))
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()['id'] == second.json()['id']


def test_a_different_late_record_creates_a_new_list(client, auth):
    signed_id = signed_run(client, auth)
    first = revise(client, auth, signed_id, [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 120}])
    second = revise(client, auth, signed_id, [{'batch_id': 'VEST-WET-03', 'wetness_pct': 20}])
    assert first['status'] == 'completed'
    assert second['status'] == 'completed'
    assert first['id'] != second['id']
    listed = client.get(f'/api/runs/{signed_id}/revisions', headers=auth('analyst')).json()
    assert {row['id'] for row in listed} == {first['id'], second['id']}


def test_unapproved_plan_cannot_be_revised(client, auth):
    response = client.post('/api/runs', json={'dataset_id': 1, 'label': '未签核', 'settings': {}},
                           headers=auth('analyst'))
    run_id = response.json()['id']
    drain()
    rejected = client.post(f'/api/runs/{run_id}/revise',
                           json={'corrections': [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 120}]},
                           headers=auth('analyst'))
    assert rejected.status_code == 409


def test_viewer_cannot_submit_late_readings(client, auth):
    signed_id = signed_run(client, auth)
    response = client.post(f'/api/runs/{signed_id}/revise',
                           json={'corrections': [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 120}]},
                           headers=auth('viewer'))
    assert response.status_code == 403


def test_unknown_batch_and_duplicate_readings_are_rejected(client, auth):
    signed_id = signed_run(client, auth)
    unknown = client.post(f'/api/runs/{signed_id}/revise',
                          json={'corrections': [{'batch_id': 'NOPE', 'estimated_dry_min': 10}]},
                          headers=auth('analyst'))
    duplicate = client.post(
        f'/api/runs/{signed_id}/revise',
        json={'corrections': [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 120},
                              {'batch_id': 'VEST-WET-01', 'estimated_dry_min': 130}]},
        headers=auth('analyst'),
    )
    assert unknown.status_code == 422
    assert duplicate.status_code == 422


def test_viewer_only_sees_approved_revision_lists(client, auth):
    signed_id = signed_run(client, auth)
    result = revise(client, auth, signed_id, [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 120}])
    before = client.get(f'/api/runs/{signed_id}/revisions', headers=auth('viewer')).json()
    assert before == []
    client.post(f"/api/runs/{result['id']}/review",
                json={'decision': 'approved', 'note': '已核对重排'}, headers=auth('admin'))
    after = client.get(f'/api/runs/{signed_id}/revisions', headers=auth('viewer')).json()
    assert [row['id'] for row in after] == [result['id']]


def test_earlier_deadline_tier_is_protected_before_later_tiers():
    rows = plan_rows()
    signed = analyze(rows, OPTIONS)
    # All three standard batches share the 150-minute deadline; splitting C into
    # its own wave makes it late. Moving A/B next to C fills one wave and saves it.
    result = revise_plan(rows, signed, OPTIONS, [Correction('C', wetness_pct=50.0)], now_min=0)
    revised = items_by_batch(result)
    assert sum(1 for item in result['items'] if item['decision'] == 'scheduled_on_time') >= sum(
        1 for item in signed['items'] if item['decision'] == 'scheduled_on_time'
    )
    assert any(item['group_changed'] for item in revised.values())


def test_equal_delivery_prefers_batches_close_on_the_graph():
    # Generous deadlines and slots make delivery identical whichever way the
    # standard batches are grouped. A and B are near-identical on the corrected
    # graph, so they must stay together and no needless switch is reported.
    rows = [
        VestBatch('A', 0, 400, 20, 100, 3, 'standard'),
        VestBatch('B', 0, 400, 22, 100, 3, 'standard'),
        VestBatch('C', 0, 400, 50, 100, 4, 'standard'),
        VestBatch('D', 500, 900, 80, 100, 4, 'airflow'),
        VestBatch('E', 900, 1400, 85, 120, 4, 'airflow'),
    ]
    options = {**OPTIONS, 'standard_rack_slots': 18}
    signed = analyze(rows, options)
    result = revise_plan(rows, signed, options, [Correction('A', wetness_pct=20.0)], now_min=0)
    revised = items_by_batch(result)
    assert result['metrics']['on_time_batch_count'] == signed['metrics']['on_time_batch_count']
    assert revised['A']['timing_group'] == revised['B']['timing_group']
    assert result['group_changes'] == []


def test_per_bank_time_points_never_report_negative_shortfall():
    rows = plan_rows()
    signed = analyze(rows, OPTIONS)
    result = revise_plan(rows, signed, OPTIONS, [Correction('D', estimated_dry_min=200)], now_min=0)
    for row in result['delivery_shortfall']:
        assert row['fewer_vest_count'] >= 0
        assert row['fewer_vest_count'] == max(
            0, row['original_delivered_vest_count'] - row['revised_delivered_vest_count']
        )
