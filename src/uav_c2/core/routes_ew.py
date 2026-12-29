"""REST API endpoints for programmable Electronic Warfare (EW) fault injection."""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from uav_c2.core.auth import require_role
from uav_c2.core.coordinator import C2Coordinator
from uav_c2.domain.models import FaultProfile

router = APIRouter(
    prefix="/api/v1/ew",
    tags=["EW Fault Injection"],
    dependencies=[Depends(require_role("ew_sim", "operator"))],
)


class FaultProfileRequest(BaseModel):
    packet_loss_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    latency_ms: int = Field(default=0, ge=0, le=5000)
    jitter_ms: int = Field(default=0, ge=0, le=2000)
    burst_enter_prob: float = Field(default=0.0, ge=0.0, le=1.0)
    burst_exit_prob: float = Field(default=0.3, gt=0.0, le=1.0)
    burst_loss_pct: float = Field(default=90.0, ge=0.0, le=100.0)
    duration_s: float | None = Field(default=None, gt=0.0, le=300.0)


class BlackoutRequest(BaseModel):
    duration_s: float = Field(default=15.0, ge=1.0, le=120.0)


def _coord(request: Request) -> C2Coordinator:
    coord: C2Coordinator = request.app.state.coordinator
    return coord


@router.post("/fault-profile", response_model=FaultProfile)
async def set_fault_profile(body: FaultProfileRequest, request: Request) -> FaultProfile:
    expires = (
        datetime.now(UTC) + timedelta(seconds=body.duration_s)
        if body.duration_s is not None
        else None
    )
    profile = FaultProfile(
        packet_loss_pct=body.packet_loss_pct,
        latency_ms=body.latency_ms,
        jitter_ms=body.jitter_ms,
        blackout=body.packet_loss_pct >= 100.0,
        burst_enter_prob=body.burst_enter_prob,
        burst_exit_prob=body.burst_exit_prob,
        burst_loss_pct=body.burst_loss_pct,
        expires_at=expires,
    )
    return _coord(request).apply_fault_profile(profile)


@router.post("/blackout", response_model=FaultProfile)
async def trigger_blackout(body: BlackoutRequest, request: Request) -> FaultProfile:
    return _coord(request).trigger_blackout(duration_s=body.duration_s)


@router.post("/clear", response_model=FaultProfile)
async def clear_faults(request: Request) -> FaultProfile:
    return _coord(request).clear_faults()
