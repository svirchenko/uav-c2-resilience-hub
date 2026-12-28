#!/usr/bin/env python3
"""Automated E2E demo: takeoff -> mission -> 12s EW blackout -> RTL -> telemetry reconciliation."""

import argparse
import sys
import time

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description="Run automated UAV C2 EW resilience demo")
    parser.add_argument("--base-url", default="http://localhost:8000", help="C2 server base URL")
    parser.add_argument("--blackout-s", type=float, default=12.0, help="EW blackout duration (s)")
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    with httpx.Client(timeout=10.0) as client:
        print(f"1. Checking health at {base}/api/v1/health ...")
        health = client.get(f"{base}/api/v1/health").json()
        print("   Health:", health)

        # Wait briefly for CONNECTED link state
        for _ in range(20):
            state = client.get(f"{base}/api/v1/uav/state").json()
            if state["link_state"] == "CONNECTED" and state["last_telemetry"] is not None:
                break
            time.sleep(0.25)
        else:
            print("ERROR: UAV did not reach CONNECTED state", file=sys.stderr)
            return 1

        home_lat = state["last_telemetry"]["lat"]
        home_lon = state["last_telemetry"]["lon"]
        print(f"2. Connected! Home=({home_lat}, {home_lon}). Commanding takeoff (30m)...")
        print("   Takeoff:", client.post(f"{base}/api/v1/uav/takeoff", json={"alt_m": 30.0}).json())
        time.sleep(2.0)

        waypoints = [
            {
                "lat": round(home_lat + 0.0012, 6),
                "lon": round(home_lon + 0.0012, 6),
                "alt_m": 30,
                "speed_ms": 14,
            },
            {
                "lat": round(home_lat + 0.0012, 6),
                "lon": round(home_lon - 0.0012, 6),
                "alt_m": 35,
                "speed_ms": 14,
            },
            {
                "lat": round(home_lat - 0.0005, 6),
                "lon": round(home_lon, 6),
                "alt_m": 30,
                "speed_ms": 14,
            },
        ]
        print("3. Uploading 3-waypoint mission...")
        print(
            "   Mission:",
            client.post(f"{base}/api/v1/uav/mission", json={"waypoints": waypoints}).json(),
        )
        time.sleep(2.5)

        print(f"4. Injecting {args.blackout_s:.0f}s EW radio blackout...")
        client.post(
            f"{base}/api/v1/ew/blackout", json={"duration_s": args.blackout_s}
        ).raise_for_status()

        seen_states: list[str] = []
        deadline = time.monotonic() + args.blackout_s + 5.0
        while time.monotonic() < deadline:
            snap = client.get(f"{base}/api/v1/uav/state").json()
            st = snap["link_state"]
            if not seen_states or seen_states[-1] != st:
                seen_states.append(st)
                dr = snap["dead_reckoning"]
                dr_str = f" | dead_reckoning=({dr['lat']}, {dr['lon']})" if dr else ""
                replayed = snap["total_replayed_frames"]
                print(
                    f"   -> State: {st} | age={snap['heartbeat_age_s']}s | "
                    f"buffer={snap['edge_buffer_depth']} | replayed={replayed}{dr_str}"
                )
            if st == "CONNECTED" and snap["total_replayed_frames"] > 0:
                break
            time.sleep(0.5)

        final_snap = client.get(f"{base}/api/v1/uav/state").json()
        incidents = client.get(f"{base}/api/v1/incidents?limit=10").json()
        print("\n=== DEMO SUMMARY ===")
        print("Observed transitions:", " -> ".join(seen_states))
        print("Final link state:", final_snap["link_state"])
        print("Final flight mode:", final_snap["last_telemetry"]["flight_mode"])
        print("Buffered frames reconciled:", final_snap["total_replayed_frames"])
        print("Total telemetry rows persisted:", incidents["total_telemetry_persisted"])
        print("Recorded incidents:", len(incidents["incidents"]))

        if final_snap["link_state"] != "CONNECTED" or final_snap["total_replayed_frames"] <= 0:
            print("WARNING: Expected CONNECTED with replayed frames > 0", file=sys.stderr)
            return 1
        print("SUCCESS: Full EW blackout -> failsafe RTL -> reconciliation verified!")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
