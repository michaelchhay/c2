import asyncio
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# --- Configuration ---
LINK_TIMEOUT_SEC = 3.0
WATCHER_INTERVAL_SEC = 0.5

# --- Schemas ---
class TelemetryPacket(BaseModel):
    vehicle_id: str
    vehicle_type: Literal["FIXED_WING", "QUADCOPTER"]
    lat: float
    lon: float
    battery_pct: float
    seq_num: int
    timestamp: str


class CommandRequest(BaseModel):
    command: Literal["RTB", "LOITER", "RESUME"]


# --- In-Memory State (Protected by asyncio.Lock) ---
state_lock = asyncio.Lock()
vehicles: dict[str, dict] = {}
commands: list[dict] = []
ui_clients: set[WebSocket] = set()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_snapshot() -> dict:
    """Build a JSON-serializable snapshot of fleet state + recent commands."""
    now_mono = time.monotonic()
    fleet = []
    for v in vehicles.values():
        fleet.append({
            "vehicle_id": v["vehicle_id"],
            "vehicle_type": v["vehicle_type"],
            "lat": v["lat"],
            "lon": v["lon"],
            "battery_pct": v["battery_pct"],
            "seq_num": v["seq_num"],
            "timestamp": v["timestamp"],
            "status": v["status"],
            "seconds_since_update": round(now_mono - v["last_seen_mono"], 2),
            "rejected_stale_count": v["rejected_stale_count"],
        })
    # Sort consistently by vehicle_id so UI rows don't jump around
    fleet.sort(key=lambda x: x["vehicle_id"])
    return {
        "vehicles": fleet,
        "commands": commands[-25:],  # Keep UI payload bounded
    }


async def broadcast_state():
    """Push latest snapshot to all connected UI WebSocket clients."""
    if not ui_clients:
        return
    payload = build_snapshot()
    dead_clients = []
    for ws in list(ui_clients):
        try:
            await ws.send_json(payload)
        except Exception:
            dead_clients.append(ws)
    for ws in dead_clients:
        ui_clients.discard(ws)


async def link_timeout_watcher():
    """Background loop: marks vehicles LOST_LINK if silent > LINK_TIMEOUT_SEC."""
    while True:
        await asyncio.sleep(WATCHER_INTERVAL_SEC)
        changed = False
        now_mono = time.monotonic()

        async with state_lock:
            for v in vehicles.values():
                if v["status"] == "LIVE" and (now_mono - v["last_seen_mono"]) > LINK_TIMEOUT_SEC:
                    v["status"] = "LOST_LINK"
                    changed = True
                    print(f"[BACKEND] {v['vehicle_id']} -> LOST_LINK (timeout > {LINK_TIMEOUT_SEC}s)")

        # Always broadcast periodically so "seconds_since_update" ticks live in the UI
        if changed or ui_clients:
            await broadcast_state()


@asynccontextmanager
async def lifespan(app: FastAPI):
    watcher_task = asyncio.create_task(link_timeout_watcher())
    print("[BACKEND] Link timeout watcher started.")
    try:
        yield
    finally:
        watcher_task.cancel()
        try:
            await watcher_task
        except asyncio.CancelledError:
            pass
        print("[BACKEND] Link timeout watcher stopped.")


app = FastAPI(title="Swarm C2 Hub", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/telemetry")
async def ingest_telemetry(pkt: TelemetryPacket):
    async with state_lock:
        existing = vehicles.get(pkt.vehicle_id)

        # Out-of-order guard: reject stale/duplicate sequence numbers
        if existing is not None and pkt.seq_num <= existing["seq_num"]:
            existing["rejected_stale_count"] += 1
            print(
                f"[BACKEND] IGNORED STALE packet for {pkt.vehicle_id}: "
                f"got seq={pkt.seq_num}, current seq={existing['seq_num']}"
            )
            return {"status": "ignored_stale", "current_seq": existing["seq_num"]}

        was_lost = existing is not None and existing["status"] == "LOST_LINK"
        rejected_count = existing["rejected_stale_count"] if existing else 0

        vehicles[pkt.vehicle_id] = {
            "vehicle_id": pkt.vehicle_id,
            "vehicle_type": pkt.vehicle_type,
            "lat": pkt.lat,
            "lon": pkt.lon,
            "battery_pct": pkt.battery_pct,
            "seq_num": pkt.seq_num,
            "timestamp": pkt.timestamp,
            "status": "LIVE",
            "last_seen_mono": time.monotonic(),
            "rejected_stale_count": rejected_count,
        }

        # If link recovered, flush any PENDING commands in FIFO order
        if was_lost:
            print(f"[BACKEND] {pkt.vehicle_id} -> RECOVERED (LIVE)")
            for cmd in commands:
                if cmd["vehicle_id"] == pkt.vehicle_id and cmd["status"] == "PENDING":
                    cmd["status"] = "ACKED"
                    cmd["acked_at"] = utc_now_iso()
                    print(f"[BACKEND] FLUSHED queued command {cmd['command']} for {pkt.vehicle_id}")

    await broadcast_state()
    return {"status": "accepted"}


@app.post("/vehicles/{vehicle_id}/command")
async def send_command(vehicle_id: str, req: CommandRequest):
    async with state_lock:
        v = vehicles.get(vehicle_id)
        if v is None:
            raise HTTPException(status_code=404, detail=f"Vehicle {vehicle_id} not found")

        is_live = v["status"] == "LIVE"
        cmd_record = {
            "id": str(uuid.uuid4())[:8],
            "vehicle_id": vehicle_id,
            "command": req.command,
            "status": "ACKED" if is_live else "PENDING",
            "created_at": utc_now_iso(),
            "acked_at": utc_now_iso() if is_live else None,
        }
        commands.append(cmd_record)
        print(f"[BACKEND] Command {req.command} -> {vehicle_id} [{cmd_record['status']}]")

    await broadcast_state()
    return cmd_record


@app.get("/vehicles")
async def get_vehicles():
    async with state_lock:
        return build_snapshot()


@app.websocket("/ws/ui")
async def ws_ui(websocket: WebSocket):
    await websocket.accept()
    ui_clients.add(websocket)
    try:
        async with state_lock:
            await websocket.send_json(build_snapshot())
        while True:
            # Keep socket open; ignore client text pings
            await websocket.receive_text()
    except WebSocketDisconnect:
        ui_clients.discard(websocket)