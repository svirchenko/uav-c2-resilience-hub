"""REST API endpoints for UAV state, mission commands, and link incident audit log."""

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from uav_c2.core.coordinator import C2Coordinator
from uav_c2.domain.models import C2Snapshot, CommandResult, MissionPlan

router = APIRouter(prefix="/api/v1", tags=["UAV C2"])


class TakeoffRequest(BaseModel):
    alt_m: float = Field(default=30.0, ge=5.0, le=500.0)


def _coord(request: Request) -> C2Coordinator:
    coord: C2Coordinator = request.app.state.coordinator
    return coord


@router.get("/health")
async def health(request: Request) -> dict[str, object]:
    coord = _coord(request)
    snap = coord.get_snapshot()
    return {
        "status": "ok",
        "uav_id": coord.uav_id,
        "adapter": coord.adapter_name,
        "link_state": snap.link_state.value,
        "ws_clients": coord.ws_hub.client_count,
    }


@router.get("/uav/state", response_model=C2Snapshot)
async def get_uav_state(request: Request) -> C2Snapshot:
    return _coord(request).get_snapshot()


@router.post("/uav/takeoff", response_model=CommandResult)
async def takeoff(body: TakeoffRequest, request: Request) -> CommandResult:
    return await _coord(request).takeoff(alt_m=body.alt_m)


@router.post("/uav/mission", response_model=CommandResult)
async def upload_mission(plan: MissionPlan, request: Request) -> CommandResult:
    return await _coord(request).start_mission(plan.waypoints)


@router.post("/uav/rtl", response_model=CommandResult)
async def return_to_launch(request: Request) -> CommandResult:
    return await _coord(request).return_to_launch()


@router.get("/incidents")
async def list_incidents(request: Request, limit: int = 50) -> dict[str, object]:
    coord = _coord(request)
    items = await coord.repository.list_incidents(limit=min(max(limit, 1), 200))
    total_logged = await coord.repository.count_telemetry(coord.uav_id)
    return {
        "uav_id": coord.uav_id,
        "total_telemetry_persisted": total_logged,
        "incidents": items,
    }
