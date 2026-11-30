"""Profile the six archived JPEGs and the current HF host preparation, without GPU inference."""
import json
from pathlib import Path
from statistics import median
import time

import cv2
import numpy as np
import torch

from trt_ten import config, image_batch, load_views, processors, tokens


def timed(fn):
    start = time.perf_counter()
    cpu = time.process_time()
    result = fn()
    return result, {"wall_seconds":time.perf_counter()-start,"process_cpu_seconds":time.process_time()-cpu}


def main():
    m = config()
    tok, proc = processors(m)
    cv_views, sensors = load_views(m)
    compressed = [np.frombuffer((Path(m["dataset"])/s["file"]).read_bytes(),dtype=np.uint8) for s in sensors]
    def decode():
        return [cv2.imdecode(img,cv2.IMREAD_COLOR) for img in compressed]
    def prep_text():
        return [tokens(tok,c+".") for c in m["classes"]]
    rows = []
    for i in range(6):
        views, dec = timed(decode)
        def prepare():
            return image_batch(proc, views)
        batch, prep = timed(prepare)
        _, txt = timed(prep_text)
        if i:
            rows.append({"decode":dec,"images":prep,"text":txt})
        else:
            assert all(np.array_equal(a,b) for a,b in zip(cv_views,views))
            tensors = {k:{"dtype":str(v.dtype),"shape":list(v.shape),"bytes":v.numel()*v.element_size()}
                       for k,v in batch.items()}
            mask_all_valid = bool(torch.all(batch["pixel_mask"]==1))
        del batch, views
    medians = {stage:{key:median(row[stage][key] for row in rows) for key in rows[0][stage]}
               for stage in rows[0]}
    report = {"sample":m["sample_token"],"warmup_frames":1,"timed_frames":len(rows),"rows":rows,
              "median":medians,"six_jpeg_bytes":sum(i.nbytes for i in compressed),
              "host_image_inputs":tensors,"mask_all_valid":mask_all_valid,"torch_cpu_threads":torch.get_num_threads(),
              "opencv_threads":cv2.getNumThreads(),"scope":"CPU-only process; compressed bytes preloaded; disk I/O, H2D, GPU inference and SAM excluded."}
    out = Path("/out/gt-preprocess")
    out.mkdir(parents=True,exist_ok=True)
    (out/"host-preprocess.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print(json.dumps(medians,indent=2),tensors)


if __name__=="__main__":
    main()
