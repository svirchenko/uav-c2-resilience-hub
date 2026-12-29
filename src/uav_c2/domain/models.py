"""Immutable domain models for UAV C2 telemetry, missions, and EW resilience."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class LinkState(StrEnum):
    """Finite states of the radio/telemetry link between UAV and Ground Control."""

    DISCONNECTED = "DISCONNECTED"
    CONNECTED = "CONNECTED"
    DEGRADED = "DEGRADED"
    LINK_LOST = "LINK_LOST"
    FAILSAFE_RTL = "FAILSAFE_RTL"
    RECOVERED = "RECOVERED"


class TelemetryFrame(BaseModel):
    """Single sequence-numbered UAV telemetry snapshot."""

    model_config = ConfigDict(frozen=True)

    seq_id: int = Field(ge=1)
    session_id: str = Field(default="default", min_length=1)
    timestamp_utc: datetime
    uav_id: str = Field(min_length=1)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    alt_rel_m: float = Field(ge=-50.0, le=10000.0)
    groundspeed_ms: float = Field(ge=0.0, le=200.0)
    heading_deg: float = Field(ge=0.0, lt=360.0)
    battery_pct: float = Field(ge=0.0, le=100.0)
    flight_mode: str = Field(min_length=1)
    armed: bool
    replayed: bool = False
    rssi_dbm: float | None = None
    noise_dbm: float | None = None
    measured_rtt_ms: float | None = None


class MissionWaypoint(BaseModel):
    """Validated geographic waypoint for an autonomous UAV mission."""

    model_config = ConfigDict(frozen=True)

    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    alt_m: float = Field(default=30.0, ge=5.0, le=500.0)
    speed_ms: float = Field(default=10.0, ge=1.0, le=30.0)


class MissionPlan(BaseModel):
    """Mission definition consisting of an ordered sequence of waypoints."""

    model_config = ConfigDict(frozen=True)

    waypoints: list[MissionWaypoint] = Field(min_length=1, max_length=50)
    auto_start: bool = True


class FaultProfile(BaseModel):
    """Programmable EW link impairment parameters (Bernoulli or Gilbert-Elliott burst model)."""

    model_config = ConfigDict(frozen=True)

    packet_loss_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    latency_ms: int = Field(default=0, ge=0, le=5000)
    jitter_ms: int = Field(default=0, ge=0, le=2000)
    blackout: bool = False
    # Optional Gilbert-Elliott 2-state Markov burst-loss parameters (GOOD <-> BAD)
    burst_enter_prob: float = Field(default=0.0, ge=0.0, le=1.0)
    burst_exit_prob: float = Field(default=0.3, gt=0.0, le=1.0)
    burst_loss_pct: float = Field(default=90.0, ge=0.0, le=100.0)
    expires_at: datetime | None = None


class StateTransition(BaseModel):
    """Immutable audit record of a LinkStateMachine transition."""

    model_config = ConfigDict(frozen=True)

    uav_id: str
    from_state: LinkState
    to_state: LinkState
    reason: str
    occurred_at: datetime
    heartbeat_age_s: float = Field(ge=0.0)
    packet_loss_pct: float = Field(ge=0.0, le=100.0)


class DeadReckoningPoint(BaseModel):
    """Projected UAV position and growing CEP uncertainty during LINK_LOST / FAILSAFE_RTL."""

    model_config = ConfigDict(frozen=True)

    lat: float
    lon: float
    elapsed_s: float
    heading_deg: float
    groundspeed_ms: float
    cep_radius_m: float = Field(default=0.0, ge=0.0)
    mode_assumption: str = Field(default="COURSE_HOLD")


class CommandResult(BaseModel):
    """Structured response for operator UAV commands."""

    model_config = ConfigDict(frozen=True)

    accepted: bool
    command: str
    detail: str
    link_state: LinkState


class C2Snapshot(BaseModel):
    """Current Ground Control Station state snapshot for REST and UI hydration."""

    uav_id: str
    adapter_mode: str
    link_state: LinkState
    heartbeat_age_s: float | None
    rolling_loss_pct: float
    last_rtt_ms: float
    last_rssi_dbm: float | None = None
    last_noise_dbm: float | None = None
    edge_buffer_depth: int
    total_replayed_frames: int
    total_dropped_frames: int
    active_fault_profile: FaultProfile
    last_telemetry: TelemetryFrame | None
    dead_reckoning: DeadReckoningPoint | None
    active_waypoints: list[MissionWaypoint]
