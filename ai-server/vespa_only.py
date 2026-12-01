"""VESPA-only ASGI entry point for hosts sharing one GPU with the camera ingest workers."""
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from routers import auto_label, system
from services.capability_service import CapabilityService
from services.gpu_gate import GpuBusy
from services.gpu_health import gpu_available
from services.vespa_service import VespaError, VespaService


app = FastAPI(title="DriveScene2Label VESPA")
app.state.vespa_service = VespaService()
app.state.capability_service = CapabilityService(vespa_service=app.state.vespa_service)
app.include_router(auto_label.router)
app.include_router(system.router)


@app.exception_handler(GpuBusy)
@app.exception_handler(VespaError)
def inference_error(request, error):
    headers = {"Retry-After": "2"} if isinstance(error, GpuBusy) else None
    return JSONResponse(status_code=error.status_code, headers=headers,
                        content={"detail": {"code": error.code, "message": str(error)}})


@app.get("/health", tags=["system"])
def health():
    configured = app.state.vespa_service.configured()
    available = gpu_available()
    return JSONResponse(status_code=200 if configured and available else 503,
                        content={"gpu_available": available, "vespa_configured": configured})
