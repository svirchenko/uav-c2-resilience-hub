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

    uav_adapter: Literal["mock", "mavlink"] = "mock"
    uav_id: str = "uav-alpha-01"
    mavlink_connection_url: str = "udp:0.0.0.0:14550"

    home_lat: float = Field(default=50.4501, ge=-90.0, le=90.0)
    home_lon: float = Field(default=30.5234, ge=-180.0, le=180.0)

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
