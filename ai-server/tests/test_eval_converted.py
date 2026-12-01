"""Evaluation of a converted scene against nuScenes ground truth (tools/eval_converted.py)."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from eval_converted import align, match_samples, score  # noqa: E402
from ingest.model import pose_matrix  # noqa: E402


def test_align_maps_converted_world_onto_ground_truth():
    gt = [pose_matrix([100 + i, 50, 0], [0.7071068, 0, 0, 0.7071068]) for i in range(3)]
    shift = pose_matrix([-7, 3, 1], [1, 0, 0, 0])
    conv = [shift @ m for m in gt]
    T = align(conv[0], gt[0])
    for c, g in zip(conv, gt):
        assert np.allclose(T @ c, g)


def test_match_samples_by_time():
    pairs = match_samples({"a": 1_000_000, "b": 1_500_000, "c": 9_000_000}, {"x": 1_020_000, "y": 1_499_000})
    assert pairs == {"a": "x", "b": "y"}


def test_score_greedy_two_metres():
    gt = {"s": [("car", [0, 0, 0]), ("car", [10, 0, 0]), ("pedestrian", [0, 5, 0])]}
    ego = {"s": [0, 0, 0]}
    res = {"s": [{"detection_name": "car", "translation": [0.5, 0, 0]},
                 {"detection_name": "car", "translation": [13, 0, 0]},
                 {"detection_name": "pedestrian", "translation": [0, 5.5, 0]}]}
    tot, hit, pred = score(res, gt, ego)
    assert tot == {"car": 2, "pedestrian": 1} and hit == {"car": 1, "pedestrian": 1} and pred == {"car": 2, "pedestrian": 1}
