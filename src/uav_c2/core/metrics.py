"""Prometheus observability metrics scoped to an isolated CollectorRegistry."""

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from uav_c2.domain.models import LinkState

LINK_STATE_CODE: dict[LinkState, int] = {
    LinkState.DISCONNECTED: 0,
    LinkState.CONNECTED: 1,
    LinkState.DEGRADED: 2,
    LinkState.LINK_LOST: 3,
    LinkState.FAILSAFE_RTL: 4,
    LinkState.RECOVERED: 5,
}


class C2Metrics:
    """Encapsulates Prometheus metrics with an isolated registry per app instance."""

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry or CollectorRegistry()
        self.link_state = Gauge(
            "uav_link_state",
            (
                "Current UAV link state (0=DISCONNECTED, 1=CONNECTED, 2=DEGRADED, "
                "3=LINK_LOST, 4=FAILSAFE_RTL, 5=RECOVERED)"
            ),
            ["uav_id"],
            registry=self.registry,
        )
        self.heartbeat_age_s = Gauge(
            "uav_heartbeat_age_seconds",
            "Seconds elapsed since last received UAV heartbeat/telemetry frame",
            ["uav_id"],
            registry=self.registry,
        )
        self.edge_buffer_depth = Gauge(
            "uav_edge_buffer_depth",
            "Number of telemetry frames currently buffered on edge gateway awaiting replay",
            ["uav_id"],
            registry=self.registry,
        )
        self.radio_rssi_dbm = Gauge(
            "uav_radio_rssi_dbm",
            "Observed radio signal strength (RSSI) in dBm from MAVLink RADIO_STATUS",
            ["uav_id"],
            registry=self.registry,
        )
        self.radio_noise_dbm = Gauge(
            "uav_radio_noise_dbm",
            "Observed radio noise floor in dBm from MAVLink RADIO_STATUS",
            ["uav_id"],
            registry=self.registry,
        )
        self.telemetry_latency_ms = Histogram(
            "uav_telemetry_latency_ms",
            "Observed telemetry RTT/delay in milliseconds",
            ["uav_id"],
            buckets=(5, 25, 50, 100, 250, 400, 750, 1500, 3000),
            registry=self.registry,
        )
        self.packets_received = Counter(
            "uav_packets_received_total",
            "Total live telemetry frames delivered to C2 Core",
            ["uav_id"],
            registry=self.registry,
        )
        self.packets_dropped = Counter(
            "uav_packets_dropped_total",
            "Total telemetry frames dropped under EW impairment",
            ["uav_id"],
            registry=self.registry,
        )
        self.replayed_frames = Counter(
            "uav_replayed_frames_total",
            "Total buffered telemetry frames reconciled after link recovery",
            ["uav_id"],
            registry=self.registry,
        )
        self.link_incidents = Counter(
            "uav_link_incidents_total",
            "Total link state transitions recorded",
            ["uav_id", "to_state"],
            registry=self.registry,
        )

    def render(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
