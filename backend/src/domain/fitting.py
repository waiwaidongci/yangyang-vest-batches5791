"""Fit the normalized affinity graph and cluster the unit-row spectral embedding."""

from dataclasses import dataclass

import numpy as np

from .records import VestBatch
from .spec import FEATURE_SCALES


@dataclass(frozen=True)
class SpectralFit:
    labels: np.ndarray
    eigenvalues: np.ndarray


def scaled_features(rows: list[VestBatch]) -> np.ndarray:
    values = [
        (row.returned_min, row.estimated_dry_min, row.wetness_pct, row.latest_start_min - row.returned_min)
        for row in rows
    ]
    return np.asarray(values, dtype=float) / np.asarray(tuple(FEATURE_SCALES.values()))


def pairwise_squared(points: np.ndarray) -> np.ndarray:
    differences = points[:, None, :] - points[None, :, :]
    return np.einsum("ijk,ijk->ij", differences, differences)


def gaussian_affinity(distances_squared: np.ndarray, bandwidth: float) -> np.ndarray:
    """Symmetric Gaussian edge weights on the similarity graph, without self loops."""
    # Keep the graph connected across very distant operating regimes. The floor
    # limits affinity underflow while preserving the Gaussian weights near each node.
    affinity = np.exp(np.maximum(-distances_squared / (2.0 * bandwidth ** 2), -30.0))
    np.fill_diagonal(affinity, 0.0)
    return affinity


def fit(distances_squared: np.ndarray, clusters: int, bandwidth: float) -> SpectralFit:
    affinity = gaussian_affinity(distances_squared, bandwidth)
    inverse_sqrt_degree = 1.0 / np.sqrt(affinity.sum(axis=1))
    normalized = inverse_sqrt_degree[:, None] * affinity * inverse_sqrt_degree[None, :]
    # Explicit symmetrization prevents multiplication order from choosing a triangle.
    laplacian = np.eye(len(affinity)) - (normalized + normalized.T) / 2.0
    eigenvalues, eigenvectors = np.linalg.eigh(laplacian)
    embedding = eigenvectors[:, :clusters]
    embedding = embedding / np.linalg.norm(embedding, axis=1, keepdims=True)
    return SpectralFit(_kmeans(embedding, clusters), eigenvalues)


def _kmeans(points: np.ndarray, clusters: int) -> np.ndarray:
    """Fixed-seed farthest-first restarts with Lloyd updates in embedding space."""
    best_labels = None
    best_inertia = float("inf")
    starts = np.random.default_rng(1129).permutation(len(points))[: min(8, len(points))]
    for first in starts:
        centers = _initial_centers(points, clusters, int(first))
        previous = None
        for _ in range(100):
            squared = ((points[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2)
            labels = squared.argmin(axis=1)
            _fill_empty_clusters(labels, squared, clusters)
            centers = np.asarray([points[labels == group].mean(axis=0) for group in range(clusters)])
            if np.array_equal(labels, previous):
                break
            previous = labels
        inertia = float(((points - centers[labels]) ** 2).sum())
        if inertia < best_inertia - 1e-12:
            best_inertia = inertia
            best_labels = labels
    if best_labels is None:
        raise ValueError("the graph did not produce a finite partition")
    return best_labels


def _initial_centers(points: np.ndarray, clusters: int, first: int) -> np.ndarray:
    selected = [first]
    nearest = ((points - points[first]) ** 2).sum(axis=1)
    while len(selected) < clusters:
        nearest[selected] = -1.0
        next_center = int(nearest.argmax())
        selected.append(next_center)
        nearest = np.minimum(nearest, ((points - points[next_center]) ** 2).sum(axis=1))
    return points[selected]


def _fill_empty_clusters(labels: np.ndarray, squared: np.ndarray, clusters: int) -> None:
    counts = np.bincount(labels, minlength=clusters)
    for empty in np.flatnonzero(counts == 0):
        residuals = squared[np.arange(len(labels)), labels]
        residuals[counts[labels] <= 1] = -1.0
        donor = int(residuals.argmax())
        counts[labels[donor]] -= 1
        labels[donor] = empty
        counts[empty] += 1
