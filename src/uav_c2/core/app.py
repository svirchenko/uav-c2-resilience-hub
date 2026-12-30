"""FastAPI application factory wiring C2 Core, WebSockets, Prometheus, and Operator UI."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from uav_c2.config import Settings
from uav_c2.core.auth import parse_api_keys
from uav_c2.core.coordinator import C2Coordinator
from uav_c2.core.metrics import C2Metrics
from uav_c2.core.repository import MissionRepository
from uav_c2.core.routes_ew import router as ew_router
from uav_c2.core.routes_missions import router as missions_router
from uav_c2.core.ws_hub import WebSocketHub
from uav_c2.domain.link_fsm import LinkThresholds
from uav_c2.domain.safety import SafetyEnvelope
from uav_c2.gateway.fault_injector import EwFaultInjector
from uav_c2.gateway.mavlink_adapter import MavlinkAdapter
from uav_c2.gateway.mock_uav_adapter import MockUavAdapter
from uav_c2.gateway.ports import UavLinkProtocol
from uav_c2.gateway.qgc_proxy import QgcMavlinkProxy

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


def _resolve_ui_dir() -> Path:
    for candidate in (
        Path(__file__).resolve().parents[3] / "ui",
        Path.cwd() / "ui",
    ):
        if candidate.is_dir():
            return candidate
    return Path.cwd() / "ui"


UI_DIR = _resolve_ui_dir()


def _build_adapter(settings: Settings) -> UavLinkProtocol:
    if settings.uav_adapter == "mavlink":
        return MavlinkAdapter(
            connection_url=settings.mavlink_connection_url,
            uav_id=settings.uav_id,
            signing_key=settings.mavlink_signing_key,
        )
    if settings.uav_adapter == "grpc_edge":
        from uav_c2.gateway.grpc_edge_adapter import GrpcEdgeAdapter

        return GrpcEdgeAdapter(
            uav_id=settings.uav_id,
            bind_address=settings.edge_grpc_bind,
            tls_ca_path=settings.edge_grpc_tls_ca,
            tls_cert_path=settings.edge_grpc_tls_cert,
            tls_key_path=settings.edge_grpc_tls_key,
            allow_insecure_dev=settings.edge_grpc_insecure,
        )
    return MockUavAdapter(
        uav_id=settings.uav_id,
        home_lat=settings.home_lat,
        home_lon=settings.home_lon,
        tick_hz=settings.telemetry_hz,
        gcs_failsafe_timeout_s=settings.link_failsafe_rtl_age_s,
    )


def create_app(
    settings: Settings | None = None,
    adapter: UavLinkProtocol | None = None,
    fault_injector: EwFaultInjector | None = None,
    watchdog_interval_s: float = 0.25,
) -> FastAPI:
    """Create a configured FastAPI app instance with isolated state for testing."""
    cfg = settings or Settings()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        uav_adapter = adapter or _build_adapter(cfg)
        thresholds = LinkThresholds(
            degraded_age_s=cfg.link_degraded_age_s,
            lost_age_s=cfg.link_lost_age_s,
            failsafe_rtl_age_s=cfg.link_failsafe_rtl_age_s,
            degraded_loss_pct=cfg.link_degraded_loss_pct,
            degraded_rtt_ms=cfg.link_degraded_rtt_ms,
            recovery_streak_required=cfg.link_recovery_streak,
        )
        envelope = SafetyEnvelope(
            home_lat=cfg.home_lat,
            home_lon=cfg.home_lon,
            max_radius_m=cfg.geofence_max_radius_m,
            max_alt_m=cfg.geofence_max_alt_m,
        )
        coord = C2Coordinator(
            uav_id=cfg.uav_id,
            adapter=uav_adapter,
            repository=MissionRepository(cfg.db_path),
            ws_hub=WebSocketHub(),
            metrics=C2Metrics(),
            fault_injector=fault_injector or EwFaultInjector(),
            thresholds=thresholds,
            safety_envelope=envelope,
            edge_buffer_max_frames=cfg.edge_buffer_max_frames,
            watchdog_interval_s=watchdog_interval_s,
        )
        app_instance.state.coordinator = coord
        app_instance.state.api_keys = parse_api_keys(cfg.c2_api_keys)
        qgc_proxy: QgcMavlinkProxy | None = None
        if cfg.uav_adapter == "mavlink" and cfg.qgc_proxy_enabled and adapter is None:
            qgc_proxy = QgcMavlinkProxy(
                listen_port=cfg.qgc_proxy_port,
                upstream_host=cfg.qgc_upstream_host,
                upstream_port=cfg.qgc_upstream_port,
                is_blackout=coord.is_blackout,
            )
            await qgc_proxy.start()
        await coord.start()
        try:
            yield
        finally:
            await coord.stop()
            if qgc_proxy is not None:
                await qgc_proxy.stop()

    application = FastAPI(
        title="UAV C2 Telemetry & Link-Resilience Hub",
        version="0.2.0",
        description=(
            "Fault-tolerant UAV Command & Control platform demonstrating deterministic EW "
            "link-loss FSM, edge store-and-forward replay, safety envelopes, and ArduPilot SITL."
        ),
        lifespan=lifespan,
    )

    application.include_router(missions_router)
    application.include_router(ew_router)

    @application.get("/metrics", include_in_schema=False)
    async def prometheus_metrics() -> Response:
        coord: C2Coordinator = application.state.coordinator
        payload, content_type = coord.metrics.render()
        return Response(content=payload, media_type=content_type)

    @application.websocket("/ws/telemetry")
    async def telemetry_ws(ws: WebSocket) -> None:
        coord: C2Coordinator = application.state.coordinator
        await coord.ws_hub.connect(ws)
        try:
            await ws.send_json(
                {
                    "type": "snapshot",
                    "snapshot": coord.get_snapshot().model_dump(mode="json"),
                }
            )
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            await coord.ws_hub.disconnect(ws)
        except Exception:
            await coord.ws_hub.disconnect(ws)

    if UI_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")

        @application.get("/", include_in_schema=False)
        async def index() -> FileResponse:
            return FileResponse(UI_DIR / "index.html")

    return application


app = create_app()
