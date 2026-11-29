"""Corrected readings replan the unshelved part of a signed rack plan."""

from conftest import drain, items_by_batch, revise, signed_run


def test_revision_rebuilds_similarity_graph_with_signed_group_count(client, auth):
    signed_id = signed_run(client, auth)
    result = revise(client, auth, signed_id, [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 120}])
    signed = client.get(f'/api/runs/{signed_id}', headers=auth('analyst')).json()

    assert result['status'] == 'completed', result.get('error')
    assert result['revision']['signed_run_id'] == signed_id
    assert result['result']['metrics']['group_count'] == signed['result']['metrics']['group_count']
    assert result['result']['details']['clusters'] == signed['result']['details']['effective_options']['clusters']


def test_corrected_duration_is_used_in_the_revised_ledger(client, auth):
    signed_id = signed_run(client, auth)
    result = revise(client, auth, signed_id, [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 130}])
    assert result['status'] == 'completed', result.get('error')
    row = items_by_batch(result['result'])['VEST-WET-01']
    assert row['estimated_dry_min'] == 130


def test_racked_waves_keep_bank_wave_and_slot_and_release_after_slowest(client, auth):
    signed_id = signed_run(client, auth)
    signed = client.get(f'/api/runs/{signed_id}', headers=auth('analyst')).json()
    original = items_by_batch(signed['result'])
    # 09:00 is past the first waves; make one racked batch dry much slower.
    result = revise(
        client, auth, signed_id,
        [{'batch_id': 'VEST-AM-02', 'estimated_dry_min': 300}],
        now_min=540,
    )
    assert result['status'] == 'completed', result.get('error')
    revised = items_by_batch(result['result'])
    pinned = [item['batch_id'] for item in result['result']['items'] if item['rack_pinned']]
    assert pinned, 'expected some signed waves to be preserved'
    for batch_id in pinned:
        assert revised[batch_id]['rack_bank'] == original[batch_id]['rack_bank']
        assert revised[batch_id]['rack_wave'] == original[batch_id]['rack_wave']
        assert revised[batch_id]['first_slot'] == original[batch_id]['first_slot']
        assert revised[batch_id]['hang_start_min'] == original[batch_id]['hang_start_min']

    # The racked wave that contains VEST-AM-02 unloads only after the slowest member.
    wave = {
        item['batch_id'] for item in result['result']['items']
        if item['rack_pinned']
        and item['rack_bank'] == revised['VEST-AM-02']['rack_bank']
        and item['rack_wave'] == revised['VEST-AM-02']['rack_wave']
    }
    unload = revised['VEST-AM-02']['planned_unload_min']
    assert unload == revised['VEST-AM-02']['hang_start_min'] + 300
    for batch_id in wave:
        assert revised[batch_id]['planned_unload_min'] == unload
        assert revised[batch_id]['rack_available_min'] == unload + 10


def test_every_wave_holds_one_group_even_after_corrections(client, auth):
    signed_id = signed_run(client, auth)
    result = revise(
        client, auth, signed_id,
        [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 300},
         {'batch_id': 'VEST-AM-03', 'wetness_pct': 5}],
        now_min=485,
        hung_batch_ids=['VEST-AM-01'],
    )
    assert result['status'] == 'completed', result.get('error')
    waves = {}
    for item in result['result']['items']:
        if item['rack_wave'] is None:
            continue
        waves.setdefault((item['rack_bank'], item['rack_wave']), set()).add(item['timing_group'])
    assert all(len(groups) == 1 for groups in waves.values()), waves


def test_group_switches_are_listed_with_the_reduced_delivery_by_bank_and_time(client, auth):
    signed_id = signed_run(client, auth)
    result = revise(
        client, auth, signed_id,
        [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 300}],
        now_min=485,
    )
    assert result['status'] == 'completed', result.get('error')
    body = result['result']
    changes = body['group_changes']
    shortfall = body['delivery_shortfall']
    assert shortfall, 'expected per-bank time points'
    assert {row['rack_bank'] for row in shortfall} <= {'standard', 'airflow'}
    for row in shortfall:
        assert row['fewer_vest_count'] == max(0, row['original_delivered_vest_count'] - row['revised_delivered_vest_count'])
    for change in changes:
        assert change['revised_timing_group'] != change['original_timing_group']
        assert change['rack_bank'] in ('standard', 'airflow')


def test_signed_plan_stays_approved_and_downloadable(client, auth):
    signed_id = signed_run(client, auth)
    result = revise(client, auth, signed_id, [{'batch_id': 'VEST-WET-01', 'estimated_dry_min': 120}])
    assert result['status'] == 'completed', result.get('error')
    original = client.get(f'/api/runs/{signed_id}', headers=auth('admin')).json()
    assert original['review']['decision'] == 'approved'
    csv = client.get(f'/api/runs/{signed_id}/export/items', headers=auth('admin'))
    assert csv.status_code == 200
    assert 'batch_id' in csv.text
