"""One reusable UniDepth subprocess. Call release() before scheduling another model on its GPU."""
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Lock

from .gpu_runner import DEFAULT_DEPTH_MODEL, GPU_DIR, _python, depth_files
from .model import IngestError


class DepthSession:
    def __init__(self, python=None, script=None, model=DEFAULT_DEPTH_MODEL, timeout=7200):
        self.python = python
        self.script = script or GPU_DIR / "unidepth_infer.py"
        self.model = model
        self.timeout = timeout
        self._proc = None
        self._lock = Lock()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()

    def run(self, frames, out_dir):
        """Return the same {frame_id: depth_path} mapping as run_unidepth."""
        with self._lock:
            return depth_files(frames, out_dir, self.model, self._batch)

    def _batch(self, listing, output):
        if self._proc is None or self._proc.poll() is not None:
            self._stop()
            python = _python(self.python, "UNIDEPTH_PYTHON")
            try:
                self._proc = subprocess.Popen(
                    [python, str(self.script), "--worker", "--model", self.model],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
            except OSError as exc:
                raise IngestError("INGEST_GPU_FAILED", f"Could not start UniDepth: {exc}") from exc
        proc = self._proc
        try:
            proc.stdin.write(json.dumps({"list": str(listing.resolve()), "out": str(output.resolve())}) + "\n")
            proc.stdin.flush()
            with ThreadPoolExecutor(max_workers=1) as reader:
                try:
                    line = reader.submit(proc.stdout.readline).result(timeout=self.timeout)
                except TimeoutError:
                    proc.kill()  # Unblock readline before joining its thread.
                    raise IngestError("INGEST_GPU_FAILED", f"UniDepth timed out after {self.timeout}s")
                except BaseException:
                    proc.kill()
                    raise
            if not line:
                raise IngestError("INGEST_GPU_FAILED", "UniDepth worker exited before returning a result")
            reply = json.loads(line)
            if not isinstance(reply, dict):
                raise IngestError("INGEST_GPU_FAILED", "UniDepth returned an invalid response")
            if reply.get("ok") is not True:
                raise IngestError("INGEST_GPU_FAILED", reply.get("error") or "UniDepth worker rejected the batch")
        except (OSError, ValueError) as exc:
            self._stop()
            if isinstance(exc, IngestError):
                raise
            raise IngestError("INGEST_GPU_FAILED", f"UniDepth communication failed: {exc}") from exc

    def release(self):
        """Wait until the CUDA-owning process exits. A later run can start a fresh process."""
        with self._lock:
            self._stop()

    def _stop(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass  # The worker already closed the pipe.
        try:
            proc.wait(timeout=20)  # Allow PyTorch to finish normal CUDA teardown under load.
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        finally:
            proc.stdout.close()
