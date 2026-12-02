import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location('stage_timing', Path(__file__).resolve().parents[1] / 'services/stage_timing.py')
timing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timing)


def test_timing_preserves_result_arguments_and_records_scope(tmp_path, capsys):
    timer = timing.StageTimer(tmp_path, 'scene-0103', 5)
    result = object()
    def stage(value, *, flag):
        assert value is result and flag is True
        return value
    module = SimpleNamespace(stage=stage)
    timer.instrument(module, {'stage':'image_detection_segmentation'})
    assert module.stage(result, flag=True) is result
    rows = [json.loads(line) for line in (tmp_path/'stage-events.jsonl').read_text().splitlines()]
    assert [row['event'] for row in rows] == ['started','completed']
    assert all(row['job_id']==5 and row['scene']=='scene-0103' for row in rows)
    assert rows[1]['wall_seconds'] >= 0 and rows[1]['cpu_seconds'] >= 0
    assert capsys.readouterr().out.count('DS2L_STAGE') == 2


def test_failed_stage_preserves_exception_and_omits_sensitive_message(tmp_path):
    timer = timing.StageTimer(tmp_path, 'scene-0103')
    error = ValueError('private argument must not be logged')
    with pytest.raises(ValueError) as caught:
        with timer.stage('dataset_load'):
            raise error
    assert caught.value is error
    raw = (tmp_path/'stage-events.jsonl').read_text()
    assert 'private argument' not in raw
    last = json.loads(raw.splitlines()[-1])
    assert last['event']=='failed' and last['error_type']=='ValueError'


def test_sparse_frames_keep_real_scan_windows_and_disjoint_tracks(tmp_path, monkeypatch):
    import sys
    monkeypatch.syspath_prepend(str(Path(timing.__file__).parent))
    from selected_frames import SelectedFrames
    class Scene:
        def __init__(self, frames):
            self.frames = frames
        def with_new_frames(self, frames):
            return Scene(frames)
    source = Scene([SimpleNamespace(is_sample=i%2==0, sample_token=str(i)) for i in range(77)])
    scans = []
    def accumulate(scene, index, radius):
        assert scene is source and radius == 5
        scans.append(index)
    module = sys.modules[__name__]
    monkeypatch.setattr(module, 'accumulate_past_and_future_lidar', accumulate, raising=False)
    def ground(scene, config, out_dir):
        for i in range(len(scene.frames)):
            module.accumulate_past_and_future_lidar(scene, i, config['acc_M'])
        return scene
    selected = SelectedFrames({'0', '76'}, timing.StageTimer(tmp_path, 'scene-0061'))
    compact = selected.remove_ground(ground)(source, {'acc_M':5}, tmp_path)
    assert scans == [0,2,74,76]
    assert module.accumulate_past_and_future_lidar is accumulate
    def velocity(part, info, config, directory):
        assert len(part.frames)==2 and directory.is_dir()
        assert int(part.frames[1].sample_token)-int(part.frames[0].sample_token)==2
        return part
    assert selected.velocity(velocity)(compact, {}, {}, tmp_path).frames == compact.frames
    assert selected.tracklets(lambda *args: [[(0,0),(1,0)]])(compact, {}, {}) == [[(0,0),(1,0)],[(2,0),(3,0)]]
    with pytest.raises(ValueError):
        SelectedFrames({'absent'}, selected.timer).remove_ground(ground)(source, {'acc_M':5}, tmp_path)
