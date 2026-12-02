"""Static Grounding DINO TensorRT bindings shared by the benchmark and VESPA worker."""
import hashlib


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class Part:
    def __init__(self,trt,runtime,path):
        import torch
        self.sha256=digest(path)
        self.name=path.name
        self.engine=runtime.deserialize_cuda_engine(path.read_bytes())
        if self.engine is None: raise RuntimeError(path)
        self.context=self.engine.create_execution_context(trt.ExecutionContextAllocationStrategy.USER_MANAGED)
        if self.context is None: raise RuntimeError("Could not create context")
        self.inputs,self.outputs={},{}
        for i in range(self.engine.num_io_tensors):
            n=self.engine.get_tensor_name(i)
            shape=tuple(self.engine.get_tensor_shape(n))
            types={"FLOAT":torch.float32,"HALF":torch.float16,"INT64":torch.int64,"INT32":torch.int32,"BOOL":torch.bool}
            ty=types[self.engine.get_tensor_dtype(n).name]
            if any(d<=0 for d in shape): raise ValueError((n,shape))
            target=self.inputs if self.engine.get_tensor_mode(n)==trt.TensorIOMode.INPUT else self.outputs
            target[n]=(shape,ty)

    def bind(self,inputs,outputs):
        for spec,values in [(self.inputs,inputs),(self.outputs,outputs)]:
            if set(spec)!=set(values): raise ValueError(("bindings",set(spec),set(values)))
            for n,(shape,ty) in spec.items():
                tensor=values[n]
                if tuple(tensor.shape)!=shape or tensor.dtype!=ty or not tensor.is_cuda or not tensor.is_contiguous():
                    raise ValueError((n,shape,ty,tuple(tensor.shape),tensor.dtype))
                if not self.context.set_tensor_address(n,tensor.data_ptr()): raise RuntimeError(n)

    def execute(self,events):
        import torch
        stream=torch.cuda.current_stream()
        start=torch.cuda.Event(enable_timing=True)
        end=torch.cuda.Event(enable_timing=True)
        start.record(stream)
        if not self.context.execute_async_v3(stream.cuda_stream): raise RuntimeError("TensorRT enqueue failed")
        end.record(stream)
        events.append((start,end))


class SplitRuntime:
    def __init__(self,lengths,precision,root):
        import torch
        import tensorrt as trt
        self.stream=torch.cuda.Stream()
        self.logger=trt.Logger(trt.Logger.WARNING)
        self.runtime=trt.Runtime(self.logger)
        file="model.engine" if precision=="fp32" else "model-fp16.engine"
        self.prefix=Part(trt,self.runtime,root/"prefix"/file)
        self.suffixes={int(l):Part(trt,self.runtime,root/f"len{l}"/file) for l in lengths}
        parts=[self.prefix,*self.suffixes.values()]
        required=max(p.engine.device_memory_size_v2 for p in parts)
        self.arena=torch.empty((max(required,1),),dtype=torch.uint8,device="cuda")
        if self.arena.data_ptr()%256: raise RuntimeError("Unaligned TensorRT arena")
        for p in parts:
            p.context.set_device_memory(self.arena.data_ptr(),self.arena.numel())
        def buffers(spec):
            return {n:torch.empty(shape,dtype=ty,device="cuda") for n,(shape,ty) in spec.items()}
        self.features=buffers(self.prefix.outputs)
        self.result={}
        self.text_buffers={}
        for length,suffix in self.suffixes.items():
            for k,sp in self.prefix.outputs.items():
                if sp!=suffix.inputs[k]: raise ValueError(("incompatible feature",k,sp,suffix.inputs[k]))
            self.text_buffers[length]=buffers({n:sp for n,sp in suffix.inputs.items() if n in ("input_ids","attention_mask","token_type_ids")})
            self.result[length]=buffers(suffix.outputs)
        self.image=buffers(self.prefix.inputs)
        mask_shape,mask_dtype=next(iter(self.suffixes.values())).inputs["pixel_mask"]
        self.mask=torch.empty(mask_shape,dtype=mask_dtype,device="cuda")
        self.mask_is_all_valid=False
        self.bound_pixels=self.image["pixel_values"]
        self.events=[]
        self.calls=0
        self.prefix.bind(self.image,self.features)
        for length,part in self.suffixes.items():
            part.bind({**self.text_buffers[length],**self.features,"pixel_mask":self.mask},self.result[length])
        self.metadata={"device_workspace_bytes_shared":required,
            "prefix_reuse":"One prefix per six-camera pass, GPU-resident outputs reused across all prompts",
            "suffix_lengths":sorted(self.suffixes),"feature_shapes":{n:list(t.shape) for n,t in self.features.items()},
            "engines":{str(k):{"file":p.name,"sha256":p.sha256,"context_bytes":p.engine.device_memory_size_v2,
                "input_dtype":{n:str(sp[1]) for n,sp in p.inputs.items()},"output_dtype":{n:str(sp[1]) for n,sp in p.outputs.items()}}
                for k,p in {"prefix":self.prefix,**self.suffixes}.items()}}

    def begin(self,images, *, unpadded=False):
        self.events.clear()
        self.calls=0
        import torch
        pixels=images["pixel_values"]
        staging=self.image["pixel_values"]
        if pixels.shape!=staging.shape or pixels.dtype!=staging.dtype:
            raise ValueError("Pixel layout differs from the static engine")
        if unpadded == ("pixel_mask" in images):
            raise ValueError("Supply the real padding mask or explicitly declare unpadded inputs")
        with torch.cuda.stream(self.stream):
            if pixels.is_cuda:
                if pixels.device!=staging.device or not pixels.is_contiguous():
                    raise ValueError("GPU input must be contiguous and on the engine device")
                # The producer must hand off on this stream. Keep its allocation alive.
                pixels.record_stream(self.stream)
                binding=pixels
            else:
                staging.copy_(pixels)
                binding=staging
            if self.bound_pixels.data_ptr()!=binding.data_ptr():
                self.prefix.bind({"pixel_values":binding},self.features)
            self.bound_pixels=binding
            if unpadded:
                if not self.mask_is_all_valid:
                    self.mask.fill_(1)
                    self.mask_is_all_valid=True
            else:
                mask=images["pixel_mask"]
                if mask.shape!=self.mask.shape or mask.dtype!=self.mask.dtype:
                    raise ValueError("Invalid padding mask shape or dtype")
                self.mask.copy_(mask)
                self.mask_is_all_valid=False
            self.prefix.execute(self.events)

    def predict(self,length,text):
        import torch
        entries=self.text_buffers[length]
        with torch.cuda.stream(self.stream):
            for n,buf in entries.items(): buf.copy_(text[n])
            self.suffixes[length].execute(self.events)
            self.calls+=1
            return {n:out.cpu() for n,out in self.result[length].items()}

    def engine_seconds(self):
        if self.calls!=10 or len(self.events)!=11: raise RuntimeError(f"Expected 1 prefix + 10 suffixes, got {len(self.events)}")
        self.events[-1][1].synchronize()
        return sum(a.elapsed_time(b) for a,b in self.events)/1000
