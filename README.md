# c2

A containerized Command & Control (C2) prototype that ingests 2 Hz telemetry from a 5-vehicle heterogeneous swarm over an unreliable link, detects dropped communications, guards against out-of-order packets, and queues operator commands across link outages.

# Architecture
Three Dockerized services connected over an internal Compose network:

Telemetry Simulator (simulator/sim.py — Python + httpx): Simulates 3 fixed-wing scouts (SCOUT-1..3) and 2 quadcopter relays (RELAY-1..2) streaming JSON telemetry at 2 Hz via POST /telemetry. Injects random 10–15s link drops every 20–30s and replays 4 buffered stale packets immediately after reconnect.

C2 Backend (backend/main.py — Python + FastAPI): Stores live fleet state and command history in memory behind an asyncio.Lock. A background lifespan watcher checks for silent vehicles every 0.5s and broadcasts sorted full-state snapshots over /ws/ui.

Operator UI (frontend/index.html — Nginx + Vanilla HTML/JS): Subscribes to /ws/ui for live fleet telemetry and command history, highlights LOST_LINK vehicles in red with a ticking Age (s) counter, and dispatches RTB, LOITER, and RESUME commands via POST /vehicles/{id}/command.

# Failure States & Edge Cases
Dropped Links (LOST_LINK): Detected by a background watcher using time.monotonic() (immune to NTP wall-clock jumps). Any vehicle silent for > 3.0s transitions from LIVE to LOST_LINK.

Out-of-Order / Stale Packets: Incoming packets with seq_num <= current_seq_num are rejected so delayed packets replayed on reconnect cannot overwrite live state. Rejected packets are tracked via rejected_stale_count.

Commands During Outages: Commands sent to a LOST_LINK vehicle are queued as PENDING instead of failing. Once the vehicle recovers (LIVE), queued commands are automatically flushed to ACKED in FIFO order.

Service Restarts: The simulator catches failed POSTs and resumes automatically when the backend returns; the UI surfaces WS: DISCONNECTED and auto-reconnects every 2 seconds without a manual refresh.

# Trade-offs & Production Improvements
In-Memory State vs. External Store: In-memory dicts with asyncio.Lock maximize speed for a single-node prototype, but state is lost on restart and cannot scale across multiple workers. Next: Move live state to Redis, historical telemetry to TimescaleDB/Postgres, and fan out WebSockets via Redis Pub/Sub.

HTTP POST vs. Streaming Ingestion: HTTP POST is simple and easy to debug at 10 req/sec. Next: Switch to gRPC or WebSockets and decouple WebSocket broadcasts from per-packet ingestion (fixed 2–5 Hz cadence) to support 500+ vehicles.

Mid-Flight Reboots: If a vehicle (or simulator container) restarts and resets seq_num to 1, the sequence guard rejects post-reboot packets. Next: Pair seq_num with a per-boot boot_id UUID.

Command Safety & ACKs: Queued commands currently have no expiration and mark ACKED upon backend flush. Next: Add a command TTL (EXPIRED state), an RTB confirmation prompt, and two-step DISPATCHED -> ACKED verification from vehicle telemetry.

Frontend Rendering: Full-table innerHTML re-renders keep the UI stateless for 5 vehicles. Next: Move to React for incremental DOM updates, XSS-safe rendering, Nginx reverse-proxying, and a Leaflet map view.

## Quick Start

```bash
docker compose up --build

