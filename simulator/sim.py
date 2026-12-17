import os
import random
import time
from datetime import datetime, timezone

import httpx

BACKEND_URL = os.getenv("BACKEND_URL", "http://backend:8000")
TICK_SEC = 0.5  # 2 Hz

FLEET = [
    {"id": "SCOUT-1", "type": "FIXED_WING", "lat": 33.7701, "lon": -118.1937},
    {"id": "SCOUT-2", "type": "FIXED_WING", "lat": 33.7750, "lon": -118.1890},
    {"id": "SCOUT-3", "type": "FIXED_WING", "lat": 33.7650, "lon": -118.2000},
    {"id": "RELAY-1", "type": "QUADCOPTER", "lat": 33.7720, "lon": -118.1950},
    {"id": "RELAY-2", "type": "QUADCOPTER", "lat": 33.7680, "lon": -118.1910},
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def main():
    print(f"[SIM] Starting 5-vehicle swarm at 2 Hz -> {BACKEND_URL}")
    client = httpx.Client(timeout=2.0)

    # Per-vehicle simulation state
    state = {}
    for v in FLEET:
        state[v["id"]] = {
            "vehicle_id": v["id"],
            "vehicle_type": v["type"],
            "lat": v["lat"],
            "lon": v["lon"],
            "battery_pct": random.uniform(85.0, 98.0),
            "seq_num": 0,
            "drop_until": 0.0,
            "delayed_buffer": [],
        }

    # Schedule first chaos drop 12 seconds after startup so you can observe it quickly
    next_chaos_at = time.monotonic() + 12.0

    while True:
        loop_start = time.monotonic()
        now = loop_start

        # Trigger a random link drop every 20-30 seconds
        if now >= next_chaos_at:
            victim_id = random.choice(list(state.keys()))
            drop_duration = random.uniform(10.0, 15.0)
            state[victim_id]["drop_until"] = now + drop_duration
            state[victim_id]["delayed_buffer"] = []
            next_chaos_at = now + random.uniform(20.0, 30.0)
            print(f"[SIM] CHAOS: Dropping {victim_id} for {drop_duration:.1f}s")

        for vid, v in state.items():
            # Advance vehicle physics slightly each tick
            v["seq_num"] += 1
            v["lat"] = round(v["lat"] + random.uniform(-0.0003, 0.0003), 6)
            v["lon"] = round(v["lon"] + random.uniform(-0.0003, 0.0003), 6)
            v["battery_pct"] = round(max(5.0, v["battery_pct"] - 0.02), 2)

            packet = {
                "vehicle_id": v["vehicle_id"],
                "vehicle_type": v["vehicle_type"],
                "lat": v["lat"],
                "lon": v["lon"],
                "battery_pct": v["battery_pct"],
                "seq_num": v["seq_num"],
                "timestamp": utc_now_iso(),
            }

            # If link is currently dropped, stash a few packets to replay out-of-order later
            if now < v["drop_until"]:
                if len(v["delayed_buffer"]) < 4:
                    v["delayed_buffer"].append(packet)
                continue

            # Send the fresh live packet first
            try:
                client.post(f"{BACKEND_URL}/telemetry", json=packet)
            except Exception as e:
                print(f"[SIM] POST error for {vid}: {e}")

            # If we just recovered from a drop, burst the old buffered packets right after
            if v["delayed_buffer"]:
                print(f"[SIM] RECONNECT: Sending {len(v['delayed_buffer'])} stale packets for {vid}")
                for stale_pkt in v["delayed_buffer"]:
                    try:
                        client.post(f"{BACKEND_URL}/telemetry", json=stale_pkt)
                    except Exception:
                        pass
                v["delayed_buffer"] = []

        # Maintain ~2 Hz cadence
        elapsed = time.monotonic() - loop_start
        time.sleep(max(0.0, TICK_SEC - elapsed))


if __name__ == "__main__":
    main()