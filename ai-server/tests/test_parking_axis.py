"""Deterministic CPU tests for the physical LiDAR parking pass."""

import json
import sys
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
from parking_axis import axis_delta, refine_frame, refine_scene
from rigid_cache import load, save
from stage_timing import StageTimer
from vespa_runner import parking_refiner


@dataclass
class Object:
    bbox_to_lidar: np.ndarray
    bbox_dims: tuple = (4.0, 1.8, 1.5)
    sam_label: str = "car"
    velocity: tuple | None = (0.0, 0.0)

    def with_box(self, pose, dims):
        return replace(self, bbox_to_lidar=pose, bbox_dims=dims)


@dataclass
class Frame:
    objects: list
    lidar: np.ndarray
    sample_token: str = "example"

    def with_objects(self, objects):
        return replace(self, objects=objects)


@dataclass
class Scene:
    frames: list
    ego_to_lidar: np.ndarray
    split: str = "fixture"

    def with_new_frames(self, frames):
        return replace(self, frames=frames)


def pose(angle, x=0.0, y=0.0, z=0.0):
    a = np.radians(angle)
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0.0, x], [s, c, 0.0, y], [0.0, 0.0, 1.0, z], [0.0, 0.0, 0.0, 1.0]])


def row(turn=0, mount=None, spacing=2.8):
    # Only short bumper edges. A single one is ambiguous, three give a row.
    ego_to_lidar = np.eye(4) if mount is None else mount
    rotation = pose(turn)
    objects, scans = [], []
    for x in (10.0, 10 + spacing, 10 + 2 * spacing):
        objects.append(Object(ego_to_lidar @ rotation @ pose(0, x, 6)))
        points = np.array(
            [[x + u, 4.0, z, 1.0] for u in np.linspace(-0.86, 0.86, 19) for z in (0.5, 1, 1.4)]
        )
        scans.append((points @ (ego_to_lidar @ rotation).T)[:, :3])
    return Frame(objects, np.concatenate(scans))


def angle(mat):
    return np.arctan2(mat[1, 0], mat[0, 0])


@pytest.mark.parametrize("turn", [0, 31, 79, -44, 180])
def test_row_is_not_tied_to_an_image_side_or_road_axis(turn):
    mount = pose(67, 1.5, -0.4, -1.75)
    f = row(turn, mount)
    result, changes = refine_frame(f, mount)
    assert len(changes) == len(f.objects) == 3
    for old, new in zip(f.objects, result.objects):
        assert old.bbox_dims == new.bbox_dims and old.velocity == new.velocity
        assert abs(axis_delta(angle(new.bbox_to_lidar), np.radians(turn + 67 + 90))) < 0.05
        assert abs(axis_delta(angle(old.bbox_to_lidar), np.radians(turn + 67))) < 1e-6
        assert new.bbox_to_lidar[2, 3] == pytest.approx(old.bbox_to_lidar[2, 3])
    assert not refine_frame(result, mount)[1]


@pytest.mark.parametrize(
    "velocity,label",
    [
        ((0.51, 0), "car"),
        (None, "car"),
        ((float("nan"), 0), "car"),
        ((0, 0), "truck"),
        ((0, 0), "pedestrian"),
    ],
)
def test_only_stationary_cars_are_changed(velocity, label):
    frame = row()
    for obj in frame.objects:
        obj.velocity = velocity
        obj.sam_label = label
    assert refine_frame(frame, np.eye(4))[0] is frame


def test_isolated_ambiguous_and_empty_scans_are_untouched():
    f = row()
    for points in [f.lidar[:57], np.empty((0, 3)), f.lidar[:3], np.full((20, 3), np.nan)]:
        single = Frame(f.objects[:1], points)
        assert refine_frame(single, np.eye(4))[0] is single
    assert not refine_frame(row(spacing=6), np.eye(4))[1]


def test_long_side_does_not_create_an_object():
    f = row()
    side = np.array([[10.0, v, z] for v in np.linspace(4.1, 7.9, 60) for z in (0.6, 1.2)])
    original = Frame(f.objects[:1], side)
    changed, audit = refine_frame(original, np.eye(4))
    assert len(changed.objects) == 1 and audit[0]["reason"] == "side"
    assert abs(axis_delta(angle(changed.objects[0].bbox_to_lidar), np.pi / 2)) < 0.05


def test_report_and_cached_geometry_match(tmp_path, monkeypatch):
    monkeypatch.setenv("VESPA_PARKING_AXIS", "auto")
    monkeypatch.setenv("VESPA_RIGID_ENABLED", "true")
    timer = StageTimer(tmp_path, "example")
    run = parking_refiner(True, tmp_path, timer)
    scene = Scene([row()], np.eye(4))
    tracks = [[(0, i)] for i in [2, 0, 1]]
    refined = run(scene, tracks)
    report = json.loads((tmp_path / "parking-axis.json").read_text())
    save(tmp_path, refined, tracks, {}, {"scene": "example"})
    cached, ids, _ = load(tmp_path, {"scene": "example"})
    assert ids == tracks and len(report["changes"]) == 3
    for note in report["changes"]:
        i = note["index"]
        assert tracks[note["track_id"]] == [(0, i)]
        assert note["sample_token"] == "example"
        assert np.allclose(scene.frames[0].objects[i].bbox_to_lidar, note["before_lidar"])
        assert np.allclose(cached.frames[0].objects[i].bbox_to_lidar, note["after_lidar"])
    assert parking_refiner(False, tmp_path, timer) is None
    monkeypatch.setenv("VESPA_PARKING_AXIS", "off")
    assert parking_refiner(True, tmp_path, timer) is None
    monkeypatch.setenv("VESPA_PARKING_AXIS", "auto")
    monkeypatch.setenv("VESPA_RIGID_ENABLED", "false")
    assert parking_refiner(True, tmp_path, timer) is None


@pytest.mark.parametrize("label", ["car", "truck"])
def test_correction_cannot_be_placed_through_a_moving_vehicle(label):
    f = row()
    # A moving vehicle outside the original footprint blocks the new one.
    f.objects.append(Object(pose(0, 10.0, 8.25), sam_label=label, velocity=(3.0, 0.0)))
    result, changes = refine_frame(f, np.eye(4))
    assert result.objects[0] is f.objects[0] and result.objects[3] is f.objects[3]
    assert all(item["index"] != 0 for item in changes)


def test_adjacent_moving_track_protects_a_temporary_stop():
    frames = [row(), row(), row()]
    for i, f in enumerate(frames):
        f.sample_token = str(i)
    frames[1].objects[0].velocity = (1.0, 0.0)
    tracks = [[(t, i) for t in range(3)] for i in range(3)]
    _, changes = refine_scene(Scene(frames, np.eye(4)), tracks)
    assert all(c["track_id"] != 0 for c in changes)
    assert not refine_frame(Frame([], None), np.eye(4))[1]


def test_ambiguous_center_does_not_jump_to_the_next_space():
    f = row()
    other = np.array([[10.0 + v, 8.2, z] for v in np.linspace(-0.85, 0.85, 32) for z in (0.6, 1.2)])
    # Original cluster and the unused neighbour are nearly equidistant.
    f.lidar = np.vstack((f.lidar, other))
    result, changes = refine_frame(f, np.eye(4))
    note = next(c for c in changes if c["index"] == 0)
    assert note["ambiguous_center"] and note["shift_m"] == 0
    assert np.allclose(result.objects[0].bbox_to_lidar[:3, 3], f.objects[0].bbox_to_lidar[:3, 3])


def test_rigid_hook_runs_after_inflation_before_cache_and_filter(monkeypatch, tmp_path):
    """Run the real orchestration with identity doubles for the GPU stages."""
    import runpy
    from types import SimpleNamespace

    scene = Scene([row()], np.eye(4))
    tracks = [[(0, i)] for i in (2, 0, 1)]
    events = []

    def step(s, *args):
        return s

    def inflate(s, *args):
        events.append("inflate")
        return s

    def filter_scene(s, *args):
        events.append("filter")
        return replace(s, frames=[replace(s.frames[0], objects=s.frames[0].objects[:2])])

    stages = ["remove_ground", "generate_segmentation_masks", "reproject_lidar_to_segmentation", "denoise_object_clusters", "appearance_embed_mask_based", "merge_multicamera_objects", "estimate_velocity_by_appearance_tracking", "estimate_yaw_from_tracking_and_shape", "assign_pseudo_class_labels_from_sam_label", "get_scene_pseudo_annotations_by_mapping"]
    modules = {
        "main_pseudo_union": SimpleNamespace(get_out_dir=lambda *args: tmp_path),
        "main_pseudo_vlm": SimpleNamespace(
            **dict.fromkeys(stages, step),
            load_dataset_scene=lambda *args: scene,
            inflate_bboxes_to_common_size=inflate,
            filter_objects=filter_scene,
        ),
        "src.data.dataset": SimpleNamespace(get_dataset_scene_names=None),
        "src.labeling.prior_info": SimpleNamespace(get_common_object_infos_sam=None),
        "src.labeling.submission": SimpleNamespace(_get_annotation_dict=None),
        "src.postprocess.rigid_tracklet": SimpleNamespace(
            build_tracklets=lambda *args: tracks, propagate=None
        ),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    path = Path(__file__).resolve().parents[1] / "vespa-remote" / "main_pseudo_vlm_scene_ver2.py"
    process = runpy.run_path(str(path))["process_scene_rigid"]

    def prepare(s, ids):
        events.append("cache")
        assert ids == tracks and len(s.frames[0].objects) == 3
        assert abs(axis_delta(angle(s.frames[0].objects[0].bbox_to_lidar), np.pi / 2)) < 0.05

    def refine(s, ids):
        events.append("refine")
        return refine_scene(s, ids)[0]

    from collections import defaultdict

    _, _, ids = process("example", {}, defaultdict(dict), {}, prepared=prepare, refine=refine)
    assert events == ["inflate", "refine", "cache", "filter"]
    assert ids["track_ids"]["example"] == [1, 2]


def dense_scene(turn=0, velocity=None, count=4):
    mount = pose(22, 1, 0.6, -1.6)
    frames = []
    for t in (0, 1):
        world = pose(-7 * t, -2 * t, 0.5 * t)
        basis = mount @ world @ pose(turn)
        objects, scans = [], []
        for i in range(count):
            x = 8 + 2.65 * i
            obj = Object(basis @ pose(0, x, 6), velocity=velocity)
            xy = [[x + u, 6 + v, 0.8, 1.0] for u in (-0.84, 0.84) for v in np.linspace(-1.9, 1.9, 70)]
            xy.extend([x + u, 6 + v, 0.8, 1.0] for u in np.linspace(-0.84, 0.84, 38) for v in (-1.9, 1.9))
            obj.lidar_cluster = (np.asarray(xy) @ basis.T)[:, :3]
            objects.append(obj)
            scans.append(obj.lidar_cluster)
        f = Frame(objects, np.concatenate(scans), str(t))
        f.lidar_timestamp = 0.5 * t
        f.world_to_ego = world
        frames.append(f)
    return Scene(frames, mount)


@pytest.mark.parametrize("turn,count", [(0, 4), (33, 4), (-27, 2)])
def test_dense_unknown_speed_uses_registered_scans_and_compares_angles(turn, count):
    scene = dense_scene(turn, count=count)
    revised, changes = refine_scene(scene, [[(0, i)] for i in range(count)])
    selected = [c for c in changes if c["sample_token"] == "0"]
    assert len(selected) == count
    for c in selected:
        assert c["velocity_missing"] and c["reason"] == "dense_row"
        assert c["row_members"] == count
        assert set(c["scores_m"]) == {"original", "quarter_turn", "row"}
        assert c["scores_m"][c["selected"]] < c["scores_m"]["original"]
        obj = revised.frames[0].objects[c["index"]]
        assert obj.velocity is None and obj.bbox_dims == scene.frames[0].objects[c["index"]].bbox_dims
        assert abs(axis_delta(angle(obj.bbox_to_lidar), np.deg2rad(22 + turn + 90))) < 0.06


@pytest.mark.parametrize(
    "case", ["no_repeat", "no_mask", "no_pose", "stale", "moving", "duplicate", "isolated", "invalid_pose"]
)
def test_dense_unknown_speed_requires_independent_evidence(case):
    scene = dense_scene(
        velocity=(0.7, 0.0) if case == "moving" else None, count=1 if case == "isolated" else 4
    )
    a, b = scene.frames
    if case == "no_repeat":
        b.lidar = b.lidar + np.array([20.0, 0.0, 0.0])
    if case == "no_mask":
        for f in scene.frames:
            for obj in f.objects:
                obj.lidar_cluster = None
    if case == "no_pose":
        b.world_to_ego = None
    if case == "invalid_pose":
        b.world_to_ego = np.zeros((4, 4))
    if case == "stale":
        b.lidar_timestamp = 3
    if case == "duplicate":
        b.lidar_timestamp = a.lidar_timestamp
    assert not refine_scene(scene, [])[1]


def test_dense_weak_mask_cannot_shift_to_next_stall():
    scene = dense_scene()
    car = scene.frames[0].objects[0]
    car.bbox_to_lidar = scene.ego_to_lidar @ pose(0, 9.6, 6)
    car.lidar_cluster = np.concatenate([car.lidar_cluster, scene.frames[0].objects[1].lidar_cluster[:60]])
    _, changes = refine_scene(scene, [])
    assert changes and not any(c["index"] == 0 and c["sample_token"] == "0" for c in changes)


def test_dense_collision_must_shrink_and_new_collision_is_forbidden():
    scene = dense_scene()
    f = scene.frames[0]
    f.objects.extend(
        [
            Object(scene.ego_to_lidar @ pose(0, 9.8, 6), sam_label="truck"),
            Object(scene.ego_to_lidar @ pose(0, 15.95, 8.4), sam_label="truck"),
        ]
    )
    _, changes = refine_scene(scene, [])
    changed = {c["index"] for c in changes if c["sample_token"] == "0"}
    assert 0 in changed and 3 not in changed and not changed.intersection({4, 5})
