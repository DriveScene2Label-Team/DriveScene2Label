"""Generate a Rerun 0.38.1 blueprint for one label revision and the current layer switches."""
import argparse
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from schemas.recording import RecordingBlueprintRequest

EXPECTED_SDK = "0.38.1"
APPLICATION_ID = "drivescene2label"
VIEW_ID = uuid.UUID("6c6a3c39-3d6b-4d2b-9a77-1f3a2b8c0d11")
ROOT_ID = uuid.UUID("6c6a3c39-3d6b-4d2b-9a77-1f3a2b8c0d12")


def make_contents(request: RecordingBlueprintRequest) -> list[str]:
    rules = ["+ /**"]
    if not request.show_gt:
        rules += ["- /world/gt/**", "- /world/labels/gt/**"]
    if not request.show_predictions:
        rules += ["- /world/prediction/**", "- /world/labels/pred/**"]
    if not request.show_gt and not request.show_predictions:
        rules.append("- /world/labels/both/**")
    if not request.show_comparison:
        rules.append("- /world/comparison/**")
    if not request.show_names:
        rules.append("- /world/labels/**")
    for prediction_id in request.excluded_prediction_ids:
        rules += [
            f"- /world/prediction/{prediction_id}",
            f"- /world/prediction/{prediction_id}/**",
            f"- /world/labels/pred/{prediction_id}",
            f"- /world/labels/pred/{prediction_id}/**",
        ]
    return rules


def write_blueprint(request: RecordingBlueprintRequest, path: Path) -> None:
    import rerun as rr
    import rerun.blueprint as rrb

    if rr.__version__ != EXPECTED_SDK:
        raise RuntimeError(f"rerun-sdk {EXPECTED_SDK} required, found {rr.__version__}")
    view = rrb.Spatial3DView(origin="/", contents=make_contents(request), name="3D")
    view.id = VIEW_ID
    blueprint = rrb.Blueprint(view, auto_layout=False, auto_views=False)
    blueprint.root_container.id = ROOT_ID
    blueprint.save(APPLICATION_ID, str(path))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        request = RecordingBlueprintRequest.model_validate_json(Path(args.request).read_text())
        write_blueprint(request, Path(args.output))
    except Exception as exc:
        print(f"blueprint generation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
