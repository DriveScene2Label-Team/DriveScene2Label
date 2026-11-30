"""Check default split inference and the padded/unpadded mask transition on the actual engine."""
import torch

from integrated import trt_predictor
from prep_offload import RESULT
from trt_ten import config,load_views,read,save
import trt_split


if __name__=="__main__":
    trt_split.AUDIT=RESULT/"verification-runtime"
    m=config()
    views,_=load_views(m)
    runtime,predict=trt_predictor("trt-split-fp16",m)
    expected=[c["boxes"] for c in read(RESULT/"reference"/"warmup.json")["cameras"]]
    assert predict(views)==expected and runtime.mask_is_all_valid
    address=runtime.mask.data_ptr()
    with torch.cuda.stream(runtime.stream),torch.inference_mode():
        pixels=runtime.image["pixel_values"]
        real=torch.ones_like(runtime.mask)
        real[:,:,-1]=0
        runtime.begin({"pixel_values":pixels,"pixel_mask":real})
        assert not runtime.mask_is_all_valid and torch.equal(real,runtime.mask)
        runtime.begin({"pixel_values":pixels},unpadded=True)
        assert runtime.mask_is_all_valid and runtime.mask.data_ptr()==address and bool(runtime.mask.all())
        try:
            runtime.begin({"pixel_values":pixels})
        except ValueError:
            pass
        else:
            raise AssertionError("Missing padding provenance was accepted")
    save(RESULT/"mask-check.json",{"normal_entry_exact_2d":True,"explicit_padded_mask_preserved":True,
                                  "unpadded_mask_restored":True,"device_mask_pointer_stable":True,
                                  "missing_mask_rejected":True})
