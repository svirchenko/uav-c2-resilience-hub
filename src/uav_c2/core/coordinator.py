"""C2Coordinator orchestrating UAV link ingestion, EW resilience FSM, replay, and commands."""

import asyncio
import contextlib
import logging
from collections import deque
from datetime import UTC, datetime

from uav_c2.core.metrics import LINK_STATE_CODE, C2Metrics
from uav_c2.core.repository import MissionRepository
from uav_c2.core.ws_hub import WebSocketHub
from uav_c2.domain.link_fsm import LinkStateMachine, LinkThresholds
from uav_c2.domain.models import (
    C2Snapshot,
    CommandResult,
    DeadReckoningPoint,
    FaultProfile,
    LinkState,
    MissionWaypoint,
    StateTransition,
    TelemetryFrame,
)
from uav_c2.domain.ring_buffer import TelemetryRingBuffer
from uav_c2.gateway.fault_injector import EwFaultInjector
from uav_c2.gateway.ports import UavLinkProtocol

logger = logging.getLogger(__name__)


class C2Coordinator:
    """Central C2 service connecting edge UAV adapter, EW simulator, FSM, DB, and UI."""

    def __init__(
        self,
        uav_id: str,
        adapter: UavLinkProtocol,
        repository: MissionRepository,
        ws_hub: WebSocketHub,
        metrics: C2Metrics,
        fault_injector: EwFaultInjector | None = None,
        thresholds: LinkThresholds | None = None,
        edge_buffer_max_frames: int = 2000,
        watchdog_interval_s: float = 0.25,
    ) -> None:
        self._uav_id = uav_id
        self._adapter = adapter
        self._repo = repository
        self._ws_hub = ws_hub
        self._metrics = metrics
        self._ew = fault_injector or EwFaultInjector()
        self._fsm = LinkStateMachine(uav_id=uav_id, thresholds=thresholds)
        self._edge_buffer = TelemetryRingBuffer(max_size=edge_buffer_max_frames)
        self._watchdog_interval_s = watchdog_interval_s

        # Rolling window of last 50 packet delivery outcomes (True=received, False=dropped)
        self._delivery_window: deque[bool] = deque(maxlen=50)
        self._last_telemetry: TelemetryFrame | None = None
        self._last_acked_seq: int = 0
        self._last_rtt_ms: float = 0.0
        self._total_replayed_frames: int = 0
        self._total_dropped_frames: int = 0
        self._active_waypoints: list[MissionWaypoint] = []

        self._tasks: list[asyncio.Task[None]] = []
        self._running = False

    @property
    def uav_id(self) -> str:
        return self._uav_id

    @property
    def adapter_name(self) -> str:
        return self._adapter.adapter_name

    @property
    def metrics(self) -> C2Metrics:
        return self._metrics

    @property
    def repository(self) -> MissionRepository:
        return self._repo

    @property
    def ws_hub(self) -> WebSocketHub:
        return self._ws_hub

    def rolling_loss_pct(self) -> float:
        if not self._delivery_window:
            return 0.0
        dropped = sum(1 for ok in self._delivery_window if not ok)
        return round((dropped / len(self._delivery_window)) * 100.0, 1)

    async def start(self) -> None:
        await self._repo.initialize()
        await self._adapter.connect()
        self._running = True
        self._metrics.link_state.labels(uav_id=self._uav_id).set(LINK_STATE_CODE[self._fsm.state])
        self._tasks = [
            asyncio.create_task(self._telemetry_loop(), name="uav-telemetry-loop"),
            asyncio.create_task(self._watchdog_loop(), name="uav-watchdog-loop"),
        ]

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        await self._adapter.close()
        await self._repo.close()

    async def _telemetry_loop(self) -> None:
        try:
            async for frame in self._adapter.stream_telemetry():
                if not self._running:
                    break
                await self._handle_incoming_frame(frame)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Telemetry loop crashed for %s", self._uav_id)

    async def _handle_incoming_frame(self, frame: TelemetryFrame) -> None:
        now = datetime.now(UTC)
        if self._ew.should_drop(now):
            self._delivery_window.append(False)
            self._total_dropped_frames += 1
            self._edge_buffer.push(frame)
            self._metrics.packets_dropped.labels(uav_id=self._uav_id).inc()
            self._metrics.edge_buffer_depth.labels(uav_id=self._uav_id).set(len(self._edge_buffer))
            return

        delay_s = self._ew.compute_delay_s(now)
        if delay_s > 0.0:
            await asyncio.sleep(delay_s)

        arrival_time = datetime.now(UTC)
        rtt_ms = round(delay_s * 1000.0, 1)
        self._last_rtt_ms = rtt_ms
        self._delivery_window.append(True)
        loss_pct = self.rolling_loss_pct()

        # Notify UAV that GCS link is alive (resets onboard GCS failsafe timer)
        await self._adapter.notify_gcs_heartbeat()

        transition = self._fsm.record_frame(now=arrival_time, rtt_ms=rtt_ms, loss_pct=loss_pct)
        if transition is not None:
            await self._on_transition(transition)

        replayed_count = 0
        if self._fsm.state == LinkState.RECOVERED:
            buffered = self._edge_buffer.drain_after(self._last_acked_seq)
            if buffered:
                inserted = await self._repo.bulk_insert_telemetry(buffered)
                replayed_count = len(buffered)
                self._total_replayed_frames += replayed_count
                self._metrics.replayed_frames.labels(uav_id=self._uav_id).inc(replayed_count)
                logger.info(
                    "Reconciled %d buffered frames (%d new DB rows) after EW recovery",
                    replayed_count,
                    inserted,
                )
            # Clear stale pre-recovery blackout drops so rolling loss reflects post-recovery link
            self._delivery_window.clear()
            self._delivery_window.append(True)
            self._metrics.edge_buffer_depth.labels(uav_id=self._uav_id).set(len(self._edge_buffer))
            rec_transition = self._fsm.mark_reconciled(arrival_time, replayed_count=replayed_count)
            if rec_transition is not None:
                await self._on_transition(rec_transition)

        await self._repo.bulk_insert_telemetry([frame])
        self._last_telemetry = frame
        self._last_acked_seq = max(self._last_acked_seq, frame.seq_id)

        self._metrics.packets_received.labels(uav_id=self._uav_id).inc()
        self._metrics.telemetry_latency_ms.labels(uav_id=self._uav_id).observe(rtt_ms)
        self._metrics.heartbeat_age_s.labels(uav_id=self._uav_id).set(0.0)
        self._metrics.edge_buffer_depth.labels(uav_id=self._uav_id).set(len(self._edge_buffer))

        await self._ws_hub.broadcast(
            {
                "type": "telemetry",
                "snapshot": self.get_snapshot(arrival_time).model_dump(mode="json"),
                "replayed_this_tick": replayed_count,
            }
        )

    async def _watchdog_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._watchdog_interval_s)
            now = datetime.now(UTC)
            age = self._fsm.heartbeat_age_s(now)
            if age is not None:
                self._metrics.heartbeat_age_s.labels(uav_id=self._uav_id).set(age)

            transition = self._fsm.evaluate_timeout(now)
            if transition is not None:
                await self._on_transition(transition)

            if self._fsm.state in (LinkState.LINK_LOST, LinkState.FAILSAFE_RTL):
                await self._ws_hub.broadcast(
                    {
                        "type": "watchdog",
                        "snapshot": self.get_snapshot(now).model_dump(mode="json"),
                    }
                )

    async def _on_transition(self, transition: StateTransition) -> None:
        self._metrics.link_state.labels(uav_id=self._uav_id).set(
            LINK_STATE_CODE[transition.to_state]
        )
        self._metrics.link_incidents.labels(
            uav_id=self._uav_id,
            to_state=transition.to_state.value,
        ).inc()
        await self._repo.record_incident(transition)
        logger.warning(
            "Link transition [%s]: %s -> %s (%s)",
            transition.uav_id,
            transition.from_state.value,
            transition.to_state.value,
            transition.reason,
        )
        await self._ws_hub.broadcast(
            {
                "type": "link_transition",
                "transition": transition.model_dump(mode="json"),
                "snapshot": self.get_snapshot(transition.occurred_at).model_dump(mode="json"),
            }
        )

    def _can_transmit_command(self) -> bool:
        return not self._ew.current_profile().blackout and self._fsm.state not in (
            LinkState.LINK_LOST,
            LinkState.FAILSAFE_RTL,
        )

    async def takeoff(self, alt_m: float = 30.0) -> CommandResult:
        if not self._can_transmit_command():
            return CommandResult(
                accepted=False,
                command="takeoff",
                detail="Cannot transmit command while radio link is lost/blacked out",
                link_state=self._fsm.state,
            )
        await self._adapter.takeoff(alt_m=alt_m)
        return CommandResult(
            accepted=True,
            command="takeoff",
            detail=f"Armed and climbing to {alt_m:.1f}m AGL",
            link_state=self._fsm.state,
        )

    async def start_mission(self, waypoints: list[MissionWaypoint]) -> CommandResult:
        if not self._can_transmit_command():
            return CommandResult(
                accepted=False,
                command="mission",
                detail="Cannot upload mission while radio link is lost/blacked out",
                link_state=self._fsm.state,
            )
        mission_id = await self._repo.save_mission(self._uav_id, waypoints)
        self._active_waypoints = list(waypoints)
        await self._adapter.upload_and_start_mission(waypoints)
        return CommandResult(
            accepted=True,
            command="mission",
            detail=f"Uploaded {len(waypoints)} waypoints (mission_id={mission_id[:8]})",
            link_state=self._fsm.state,
        )

    async def return_to_launch(self) -> CommandResult:
        if not self._can_transmit_command():
            return CommandResult(
                accepted=False,
                command="rtl",
                detail="Link is blacked out; onboard UAV GCS failsafe will trigger autonomous RTL",
                link_state=self._fsm.state,
            )
        await self._adapter.return_to_launch()
        return CommandResult(
            accepted=True,
            command="rtl",
            detail="Return-to-Launch (RTL) command sent to UAV",
            link_state=self._fsm.state,
        )

    def apply_fault_profile(self, profile: FaultProfile) -> FaultProfile:
        return self._ew.set_profile(profile)

    def trigger_blackout(self, duration_s: float) -> FaultProfile:
        return self._ew.trigger_blackout(duration_s=duration_s)

    def clear_faults(self) -> FaultProfile:
        return self._ew.clear()

    def get_snapshot(self, now: datetime | None = None) -> C2Snapshot:
        ts = now or datetime.now(UTC)
        dr: DeadReckoningPoint | None = None
        if self._last_telemetry is not None and self._fsm.state in (
            LinkState.LINK_LOST,
            LinkState.FAILSAFE_RTL,
        ):
            dr = LinkStateMachine.predict_dead_reckoning(self._last_telemetry, ts)

        hb_age = self._fsm.heartbeat_age_s(ts)
        return C2Snapshot(
            uav_id=self._uav_id,
            adapter_mode=self._adapter.adapter_name,
            link_state=self._fsm.state,
            heartbeat_age_s=round(hb_age, 2) if hb_age is not None else None,
            rolling_loss_pct=self.rolling_loss_pct(),
            last_rtt_ms=self._last_rtt_ms,
            edge_buffer_depth=len(self._edge_buffer),
            total_replayed_frames=self._total_replayed_frames,
            total_dropped_frames=self._total_dropped_frames,
            active_fault_profile=self._ew.current_profile(ts),
            last_telemetry=self._last_telemetry,
            dead_reckoning=dr,
            active_waypoints=self._active_waypoints,
        )
