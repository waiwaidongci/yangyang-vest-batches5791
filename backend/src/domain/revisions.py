"""Replan the unshelved part of a signed rack plan after late supplemental readings.

The signed plan stays the baseline and stays downloadable. Corrected drying
durations rebuild the similarity graph with the signed group count. Waves that
already hang on a rack keep their rack bank, wave number, slots and hang time;
their wave still unloads only after the slowest member (with corrected
durations) finishes, and the reset buffer follows. Every later wave is replanned
from the moment each rack bank becomes free again.

While replanning, a remaining batch may switch to another group only when that
delivers more pieces on time, comparing deadline tiers from the earliest to the
latest. When two groupings deliver the same pieces per tier, the one that agrees
more with the corrected similarity graph wins.
"""

from collections import Counter
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation

import numpy as np

from .decisions import plan_rack_waves
from .evaluation import cluster_rows
from .records import VestBatch
from .spec import MAX_DRY_MIN, RACK_BANKS

# Local regrouping is only searched on the remaining batches. Bounding the
# candidate set keeps a revision responsive on the largest accepted ledgers.
_MAX_OPTIMIZING_BATCHES = 96
_MAX_OPTIMIZING_PASSES = 2


@dataclass(frozen=True)
class Correction:
    """One late supplemental reading for a batch already in the signed ledger."""

    batch_id: str
    estimated_dry_min: int | None = None
    wetness_pct: float | None = None


def revise(
    rows: list[VestBatch],
    signed: dict,
    options: dict,
    corrections: list[Correction],
    *,
    now_min: int = 0,
    hung_batch_ids: tuple[str, ...] | list[str] = (),
) -> dict:
    """Return a revised plan plus its differences against the signed plan."""
    corrected = _apply_corrections(rows, corrections)
    signed_items = {item["batch_id"]: item for item in signed["items"]}
    if {row.batch_id for row in corrected} != set(signed_items):
        raise ValueError("the ledger no longer matches the signed plan's batches")
    if options["clusters"] >= len(corrected):
        raise ValueError("clusters must be smaller than the number of batches")

    by_id = {row.batch_id: row for row in corrected}
    signed_groups = {batch_id: item["timing_group"] for batch_id, item in signed_items.items()}
    frozen_waves = _frozen_waves(signed_items, now_min, hung_batch_ids)
    clustered = cluster_rows(corrected, options)
    recomputed = _stabilized_groups(clustered["groups"], signed_groups)
    clustered["profiles"] = _stabilized_profiles(clustered["profiles"], clustered["groups"], recomputed)

    capacities = {bank: options[f"{bank}_rack_slots"] for bank in RACK_BANKS}
    frozen_items, frozen_summary, frozen_ids = _build_frozen(
        frozen_waves, by_id, recomputed, capacities, options["turnaround_buffer_min"]
    )

    remaining = [row for row in corrected if row.batch_id not in frozen_ids]
    groups = {row.batch_id: recomputed[row.batch_id] for row in remaining}
    initial_groups = dict(groups)
    evaluate = _scorer(remaining, corrected, recomputed, clustered["ordered"],
                       clustered["affinity"], frozen_items, capacities, options)
    best = evaluate(groups)
    if 0 < len(remaining) <= _MAX_OPTIMIZING_BATCHES:
        groups, best = _improve_groups(groups, best, remaining, evaluate)

    items = plan_rack_waves(
        remaining, groups, capacities, options["turnaround_buffer_min"], frozen=frozen_items
    )
    return _assemble(
        rows=corrected,
        signed=signed,
        signed_items=signed_items,
        items=items,
        groups=groups,
        initial_groups=initial_groups,
        recomputed=recomputed,
        frozen_ids=frozen_ids,
        frozen_summary=frozen_summary,
        clustered=clustered,
        options=options,
        corrections=corrections,
        now_min=now_min,
    )


def _scorer(remaining, corrected, recomputed, ordered, affinity, frozen_items, capacities, options):
    """Build the lexicographic scorer used while regrouping the remaining batches.

    Primary key: on-time pieces per deadline tier, earliest tier first. Tie-break:
    how much the candidate grouping agrees with the corrected graph. Each pair
    contributes +affinity when the two groupings agree on whether the pair shares
    a group and -affinity when they differ, so graph-close pairs pull together
    while a marginal batch is not rewarded just for joining a large group.
    """
    tiers = sorted({row.required_by_min for row in corrected})
    tier_of = {deadline: position for position, deadline in enumerate(tiers)}
    order = [row.batch_id for row in ordered]
    upper = np.triu(np.ones((len(order), len(order)), dtype=bool), k=1)
    graph = np.asarray([_label_code(recomputed[batch]) for batch in order], dtype=np.int64)
    same_graph = graph[:, None] == graph[None, :]

    def graph_agreement(candidate_groups: dict[str, str]) -> float:
        plan = np.asarray([_label_code(candidate_groups[batch]) for batch in order], dtype=np.int64)
        same_plan = plan[:, None] == plan[None, :]
        weights = np.where(same_plan == same_graph, 1.0, -1.0) * affinity
        return float(weights[upper].sum())

    def evaluate(candidate_groups: dict[str, str]) -> tuple[tuple[int, ...], float]:
        merged = dict(recomputed)
        merged.update(candidate_groups)
        candidate_items = plan_rack_waves(
            remaining, candidate_groups, capacities, options["turnaround_buffer_min"],
            frozen=frozen_items,
        )
        return (_tier_delivery(candidate_items, tier_of), graph_agreement(merged))

    return evaluate


def _apply_corrections(rows: list[VestBatch], corrections: list[Correction]) -> list[VestBatch]:
    if not corrections:
        raise ValueError("at least one corrected measurement is required")
    known = {row.batch_id for row in rows}
    seen = set()
    updates: dict[str, dict] = {}
    for correction in corrections:
        if not isinstance(correction, Correction):
            raise ValueError("each corrected measurement must be a Correction")
        batch_id = correction.batch_id
        if batch_id not in known:
            raise ValueError(f"unknown batch_id in corrected measurements: {batch_id!r}")
        if batch_id in seen:
            raise ValueError(f"duplicate corrected measurement for batch {batch_id!r}")
        seen.add(batch_id)
        if correction.estimated_dry_min is None and correction.wetness_pct is None:
            raise ValueError(f"batch {batch_id!r} needs a corrected drying duration or wetness")
        changes: dict = {}
        if correction.estimated_dry_min is not None:
            dry = correction.estimated_dry_min
            if isinstance(dry, bool) or not isinstance(dry, int) or not 1 <= dry <= MAX_DRY_MIN:
                raise ValueError(
                    f"batch {batch_id!r}: estimated_dry_min must be an integer between 1 and {MAX_DRY_MIN}"
                )
            changes["estimated_dry_min"] = dry
        if correction.wetness_pct is not None:
            try:
                wetness = Decimal(str(correction.wetness_pct))
            except InvalidOperation as exc:
                raise ValueError(f"batch {batch_id!r}: wetness_pct must be numeric") from exc
            if not wetness.is_finite() or not 0 <= wetness <= 100:
                raise ValueError(
                    f"batch {batch_id!r}: wetness_pct must be finite and between 0 and 100"
                )
            changes["wetness_pct"] = float(wetness)
        updates[batch_id] = changes
    return [replace(row, **updates[row.batch_id]) if row.batch_id in updates else row for row in rows]


def _frozen_waves(
    signed_items: dict[str, dict],
    now_min: int,
    hung_batch_ids: tuple[str, ...] | list[str],
) -> dict[tuple[str, int], list[dict]]:
    """Group signed items into the waves that already hang on a rack.

    A wave is on the rack once its signed hang time has already passed at
    ``now_min`` or when a member is named explicitly. Waves run sequentially per
    bank, so freezing a later wave also freezes every earlier wave on that bank.
    """
    if isinstance(now_min, bool) or not isinstance(now_min, int) or now_min < 0:
        raise ValueError("now_min must be a non-negative integer")
    hung = set(hung_batch_ids or ())
    for batch_id in hung:
        item = signed_items.get(batch_id)
        if item is None or item["rack_wave"] is None:
            raise ValueError(f"batch {batch_id!r} has no signed rack placement to keep")

    last_wave: dict[str, int] = {}
    for item in signed_items.values():
        if item["rack_wave"] is None or item["hang_start_min"] is None:
            continue
        if item["hang_start_min"] < now_min or item["batch_id"] in hung:
            bank = item["rack_bank"]
            last_wave[bank] = max(last_wave.get(bank, 0), item["rack_wave"])

    waves: dict[tuple[str, int], list[dict]] = {}
    for item in signed_items.values():
        if item["rack_wave"] is None or item["hang_start_min"] is None:
            continue
        if item["rack_wave"] <= last_wave.get(item["rack_bank"], 0):
            waves.setdefault((item["rack_bank"], item["rack_wave"]), []).append(item)
    return waves


def _build_frozen(
    waves: dict[tuple[str, int], list[dict]],
    by_id: dict[str, VestBatch],
    recomputed: dict[str, str],
    capacities: dict[str, int],
    buffer_min: int,
) -> tuple[dict[str, list[dict]], list[dict], set[str]]:
    """Materialize the untouched part of the plan with corrected drying durations."""
    frozen: dict[str, list[dict]] = {bank: [] for bank in RACK_BANKS}
    summary = []
    ids: set[str] = set()
    for (bank, wave), members in sorted(waves.items()):
        members = sorted(members, key=lambda item: (item["first_slot"], item["batch_id"]))
        # The wave is physically on the rack, so it keeps the group it was signed
        # with and stays one group even if corrected readings suggest another cut.
        group = members[0]["timing_group"]
        hang_start = min(item["hang_start_min"] for item in members)
        slowest = max(by_id[item["batch_id"]].estimated_dry_min for item in members)
        unload = hang_start + slowest
        free_at = unload + buffer_min
        for item in members:
            row = by_id[item["batch_id"]]
            frozen[bank].append(_placed_item(
                row, group, capacities[bank], wave, hang_start, unload, free_at, item["first_slot"]
            ))
            ids.add(row.batch_id)
        summary.append({
            "rack_bank": bank,
            "rack_wave": wave,
            "timing_group": group,
            "batch_ids": [item["batch_id"] for item in members],
            "recomputed_timing_groups": sorted({recomputed[item["batch_id"]] for item in members}),
            "hang_start_min": hang_start,
            "planned_unload_min": unload,
            "rack_available_min": free_at,
        })
    return frozen, summary, ids


def _placed_item(
    row: VestBatch, group: str, capacity: int, wave: int, start: int,
    unload: int, free_at: int, first_slot: int,
) -> dict:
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
        "decision": "projected_late" if unload > row.required_by_min else "scheduled_on_time",
        "rack_wave": wave,
        "first_slot": first_slot,
        "last_slot": first_slot + row.vest_count - 1,
        "hang_start_min": start,
        "estimated_dry_at_min": start + row.estimated_dry_min,
        "planned_unload_min": unload,
        "rack_available_min": free_at,
        "wait_after_return_min": start - row.returned_min,
        "projected_late_min": max(0, unload - row.required_by_min),
        "additional_slots_needed": max(0, row.vest_count - capacity),
    }


def _stabilized_groups(
    groups: dict[str, str], signed_groups: dict[str, str]
) -> dict[str, str]:
    """Rename fresh cluster labels to the signed plan's labels by member overlap.

    Corrected readings can reorder the sorted cluster labels even when membership
    barely moves. Reusing the signed label for the cluster that keeps most of the
    signed members keeps group-change reporting meaningful.
    """
    members: dict[str, list[str]] = {}
    for batch_id, group in groups.items():
        members.setdefault(group, []).append(batch_id)
    signed_labels = sorted(set(signed_groups.values()))
    claimed: set[str] = set()
    mapping: dict[str, str] = {}
    for label in sorted(members, key=lambda name: (-len(members[name]), name)):
        counts = Counter(signed_groups[batch] for batch in members[label])
        for candidate, _ in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])):
            if candidate not in claimed:
                mapping[label] = candidate
                claimed.add(candidate)
                break
    spare = [label for label in signed_labels if label not in claimed]
    for label in sorted(members):
        if label not in mapping:
            mapping[label] = spare.pop(0) if spare else label
    return {batch_id: mapping[group] for batch_id, group in groups.items()}


def _stabilized_profiles(
    profiles: list[dict], groups: dict[str, str], stabilized: dict[str, str]
) -> list[dict]:
    rename = {}
    for batch_id, group in groups.items():
        rename.setdefault(group, stabilized[batch_id])
    renamed = [{**profile, "timing_group": rename.get(profile["timing_group"], profile["timing_group"])}
               for profile in profiles]
    renamed.sort(key=lambda profile: (
        profile["median_returned_min"], profile["median_estimated_dry_min"], profile["batch_ids"][0]
    ))
    return renamed


def _planned_groups(items: list[dict]) -> dict[str, list[str]]:
    """Final group composition across racked and replanned batches."""
    groups: dict[str, list[str]] = {}
    for item in items:
        groups.setdefault(item["timing_group"], []).append(item["batch_id"])
    return {group: sorted(batches) for group, batches in sorted(groups.items())}


def _tier_delivery(items: list[dict], tier_of: dict[int, int]) -> tuple[int, ...]:
    """On-time pieces per deadline tier, ordered from the earliest deadline."""
    tally = [0] * len(tier_of)
    for item in items:
        if item["rack_wave"] is None or item["projected_late_min"]:
            continue
        tally[tier_of[item["required_by_min"]]] += item["vest_count"]
    return tuple(tally)


def _label_code(label: str) -> int:
    """Stable integer code for a group label like ``G02``."""
    digits = label[1:] if label[:1] == "G" else label
    return int(digits) if digits.isdigit() else sum(
        (index + 1) * ord(char) for index, char in enumerate(label)
    )


def _improve_groups(
    groups: dict[str, str],
    best: tuple[tuple[int, ...], float],
    remaining: list[VestBatch],
    evaluate,
) -> tuple[dict[str, str], tuple[tuple[int, ...], float]]:
    """Move remaining batches between groups when delivery or graph agreement improves."""
    labels = sorted(set(groups.values()))
    order = sorted(remaining, key=lambda row: (row.latest_start_min, row.returned_min, row.batch_id))
    for _ in range(_MAX_OPTIMIZING_PASSES):
        improved = False
        for row in order:
            current = groups[row.batch_id]
            for candidate in labels:
                if candidate == current:
                    continue
                groups[row.batch_id] = candidate
                score = evaluate(groups)
                if _better(score, best):
                    best = score
                    current = candidate
                    improved = True
                else:
                    groups[row.batch_id] = current
        if not improved:
            break
    return groups, best


def _better(candidate: tuple[tuple[int, ...], float], current: tuple[tuple[int, ...], float]) -> bool:
    if candidate[0] != current[0]:
        return candidate[0] > current[0]
    return candidate[1] > current[1] + 1e-9


def _assemble(
    *,
    rows: list[VestBatch],
    signed: dict,
    signed_items: dict[str, dict],
    items: list[dict],
    groups: dict[str, str],
    initial_groups: dict[str, str],
    recomputed: dict[str, str],
    frozen_ids: set[str],
    frozen_summary: list[dict],
    clustered: dict,
    options: dict,
    corrections: list[Correction],
    now_min: int,
) -> dict:
    items.sort(key=lambda item: item["batch_id"])
    changes = []
    for item in items:
        batch_id = item["batch_id"]
        original_group = signed_items[batch_id]["timing_group"]
        item["original_timing_group"] = original_group
        item["recomputed_timing_group"] = recomputed[batch_id]
        item["rack_pinned"] = batch_id in frozen_ids
        item["group_changed"] = item["timing_group"] != original_group
        if item["group_changed"]:
            changes.append({
                "batch_id": batch_id,
                "original_timing_group": original_group,
                "revised_timing_group": item["timing_group"],
                "recomputed_timing_group": recomputed[batch_id],
                "rack_pinned": item["rack_pinned"],
                "rack_bank": item["rack_bank"],
                "rack_wave": item["rack_wave"],
                "vest_count": item["vest_count"],
            })

    shortfall = _delivery_shortfall(signed["items"], items)
    moves = [
        {"batch_id": batch_id, "from": initial_groups[batch_id], "to": group}
        for batch_id, group in sorted(groups.items())
        if initial_groups[batch_id] != group
    ]
    metrics = _metrics(rows, items, signed, clustered, changes, frozen_summary, shortfall)
    return {
        "metrics": metrics,
        "items": items,
        "group_changes": changes,
        "delivery_shortfall": shortfall,
        "details": {
            "method": (
                "Corrected readings rebuild the Gaussian affinity graph, symmetric normalized "
                "Laplacian and K-means cut with the signed group count."
            ),
            "feature_scales": clustered["feature_scales"],
            "effective_options": options,
            "clusters": options["clusters"],
            "lowest_laplacian_eigenvalues": clustered["fit"].eigenvalues[:options["clusters"] + 1].tolist(),
            "stability_ari_by_perturbation": clustered["stability"],
            "corrected_timing_groups": clustered["profiles"],
            "planned_groups": _planned_groups(items),
            "regroup_moves": moves,
            "frozen_waves": frozen_summary,
            "frozen_batch_ids": sorted(frozen_ids),
            "now_min": now_min,
            "corrections": [
                {
                    "batch_id": correction.batch_id,
                    "estimated_dry_min": correction.estimated_dry_min,
                    "wetness_pct": correction.wetness_pct,
                }
                for correction in corrections
            ],
            "scheduling_note": (
                "Signed waves keep their rack bank, wave number, slots and hang time. A wave "
                "unloads after its slowest member using corrected durations; the reset buffer "
                "then frees the rack for the replanned waves. Every wave still holds one group."
            ),
            "rack_wave_priority": (
                "Replan remaining waves by earliest latest-start time. Switch a batch's group "
                "only when it delivers more pieces on time, earliest deadline tier first; when "
                "tiers tie, prefer the grouping that agrees most with the corrected graph."
            ),
        },
    }


def _metrics(
    rows: list[VestBatch],
    items: list[dict],
    signed: dict,
    clustered: dict,
    changes: list[dict],
    frozen_summary: list[dict],
    shortfall: list[dict],
) -> dict:
    statuses = {
        status: 0 for status in ("scheduled_on_time", "projected_late", "unassigned_capacity")
    }
    for item in items:
        statuses[item["decision"]] += 1
    delivered = sum(item["vest_count"] for item in items if item["rack_wave"] is not None)
    signed_delivered = sum(
        item["vest_count"] for item in signed["items"] if item["rack_wave"] is not None
    )
    scheduled_waves = {
        (item["rack_bank"], item["rack_wave"]) for item in items if item["rack_wave"] is not None
    }
    return {
        "batch_count": len(rows),
        "group_count": len(clustered["profiles"]),
        "silhouette": float(clustered["silhouette"].mean()),
        "stability_mean_ari": sum(clustered["stability"].values()) / len(clustered["stability"]),
        "stability_min_ari": min(clustered["stability"].values()),
        "spectral_eigengap": float(
            clustered["fit"].eigenvalues[len(clustered["profiles"])]
            - clustered["fit"].eigenvalues[len(clustered["profiles"]) - 1]
        ),
        "rack_wave_count": len(scheduled_waves),
        "on_time_batch_count": statuses["scheduled_on_time"],
        "projected_late_batch_count": statuses["projected_late"],
        "unassigned_batch_count": statuses["unassigned_capacity"],
        "unassigned_vest_count": sum(
            item["vest_count"] for item in items if item["rack_wave"] is None
        ),
        "delivered_vest_count": delivered,
        "original_delivered_vest_count": signed_delivered,
        "delivered_vest_delta": delivered - signed_delivered,
        "group_changed_batch_count": len(changes),
        "group_changed_vest_count": sum(change["vest_count"] for change in changes),
        "frozen_batch_count": sum(len(wave["batch_ids"]) for wave in frozen_summary),
        "frozen_wave_count": len(frozen_summary),
        "max_fewer_vest_count": max(
            (row["fewer_vest_count"] for row in shortfall if row["fewer_vest_count"] > 0),
            default=0,
        ),
    }


def _delivery_shortfall(signed_items: list[dict], revised_items: list[dict]) -> list[dict]:
    """Pieces delivered per rack bank at each relevant time point.

    Checkpoints are every unloading minute in either list. At each one the signed
    plan's cumulative delivery is compared with the revised plan's, and
    ``fewer_vest_count`` records where the new list hands over fewer pieces than
    the original one did by then.
    """
    rows = []
    banks = sorted({item["rack_bank"] for item in revised_items} | {item["rack_bank"] for item in signed_items})
    for bank in banks:
        checkpoints = sorted({
            item["planned_unload_min"]
            for item in signed_items + revised_items
            if item["rack_bank"] == bank
            and item["rack_wave"] is not None
            and item["planned_unload_min"] is not None
        })
        for at_min in checkpoints:
            original = _delivered_by(signed_items, bank, at_min)
            revised = _delivered_by(revised_items, bank, at_min)
            rows.append({
                "rack_bank": bank,
                "at_min": at_min,
                "original_delivered_vest_count": original,
                "revised_delivered_vest_count": revised,
                "fewer_vest_count": max(0, original - revised),
                "vest_delta": revised - original,
            })
    return rows


def _delivered_by(items: list[dict], bank: str, at_min: int) -> int:
    return sum(
        item["vest_count"] for item in items
        if item["rack_bank"] == bank
        and item["rack_wave"] is not None
        and item["planned_unload_min"] is not None
        and item["planned_unload_min"] <= at_min
    )
