# Recreate the figures

From the directory containing this file, run the commands below on a disposable copy of the artifacts. The analysis scripts read the archived measurements and write figure files. Some scripts also regenerate their summary JSON and CSV. Use Python 3 with NumPy, SciPy and Matplotlib.

```sh
python vision_summary.py ../vision-final
python plot_3d.py ../replay-3d/summary.json
python plot_serving.py ../serving-smoke/summary.json
python plot_trt.py ../trt
python torch_car.py summarize --out ../torch-car --trt ../trt
python plot_telemetry.py ../dino-final-execution/gpu.csv ../vision-final/graphs/device-telemetry
python plot_telemetry.py ../replay-execution/gpu.csv ../replay-3d/graphs/device-telemetry
python plot_telemetry.py ../serving-http/execution/gpu.csv ../serving-http/graphs/device-telemetry
python plot_telemetry.py ../serving-runner-execution/gpu.csv ../serving-runner/graphs/device-telemetry
python plot_telemetry.py ../serving-smoke-execution/gpu.csv ../serving-smoke/graphs/device-telemetry
python plot_telemetry.py ../torch-car/execution/gpu.csv ../torch-car/graphs/device-telemetry
```

`trt_batch.py` and `torch_car.py` also contain the original measurement code. Their measurement modes used container mounts with external prepared camera inputs, reference weights and an existing batch-one engine. The analysis commands above use the published result files and work on a CPU.

The camera NPZ files contain raw model outputs named `logits` and `pred_boxes`. Each `camera_quality.json` maps the camera index to its channel and image fingerprint.

The publication substitutes `one-frame-run` for the HTTP run identifier in paths and labels. It redacts the execution token, normalizes workstation and dataset mount paths, and retains nuScenes sample identifiers and measurement hashes. Upstream hashes in manifests describe the original run inputs or outputs. `benchmark-files.sha256` lists the hashes of the published copies collected with this benchmark.

To repeat the six-camera GPU detector benchmark, mount this scripts directory at /bench, the release ai-server directory at /project, the original nuScenes v1.0-mini root at /data, the cached model at /models, and a writable directory at /out in the pinned VESPA image. With HF_HOME=/models/huggingface, HF_HUB_OFFLINE=1 and the manifest's CUDA, seed and one-thread settings, run the following command. Choose a new output path for each run.

~~~sh
/opt/vespa-env/bin/python -u /bench/run_vision.py --data-root /data --output /out/vision --repeats 3
~~~

For the early TensorRT stages, the plotting code uses stage start times archived from the original phase log creation times in trt/stage-log-starts.json. The batch-six retry recorded its start times directly in trt/stages.json.
