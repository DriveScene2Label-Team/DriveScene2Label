import json
import logging
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
from uuid import UUID

from pydantic import BaseModel, Field
from services.gpu_gate import GPU_GATE
from services.gpu_gate import GpuBusy
from services.catalog_scene import native_scene
from services.vespa_service import VespaError


class CatalogFrameRequest(BaseModel):
    dataset_key: UUID
    frame_id: int = Field(gt=0)
    image_path: str = Field(min_length=1, max_length=1024)
    lidar_path: str | None = Field(default=None, max_length=1024)
    mask_path: str | None = Field(default=None, max_length=1024)
    boxes_path: str | None = Field(default=None, max_length=1024)
    calibration_path: str | None = Field(default=None, max_length=1024)
    cuboids: bool = False


def asset(root, relative, *suffixes):
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or Path(relative).is_absolute() or path.suffix.lower() not in suffixes or not path.is_file():
        raise VespaError(422, "VESPA_FRAME_ASSET_INVALID", "Frame asset is missing or invalid")
    return str(path)


def label_frame(service, request):
    if service.executor != "local":
        raise VespaError(503, "VESPA_FRAME_LOCAL_REQUIRED", "Native frames require the local GPU executor")
    root = service.uploaded_datasets.ensure(str(request.dataset_key)).resolve()
    image = asset(root, request.image_path, ".png", ".jpg", ".jpeg")
    if request.lidar_path is not None:
        asset(root, request.lidar_path, ".npz")
    if request.lidar_path is not None or request.cuboids:
        if request.calibration_path and not request.lidar_path:
            asset(root, request.calibration_path, ".txt")
        if request.boxes_path:
            asset(root, request.boxes_path, ".json" if request.lidar_path else ".txt")
        try:
            return native_scene(service, root, Path(image), request)
        except TimeoutError as error:
            raise GpuBusy() from error
    args = [str(service.python), str(Path(__file__).with_name("catalog_frame_runner.py")),
            "--repo", str(service.repo), "--image", image]
    gt = None
    if request.mask_path:
        gt = asset(root, request.mask_path, ".png")
    elif request.boxes_path:
        gt = asset(root, request.boxes_path, ".txt")
    if gt:
        args.extend(["--gt", gt])
    logger = logging.getLogger("uvicorn.error").getChild("catalog_frame")
    with GPU_GATE.hold("vespa_frame"), TemporaryDirectory() as folder:
        output = Path(folder) / "result.json"
        started = time.monotonic()
        logger.info("[VESPA_FRAME] frame=%s event=started lidar=%s", request.frame_id, request.lidar_path is not None)
        try:
            if os.environ.get("VESPA_FRAME_WORKER") == "resident":
                from services.frame_worker import FRAME_WORKER
                FRAME_WORKER.run(service.python, service.repo, image, gt, output)
            else:
                subprocess.run(args + ["--output", str(output)], cwd=service.repo, check=True, timeout=240)
            result = json.loads(output.read_text())
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            logger.exception("[VESPA_FRAME] frame=%s event=failed", request.frame_id)
            raise VespaError(502, "VESPA_FRAME_FAILED", "Frame inference failed. See GPU worker log.") from error
        result["elapsedSeconds"] = round(time.monotonic() - started, 3)
        logger.info("[VESPA_FRAME_MODEL] frame=%s cache_hit=%s load_seconds=%s inference_seconds=%s offload_seconds=%s",
                    request.frame_id, result.get("modelCacheHit"), result.get("modelLoadSeconds"),
                    result.get("inferenceSeconds"), result.get("modelOffloadSeconds"))
        result["frameId"] = request.frame_id
        logger.info("[VESPA_FRAME] frame=%s event=completed objects=%s seconds=%s",
                    request.frame_id, len(result["labels"]), result["elapsedSeconds"])
        return result
