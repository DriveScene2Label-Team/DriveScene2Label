"""Select release images from the complete pushed range without AWS access."""
import json
import os
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[2]
COMPONENTS = ["app", "ai"]
SHARED_FILES = {
    ".dockerignore",
    ".github/workflows/deploy-ecs.yml",
    ".github/workflows/ci.yml",
    "scripts/aws/release_plan.py",
    "scripts/aws/environment.py",
    "scripts/aws/setup-tools.sh",
    "scripts/aws/requirements.txt",
    "infra/aws/templates.py",
}
APP_FILES = {"Dockerfile", "build.gradle", "settings.gradle", "gradlew", "gradlew.bat", "infra/aws/kubernetes.py"}
AI_FILES = {"embedding/clip_core.py", "infra/aws/camera-build.yml"}


def components_for_paths(paths):
    selected = set()
    for path in paths:
        if path in SHARED_FILES:
            return list(COMPONENTS)
        if path in APP_FILES or path.startswith(("src/", "frontend/", "gradle/")):
            selected.add("app")
        if path in AI_FILES or path.startswith("ai-server/"):
            selected.add("ai")
    return [component for component in COMPONENTS if component in selected]


def changed_paths(before, head, repository=ROOT):
    """None means the previous revision cannot be compared; rebuild both safely."""
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("The release head must be a full commit SHA.")
    if not re.fullmatch(r"[0-9a-f]{40}", before or "") or before == "0" * 40:
        return None
    exists = subprocess.run(
        ["git", "cat-file", "-e", before + "^{commit}"], cwd=repository,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    if exists.returncode:
        return None
    result = subprocess.run(
        ["git", "diff", "--name-only", "-z", "--no-renames", before, head, "--"],
        cwd=repository, check=True, capture_output=True,
    )
    return [path.decode("utf-8") for path in result.stdout.split(b"\0") if path]


def release_plan(event_name, event, head, repository=ROOT):
    if event_name == "workflow_dispatch":
        inputs = event.get("inputs", {})
        component = inputs.get("component") or "all"
        if component not in ["all", *COMPONENTS]:
            raise ValueError("Unknown release component.")
        components = list(COMPONENTS) if component == "all" else [component]
        camera = str(inputs.get("camera", "true")).lower() == "true"
        digest = inputs.get("built_camera_digest") or ""
        if digest and ("ai" not in components or not camera or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
            raise ValueError("A verified camera digest requires an AI camera release.")
        reason = "manual selection"
    elif event_name == "push":
        paths = changed_paths(event.get("before"), head, repository)
        components = list(COMPONENTS) if paths is None else components_for_paths(paths)
        camera, digest = True, ""
        reason = "missing previous revision" if paths is None else "changed build inputs"
    else:
        raise ValueError("Only release pushes and manual releases are supported.")
    return {"components": components, "camera": camera, "built_camera_digest": digest, "reason": reason}


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    plan = release_plan(os.environ["GITHUB_EVENT_NAME"], event, os.environ["GITHUB_SHA"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write("components=" + json.dumps(plan["components"], separators=(",", ":")) + "\n")
        output.write("camera=" + str(plan["camera"]).lower() + "\n")
        output.write("built_camera_digest=" + plan["built_camera_digest"] + "\n")
    print(json.dumps(plan))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as output:
            output.write("Release images: " + (", ".join(plan["components"]) or "none (no image inputs changed)") + "\n")


if __name__ == "__main__":
    main()
