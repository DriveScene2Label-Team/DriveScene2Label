"""Triton Python models for GPU DALI preprocessing and the existing split TensorRT engine."""
import json
import numpy as np
import triton_python_backend_utils as pb


class ImagesModel:
    def execute(self,requests):
        responses=[]
        for request in requests:
            images=pb.get_input_tensor_by_name(request,"JPEG_FRAMES").as_numpy().tolist()
            if len(images)!=6 or any(not img.startswith(b"\xff\xd8") for img in images):
                raise ValueError("Expected six JPEG camera views")
            sizes=np.asarray([len(img) for img in images],dtype=np.int32)
            data=np.frombuffer(b"".join(images),dtype=np.uint8)
            responses.append(pb.InferenceResponse(output_tensors=[pb.Tensor("JPEG",data),pb.Tensor("LENGTHS",sizes)]))
        return responses


class DetectorModel:
    def initialize(self,args):
        from prep_offload import DaliImages,Detector
        from trt_ten import config
        self.detector=Detector(config())
        self.prep=DaliImages(self.detector.processor)
        self.logged=False

    def execute(self,requests):
        import torch
        responses=[]
        for request in requests:
            data=pb.get_input_tensor_by_name(request,"JPEG").as_numpy()
            sizes=pb.get_input_tensor_by_name(request,"LENGTHS").as_numpy()
            if len(sizes)!=6 or np.any(sizes<=0) or int(sizes.sum())!=len(data):
                raise ValueError("Invalid JPEG batch lengths")
            jpegs=np.split(data,np.cumsum(sizes[:-1]))
            with torch.inference_mode(),torch.cuda.stream(self.detector.runtime.stream):
                pixels=self.prep.prepare(jpegs)
                boxes=self.detector.infer({"pixel_values":pixels},True)
                if not self.logged:
                    same=pixels.data_ptr()==self.detector.runtime.bound_pixels.data_ptr()
                    if not same: raise RuntimeError("DALI pixel tensor was not bound directly")
                    pb.Logger.log_info(f"VESPA DALI CUDA tensor={pixels.device} shape={tuple(pixels.shape)} direct_TRT_binding={same}")
                    self.logged=True
            text=json.dumps(boxes,separators=(",",":"),allow_nan=False).encode()
            responses.append(pb.InferenceResponse(output_tensors=[pb.Tensor("BOXES",np.array([text],dtype=object))]))
        return responses
