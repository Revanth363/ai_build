# Tomato Live — Order Dispatch & Live Tracking Backend

High-concurrency order dispatch, geospatial rider tracking, and real-time SSE backend built with **Python + FastAPI**.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

OpenAPI docs: `http://localhost:8000/docs`

## Feature Status

- **M1 Auth & Roles**: JWT auth (`customer`, `restaurant`, `rider`, `admin`), Pydantic validation, consistent `{ "error": { "code", "message", "details" } }` format.
- **M2 Order State Machine & Idempotency**: `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED` (+ `CANCELLED`), `Idempotency-Key` header on `POST /api/orders`.
- **M3 Rider Locations**: High-frequency in-memory geospatial store with 60s offline TTL.
- **M4 Async Dispatch**: Background worker + `asyncio.Queue`, 30s offer timeout, atomic Compare-And-Swap (CAS) on `accept` preventing double-assignment and capacity overflow.
- **M5 Live Tracking**: Server-Sent Events (SSE) at `GET /api/orders/{id}/track` with live location & ETA updates.
- **M6 Payment Webhook**: `POST /api/payments/webhook` with `X-Signature` HMAC-SHA256 verification and idempotent event-ID deduplication.
- **M7 AI Support**: `POST /api/support/ask` grounded in real order/rider data with ops delay classification.
- **Bonus**: Token Bucket rate limiter middleware (`429 Too Many Requests`).

## Testing & Simulation

```bash
pytest -v
python scripts/simulator.py
```

## AI Usage Log

- Used AI assistant to scaffold FastAPI modules, design atomic CAS dispatch transactions, and generate integration tests and simulator scripts.
