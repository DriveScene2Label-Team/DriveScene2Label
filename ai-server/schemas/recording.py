from typing import Annotated, Literal
from uuid import UUID
import math
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, field_validator, model_validator

Size = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Vec3 = tuple[FiniteFloat, FiniteFloat, FiniteFloat]
Quat = tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat]


def unit(q):
    if abs(math.sqrt(sum(v*v for v in q))-1) > 1e-3:
        raise ValueError("Quaternion W,X,Y,Z must have unit norm")
    return q


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecordingLidar(Strict):
    relative_path: str = Field(min_length=1, max_length=1024, description="Relative to the AI server dataset root.")
    sensor_translation: Vec3
    sensor_rotation: Quat
    ego_translation: Vec3
    ego_rotation: Quat
    unit_rotation = field_validator("sensor_rotation", "ego_rotation")(staticmethod(unit))


class RecordingBox(Strict):
    id: int = Field(gt=0)
    center: Vec3
    size_wlh: tuple[Size, Size, Size]
    rotation_wxyz: Quat
    unit_rotation = field_validator("rotation_wxyz")(staticmethod(unit))


class RecordingGtBox(RecordingBox):
    category_name: str | None = Field(default=None, max_length=256)


class RecordingPredictionBox(RecordingBox):
    detection_name: str = Field(min_length=1, max_length=64)


class RecordingSample(Strict):
    index: int = Field(ge=0)
    sample_token: str = Field(min_length=1, max_length=128)
    timestamp_us: int = Field(ge=0)
    lidar: RecordingLidar | None
    gt: list[RecordingGtBox] = []
    predictions: list[RecordingPredictionBox] = []
    # Boxes of compare_job_id, drawn as their own entity next to the predictions (e.g. a VESPA ver2 run).
    comparison_predictions: list[RecordingPredictionBox] = []


class RecordingRequest(Strict):
    recording_id: int = Field(gt=0)
    execution_token: UUID
    scene_name: str = Field(pattern=r"^scene-[0-9]{4}$")
    scene_token: str = Field(min_length=1, max_length=128)
    job_id: int | None = Field(default=None, gt=0)
    compare_job_id: int | None = Field(default=None, gt=0)
    samples: list[RecordingSample] = Field(min_length=1, max_length=10000)
    dataset_key: str | None = Field(default=None, pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    dataset_version: Literal["v1.0-mini", "v1.0-trainval"] | None = None

    @model_validator(mode="after")
    def consistent(self):
        if (self.dataset_key is None) != (self.dataset_version is None):
            raise ValueError("dataset_key and dataset_version must be supplied together")
        if [s.index for s in self.samples] != list(range(len(self.samples))):
            raise ValueError("samples[].index must be 0..n-1 in request order")
        if len({s.sample_token for s in self.samples}) != len(self.samples):
            raise ValueError("samples[].sample_token must be unique")
        if any(a.timestamp_us > b.timestamp_us for a, b in zip(self.samples, self.samples[1:])):
            raise ValueError("samples must be ordered by timestamp_us")
        if self.job_id is None and any(s.predictions for s in self.samples):
            raise ValueError("predictions require job_id")
        if self.compare_job_id is not None and (self.job_id is None or self.compare_job_id == self.job_id):
            raise ValueError("compare_job_id requires job_id and must differ from it")
        if self.compare_job_id is None and any(s.comparison_predictions for s in self.samples):
            raise ValueError("comparison_predictions require compare_job_id")
        return self


class RecordingBlueprintRequest(Strict):
    excluded_prediction_ids: list[int] = Field(default_factory=list, max_length=10000)
    show_gt: bool = True
    show_predictions: bool = True
    show_names: bool = True
    show_comparison: bool = True

    @model_validator(mode="after")
    def valid_exclusions(self):
        if any(value <= 0 for value in self.excluded_prediction_ids):
            raise ValueError("excluded_prediction_ids must be positive")
        if len(set(self.excluded_prediction_ids)) != len(self.excluded_prediction_ids):
            raise ValueError("excluded_prediction_ids must be unique")
        return self


class RecordingEntities(BaseModel):
    lidar: Literal["world/lidar"] = "world/lidar"
    ego: Literal["world/ego"] = "world/ego"
    gt: Literal["world/gt"] = "world/gt"
    prediction: Literal["world/prediction"] | None
    comparison: Literal["world/comparison"] | None = None


class RecordingSampleSummary(BaseModel):
    index: int
    sample_token: str
    lidar_points: int = Field(ge=0)
    gt_boxes: int = Field(ge=0)
    prediction_boxes: int = Field(ge=0)
    comparison_boxes: int = Field(default=0, ge=0)


class RecordingResponse(BaseModel):
    recording_id: int
    execution_token: UUID
    relative_path: str = Field(description="Relative to RECORDING_OUTPUT_ROOT; not a download URL.")
    size_bytes: int = Field(gt=0)
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$", description="SHA-256 of the .rrd file bytes.")
    sdk_version: str
    export_version: Literal["ds2l-rrd-v4"] = "ds2l-rrd-v4"
    application_id: Literal["drivescene2label"] = "drivescene2label"
    rerun_recording_id: str
    timeline: Literal["sample"] = "sample"
    time_timeline: Literal["timestamp"] = "timestamp"
    entities: RecordingEntities
    samples: list[RecordingSampleSummary]
