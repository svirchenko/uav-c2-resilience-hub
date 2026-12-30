"""Typed runtime configuration loaded from environment variables."""

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings with safe local defaults."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    uav_adapter: Literal["mock", "mavlink", "grpc_edge"] = "mock"
    uav_id: str = "uav-alpha-01"
    mavlink_connection_url: str = "tcp:sitl:5760"
    mavlink_signing_key: str | None = None

    # Outbound gRPC/mTLS server settings for UAV_ADAPTER=grpc_edge (C++20 edge-agent)
    edge_grpc_bind: str = "0.0.0.0:50051"
    edge_grpc_tls_ca: str | None = None
    edge_grpc_tls_cert: str | None = None
    edge_grpc_tls_key: str | None = None
    edge_grpc_insecure: bool = False

    # QGroundControl parallel MAVLink 2 proxy
    qgc_proxy_enabled: bool = True
    qgc_proxy_port: int = Field(default=5762, ge=1, le=65535)
    qgc_upstream_host: str = "sitl"
    qgc_upstream_port: int = Field(default=5762, ge=1, le=65535)

    # Synthetic home coordinates (Kyiv demo center) & tactical safety envelope
    home_lat: float = Field(default=50.4501, ge=-90.0, le=90.0)
    home_lon: float = Field(default=30.5234, ge=-180.0, le=180.0)
    geofence_max_radius_m: float = Field(default=5000.0, gt=50.0)
    geofence_max_alt_m: float = Field(default=150.0, ge=10.0, le=500.0)

    # Optional API Key RBAC: comma-separated "key:role" pairs (roles: operator, ew_sim, observer)
    # Leave unset for frictionless local demo mode.
    c2_api_keys: str | None = None

    c2_host: str = "0.0.0.0"
    c2_port: int = Field(default=8000, ge=1, le=65535)
    db_path: str = "./data/uav_c2.db"

    # Link-Resilience FSM thresholds
    link_degraded_age_s: float = Field(default=1.5, gt=0.0)
    link_lost_age_s: float = Field(default=3.5, gt=0.0)
    link_failsafe_rtl_age_s: float = Field(default=10.0, gt=0.0)
    link_degraded_loss_pct: float = Field(default=15.0, ge=0.0, le=100.0)
    link_degraded_rtt_ms: float = Field(default=400.0, gt=0.0)
    link_recovery_streak: int = Field(default=3, ge=1)
    edge_buffer_max_frames: int = Field(default=2000, ge=10)
    telemetry_hz: int = Field(default=10, ge=1, le=50)
