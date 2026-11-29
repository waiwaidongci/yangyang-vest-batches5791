"""Evaluate timing groups on operational features and plan their rack turnover."""

from statistics import median

import numpy as np

from .decisions import plan_rack_waves
from .fitting import fit, gaussian_affinity, pairwise_squared, scaled_features
from .records import VestBatch
from .spec import EXAMPLE_OPTIONS, FEATURE_SCALES, MAX_ROWS, MIN_ROWS, PARAMETERS, RACK_BANKS, SCHEDULING_NOTE

_PERTURBATIONS = {
    "wetness_up_dry_duration_down": (1.0, 0.85, 1.15, 1.0),
    "wetness_down_dry_duration_up": (1.0, 1.15, 0.85, 1.0),
    "return_time_up_slack_down": (1.15, 1.0, 1.0, 0.85),
    "return_time_down_slack_up": (0.85, 1.0, 1.0, 1.15),
}


def analyze(rows: list[VestBatch], options: dict) -> dict:
    settings = _validated_options(options)
    if (not isinstance(rows, list) or not MIN_ROWS <= len(rows) <= MAX_ROWS
            or any(not isinstance(row, VestBatch) for row in rows)):
        raise ValueError(f"expected between {MIN_ROWS} and {MAX_ROWS} parsed vest batches")

    clustered = cluster_rows(rows, settings)
    ordered = clustered["ordered"]
    main = clustered["fit"]
    silhouette = clustered["silhouette"]
    stability = clustered["stability"]
    profiles = clustered["profiles"]
    groups = clustered["groups"]
    clusters = settings["clusters"]
    capacities = {bank: settings[f"{bank}_rack_slots"] for bank in RACK_BANKS}
    items = plan_rack_waves(ordered, groups, capacities, settings["turnaround_buffer_min"])
    statuses = {
        status: sum(item["decision"] == status for item in items)
        for status in ("scheduled_on_time", "projected_late", "unassigned_capacity")
    }
    scheduled_waves = {(item["rack_bank"], item["rack_wave"]) for item in items if item["rack_wave"] is not None}
    return {
        "metrics": {
            "batch_count": len(rows),
            "group_count": len(profiles),
            "silhouette": float(silhouette.mean()),
            "stability_mean_ari": sum(stability.values()) / len(stability),
            "stability_min_ari": min(stability.values()),
            "spectral_eigengap": float(main.eigenvalues[clusters] - main.eigenvalues[clusters - 1]),
            "rack_wave_count": len(scheduled_waves),
            "on_time_batch_count": statuses["scheduled_on_time"],
            "projected_late_batch_count": statuses["projected_late"],
            "unassigned_batch_count": statuses["unassigned_capacity"],
            "unassigned_vest_count": sum(item["vest_count"] for item in items if item["rack_wave"] is None),
        },
        "items": items,
        "details": {
            "method": "Gaussian affinity, symmetric normalized Laplacian, row-normalized eigenvectors and K-means",
            "feature_scales": FEATURE_SCALES.copy(),
            "effective_options": settings,
            "lowest_laplacian_eigenvalues": main.eigenvalues[:clusters + 1].tolist(),
            "stability_ari_by_perturbation": stability,
            "stability_feature_multipliers": {name: list(values) for name, values in _PERTURBATIONS.items()},
            "timing_groups": profiles,
            "scheduling_note": SCHEDULING_NOTE,
            "rack_wave_priority": (
                "Select the ready batch with the earliest latest-start time, then fill its wave "
                "with ready batches from the same group."
            ),
        },
    }


def cluster_rows(rows: list[VestBatch], settings: dict) -> dict:
    """Build the similarity graph over the corrected readings and cut it into groups."""
    clusters = settings["clusters"]
    if clusters >= len(rows):
        raise ValueError("clusters must be smaller than the number of batches")

    ordered = sorted(rows, key=lambda row: row.batch_id)
    features = scaled_features(ordered)
    if len(np.unique(features, axis=0)) < clusters:
        raise ValueError("clusters must not exceed the number of distinct timing profiles")
    distances_squared = pairwise_squared(features)
    main = fit(distances_squared, clusters, settings["affinity_scale"])
    silhouette = _silhouette(np.sqrt(distances_squared), main.labels)
    stability = _stability(features, main.labels, clusters, settings["affinity_scale"])
    groups, profiles = _describe_groups(ordered, main.labels, silhouette)
    return {
        "ordered": ordered,
        "feature_scales": FEATURE_SCALES.copy(),
        "affinity": gaussian_affinity(distances_squared, settings["affinity_scale"]),
        "fit": main,
        "silhouette": silhouette,
        "stability": stability,
        "groups": groups,
        "profiles": profiles,
    }


def effective_options(options: dict) -> dict[str, int | float]:
    """Merge project defaults into caller options and validate every range."""
    return _validated_options(options)


def _validated_options(options: dict) -> dict[str, int | float]:
    if not isinstance(options, dict):
        raise ValueError("options must be an object")
    unknown = options.keys() - PARAMETERS.keys()
    if unknown:
        raise ValueError(f"unknown options: {', '.join(sorted(map(repr, unknown)))}")
    settings = EXAMPLE_OPTIONS | options
    for name, field in PARAMETERS.items():
        value = settings[name]
        allowed = (int,) if field["type"] == "integer" else (int, float)
        lower, upper = field["minimum"], field["maximum"]
        if isinstance(value, bool) or not isinstance(value, allowed) or not lower <= value <= upper:
            raise ValueError(f"{name} must be a finite {field['type']} between {lower:g} and {upper:g}")
    return settings


def _silhouette(distances: np.ndarray, labels: np.ndarray) -> np.ndarray:
    groups = np.unique(labels)
    memberships = labels[:, None] == groups[None, :]
    sizes = memberships.sum(axis=0)
    sums = distances @ memberships
    indices = np.arange(len(labels))
    own_sizes = sizes[labels]
    intra = sums[indices, labels] / np.maximum(1, own_sizes - 1)
    alternatives = sums / sizes
    alternatives[indices, labels] = np.inf
    nearest = alternatives.min(axis=1)
    scale = np.maximum(intra, nearest)
    return np.divide(nearest - intra, scale, out=np.zeros(len(labels)), where=(own_sizes > 1) & (scale > 0))


def _stability(features: np.ndarray, labels: np.ndarray, clusters: int, bandwidth: float) -> dict[str, float]:
    scores = {}
    for name, multipliers in _PERTURBATIONS.items():
        shifted = pairwise_squared(features * multipliers)
        alternative = fit(shifted, clusters, bandwidth).labels
        scores[name] = _adjusted_rand(labels, alternative, clusters)
    return scores


def _adjusted_rand(first: np.ndarray, second: np.ndarray, clusters: int) -> float:
    contingency = np.bincount(first * clusters + second, minlength=clusters ** 2).reshape(clusters, clusters)

    def pair_count(counts: np.ndarray) -> int:
        return int((counts * (counts - 1) // 2).sum())

    shared_pairs = pair_count(contingency)
    first_pairs = pair_count(contingency.sum(axis=1))
    second_pairs = pair_count(contingency.sum(axis=0))
    total_pairs = len(first) * (len(first) - 1) // 2
    # Scale both terms by 2 * total_pairs to keep the pair arithmetic exact.
    chance_product = first_pairs * second_pairs
    numerator = 2 * (shared_pairs * total_pairs - chance_product)
    denominator = (first_pairs + second_pairs) * total_pairs - 2 * chance_product
    return 1.0 if denominator == 0 else numerator / denominator


def _describe_groups(
    rows: list[VestBatch], labels: np.ndarray, silhouettes: np.ndarray
) -> tuple[dict[str, str], list[dict]]:
    profiles = []
    for label in np.unique(labels):
        members = [row for row, actual in zip(rows, labels, strict=True) if actual == label]
        profiles.append({
            "batch_ids": [row.batch_id for row in members],
            "batch_count": len(members),
            "vest_count": sum(row.vest_count for row in members),
            "median_returned_min": median(row.returned_min for row in members),
            "median_estimated_dry_min": median(row.estimated_dry_min for row in members),
            "median_wetness_pct": median(row.wetness_pct for row in members),
            "mean_silhouette": float(silhouettes[labels == label].mean()),
        })
    profiles.sort(key=lambda row: (row["median_returned_min"], row["median_estimated_dry_min"], row["batch_ids"][0]))
    groups = {}
    for index, profile in enumerate(profiles, start=1):
        group = f"G{index:02d}"
        profile["timing_group"] = group
        groups.update({batch_id: group for batch_id in profile["batch_ids"]})
    return groups, profiles
