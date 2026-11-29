"""Turn timing groups into capacity-constrained rack waves and deadline flags."""

from .records import VestBatch
from .spec import RACK_BANKS


def plan_rack_waves(
    rows: list[VestBatch], groups: dict[str, str], capacities: dict[str, int], buffer_min: int,
    *, frozen: dict[str, list[dict]] | None = None,
) -> list[dict]:
    """Schedule waves per rack bank.

    ``frozen`` carries already-racked waves by bank. Their items keep their wave,
    slot and hang time; the bank is only reused after the slowest frozen member
    unloads and the reset buffer elapses.
    """
    frozen = frozen or {}
    items = []
    for bank in RACK_BANKS:
        capacity = capacities[bank]
        bank_frozen = sorted(frozen.get(bank, []), key=lambda item: item["batch_id"])
        items.extend(bank_frozen)
        frozen_ids = {item["batch_id"] for item in bank_frozen}
        free_at = max((item["rack_available_min"] for item in bank_frozen), default=0)
        wave = max((item["rack_wave"] for item in bank_frozen), default=0)
        pending = []
        for row in rows:
            if row.rack_bank != bank or row.batch_id in frozen_ids:
                continue
            if row.vest_count > capacity:
                items.append(_item(row, groups[row.batch_id], capacity))
            else:
                pending.append(row)

        while pending:
            start = max(free_at, min(row.returned_min for row in pending))
            ready = sorted(
                (row for row in pending if row.returned_min <= start),
                key=lambda row: (row.latest_start_min, row.required_by_min, row.returned_min, row.batch_id),
            )
            group = groups[ready[0].batch_id]
            available_slots = capacity
            selected = []
            for row in ready:
                if groups[row.batch_id] == group and row.vest_count <= available_slots:
                    selected.append(row)
                    available_slots -= row.vest_count

            wave += 1
            unload = start + max(row.estimated_dry_min for row in selected)
            free_at = unload + buffer_min
            first_slot = 1
            for row in selected:
                items.append(_item(row, group, capacity, wave, start, unload, free_at, first_slot))
                first_slot += row.vest_count
            assigned_ids = {row.batch_id for row in selected}
            pending = [row for row in pending if row.batch_id not in assigned_ids]
    return sorted(items, key=lambda item: item["batch_id"])


def _item(
    row: VestBatch, group: str, capacity: int, wave: int | None = None,
    start: int | None = None, unload: int | None = None, free_at: int | None = None,
    first_slot: int | None = None,
) -> dict:
    if start is None:
        status = "unassigned_capacity"
        dry_at = late_by = wait = None
    else:
        dry_at = start + row.estimated_dry_min
        late_by = max(0, unload - row.required_by_min)
        wait = start - row.returned_min
        status = "projected_late" if late_by else "scheduled_on_time"

    return {
        "batch_id": row.batch_id,
        "timing_group": group,
        "rack_bank": row.rack_bank,
        "rack_capacity": capacity,
        "vest_count": row.vest_count,
        "returned_min": row.returned_min,
        "required_by_min": row.required_by_min,
        "wetness_pct": row.wetness_pct,
        "estimated_dry_min": row.estimated_dry_min,
        "intrinsic_slack_min": row.latest_start_min - row.returned_min,
        "decision": status,
        "rack_wave": wave,
        "first_slot": first_slot,
        "last_slot": None if first_slot is None else first_slot + row.vest_count - 1,
        "hang_start_min": start,
        "estimated_dry_at_min": dry_at,
        "planned_unload_min": unload,
        "rack_available_min": free_at,
        "wait_after_return_min": wait,
        "projected_late_min": late_by,
        "additional_slots_needed": max(0, row.vest_count - capacity),
    }
