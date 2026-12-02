"""Keep native image weights in host memory between GPU allocations in the VESPA environment."""
import atexit
import json
import os
from pathlib import Path
import selectors
import subprocess
from threading import Lock


class FrameWorker:
    def __init__(self):
        self.guard = Lock()
        self.child = None
        self.key = None
        atexit.register(self.close)

    def close(self):
        if self.child is not None:
            child, self.child = self.child, None
            try:
                child.stdin.close()
            except BrokenPipeError:
                pass
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            finally:
                child.stdout.close()

    def run(self, python, repo, image, gt, output):
        with self.guard:
            key = (python, repo)
            if self.child is None or self.child.poll() is not None or self.key != key:
                self.close()
                script = Path(__file__).with_name("catalog_frame_runner.py")
                self.child = subprocess.Popen([str(python), "-u", str(script), "--repo", str(repo), "--worker"],
                                              cwd=repo, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                              text=True, encoding="utf-8", bufsize=1, env=os.environ.copy())
                self.key = key
            try:
                self.child.stdin.write(json.dumps({"image": image, "gt": gt, "output": str(output)}) + "\n")
                self.child.stdin.flush()
                with selectors.DefaultSelector() as selector:
                    selector.register(self.child.stdout, selectors.EVENT_READ)
                    if not selector.select(240):
                        raise TimeoutError("Native frame inference timed out")
                if self.child.stdout.readline().strip() != "OK":
                    raise ValueError("Native frame worker failed")
            except BaseException:
                self.close()
                raise


FRAME_WORKER = FrameWorker()
