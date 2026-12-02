"""Restrict expensive per-frame stages while preserving original LiDAR windows and tracking adjacency."""
from itertools import groupby
import sys
from unittest.mock import patch


class SelectedFrames:
    def __init__(self, tokens, timer):
        self.tokens = set(tokens)
        self.timer = timer
        self.groups = []

    def remove_ground(self, original):
        def run(scene, config, out_dir):
            samples = [(i, f) for i, f in enumerate(scene.frames) if f.is_sample]
            selected = [j for j, (_, f) in enumerate(samples) if f.sample_token in self.tokens]
            if len(selected) != len(self.tokens) or not selected:
                raise ValueError("Selection does not match the loaded keyframes")
            # Both velocity and rigid tracking match consecutive keyframes.
            active = sorted({k for j in selected for k in range(max(0, j-1), min(len(samples), j+2))})
            indices = [samples[k][0] for k in active]
            groups = groupby(enumerate(active), key=lambda pair: pair[1] - pair[0])
            self.groups = [list(i for i, _ in group) for _, group in groups]
            self.timer.emit("frame_selection", "configured", selected=len(selected), keyframes=len(samples),
                            inference_frames=len(active), tracking_segments=len(self.groups))
            # Upstream iterates over output frames and independently accumulates scans around each.
            # Resolve each compact index in the original scene so sweeps and edge windows stay intact.
            module = sys.modules[original.__module__]
            accumulate = module.accumulate_past_and_future_lidar
            def accumulate_original(_compact_scene, index, radius):
                return accumulate(scene, indices[index], radius)
            compact = scene.with_new_frames([scene.frames[i] for i in indices])
            with patch.object(module, "accumulate_past_and_future_lidar", accumulate_original):
                return original(compact, config, out_dir)
        return run

    def velocity(self, original):
        def run(scene, obj_info, config, out_dir):
            frames = []
            for indices in self.groups:
                segment = scene.with_new_frames([scene.frames[i] for i in indices])
                directory = out_dir / f"segment-{indices[0]}"
                directory.mkdir(exist_ok=True)
                frames.extend(original(segment, obj_info, config, directory).frames)
            return scene.with_new_frames(frames)
        return run

    def tracklets(self, original):
        def run(scene, obj_info, config):
            tracks = []
            for indices in self.groups:
                segment = scene.with_new_frames([scene.frames[i] for i in indices])
                for track in original(segment, obj_info, config):
                    tracks.append([(indices[local], obj) for local, obj in track])
            return tracks
        return run
