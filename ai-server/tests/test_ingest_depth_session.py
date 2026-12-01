"""Exercise the long-lived model process without requiring CUDA or model weights."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest.depth_session import DepthSession
from ingest.model import IngestError


@pytest.fixture
def worker(tmp_path):
    script = tmp_path / "depth_worker.py"
    script.write_text("""import json, os, sys
from pathlib import Path
for line in sys.stdin:
    job = json.loads(line)
    for frame in json.loads(Path(job['list']).read_text()):
        if frame.get('fail'):
            print(json.dumps({'error': 'synthetic failure'}), flush=True)
            sys.exit(1)
        (Path(job['out']) / (frame['id'] + '.npz')).write_text(str(os.getpid()))
    print(json.dumps({'ok': True}), flush=True)
""")
    return script


def frame(key):
    return dict(id=key, image=f"{key}.jpg", K=[[1,0,0],[0,1,0],[0,0,1]], width=2, height=3)


def test_shared_process_release_and_restart(tmp_path, worker):
    with DepthSession(python=sys.executable, script=worker) as session:
        first = session.run([frame("a")], tmp_path / "first")["a"].read_text()
        second = session.run([frame("b")], tmp_path / "second")["b"].read_text()
        assert first == second
        old = session._proc
        session.release()
        assert old.returncode == 0
        # A cached job doesn't bring the model back onto the GPU.
        session.run([frame("b")], tmp_path / "second")
        assert session._proc is None
        new = session.run([frame("c")], tmp_path / "third")["c"].read_text()
        assert new != first
        current = session._proc
    assert current.returncode == 0


def test_failed_partial_batch_can_be_retried(tmp_path, worker):
    out = tmp_path / "depth"
    with DepthSession(python=sys.executable, script=worker) as session:
        before = session.run([frame("a")], out)["a"].read_text()
        changed = dict(frame("a"), width=10)
        with pytest.raises(IngestError, match="synthetic failure"):
            session.run([changed, dict(frame("b"), fail=True)], out)
        assert json.loads((out / "signatures.json").read_text()) == {}
        assert session.run([frame("a")], out)["a"].read_text() != before
