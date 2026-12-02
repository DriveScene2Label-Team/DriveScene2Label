from fastapi import APIRouter, Request, HTTPException
from pathlib import Path
import re
from uuid import UUID
from fastapi.responses import FileResponse
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from schemas.recording import RecordingBlueprintRequest, RecordingRequest, RecordingResponse


class CodedValidationRoute(APIRoute):
    """422 as {"detail":{"code","message"}} for this router only; never echoes input values."""
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def route(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                message = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5])
                return JSONResponse(status_code=422, content={"detail": {"code": "RECORDING_INVALID_REQUEST", "message": message}})
        return route


router = APIRouter(prefix="/recordings", tags=["recordings"], route_class=CodedValidationRoute)

@router.get("/files/{recording_id}/{token}/{scene}")
def exported_file(recording_id: int, token: UUID, scene: str, request: Request):
    if recording_id < 1 or not re.fullmatch(r"scene-[0-9]{4}", scene):
        raise HTTPException(404)
    root = Path(request.app.state.recording_service.output_root).resolve()
    path = root / f"{recording_id}-{token}" / f"{scene}.rrd"
    if path.resolve() != path or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/octet-stream")

@router.post("", response_model=RecordingResponse,
             responses={422: {"description": "Invalid request or path"}, 404: {"description": "Lidar file missing"},
                        503: {"description": "SDK/config missing"}, 502: {"description": "Exporter failed"}, 504: {"description": "Timeout"}})
def create_recording(body: RecordingRequest, request: Request):
    # Sync route runs in FastAPI's thread pool while the exporter subprocess writes the .rrd.
    return request.app.state.recording_service.export(body)


@router.post("/blueprints", responses={422: {"description": "Invalid request"}, 503: {"description": "SDK/config missing"},
                                      502: {"description": "Blueprint export failed"}, 504: {"description": "Timeout"}})
def create_blueprint(body: RecordingBlueprintRequest, request: Request):
    data = request.app.state.recording_service.blueprint(body)
    return Response(content=data, media_type="application/octet-stream", headers={"X-Content-Type-Options": "nosniff"})
