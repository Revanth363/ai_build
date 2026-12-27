# Tomato Live — Order Dispatch & Live Tracking Backend

This project uses **idempotency keys, atomic Compare-And-Swap (CAS) database updates, an async background `asyncio.Queue`, Redis geospatial indexing with a 60s TTL, and Server-Sent Events (SSE)** so no order is ever duplicated or double-assigned and customers see their rider move live.

---

## Problem Statement

**Overview**
Tomato does 50,000 orders a day in one city. When food is ready, the nearest free rider must be assigned within seconds. No order may go to two riders, no rider may take more than they can carry, and customers must see the rider move live with an ETA. Build the backend. A frontend is optional; the API is what we test.

**Architecture expected**
Order API, an async dispatch worker driven by a queue (never inside the HTTP request), rider location ingestion (pings every 5 seconds), and a realtime gateway (WebSocket or SSE) for tracking. One deployable with clear modules is fine.

---

## Core Functionalities

- **Auth & Roles (JWT RBAC)**: Separate access for `customer`, `restaurant`, `rider`, and `admin`, with Pydantic input validation and a single consistent `{ "error": { "code", "message", "details" } }` format.
- **Idempotent Order Creation & State Machine**: `POST /api/orders` requires an `Idempotency-Key` header so network retries never create duplicate orders. Orders follow `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED` (with cancellation rules), and illegal transitions are rejected with `409 Conflict`.
- **Fast & Safe Rider Assignment**:
  - When a restaurant marks an order `READY`, the HTTP endpoint pushes the `order_id` onto an **async `asyncio.Queue`** and returns immediately.
  - A background dispatch worker picks it up, queries **Upstash Redis (`GEORADIUS`)** for the nearest online riders (anyone silent for >60 seconds automatically expires via `SETEX` TTL), and creates a **30-second offer**.
  - When a rider accepts (`POST /api/riders/:id/offers/:offerId/accept`), we run an **Atomic Compare-And-Swap (CAS)** inside a database transaction: `UPDATE orders SET rider_id = ? WHERE id = ? AND rider_id IS NULL AND status = 'READY'`. Only one rider can ever win the order, expired offers are rejected (`409 OFFER_EXPIRED`), and rider capacity (`active_orders < capacity`) is strictly enforced.
- **Live Tracking & ETA (SSE)**: `GET /api/orders/:id/track` streams real-time status changes, rider coordinates, and recalculated Haversine ETA over Server-Sent Events (`text/event-stream`).
- **Signed Payment Webhooks**: `POST /api/payments/webhook` verifies `X-Signature` (`HMAC-SHA256` with `whsec_aiopen_r2_test`), deduplicates by `event_id` in `processed_webhooks`, and only allows `ACCEPTED` after payment succeeds.
- **Grounded AI Support**: `POST /api/support/ask` reads real order and rider state to answer *"where is my order?"* and *"why is it late?"* and classifies delay reasons for ops (`NO_RIDER_AVAILABLE`, `RESTAURANT_PREP_DELAY`, `RIDER_OFFLINE`, `ON_TRACK`, etc.).
- **Bonus Features**:
  - **Route Batching**: Prioritizes riders who already have 1 active order if the new restaurant is within 1.5 km.
  - **Surge-Aware Assignment**: Expands dispatch radius from 10 km to 20 km when `ready_orders / available_riders > 1.5`.
  - **Token Bucket Rate Limiter**: O(1) per-IP rate limiting returning `429 Too Many Requests`.

---

## Tech Stack Used

- **API & Async Runtime**: Python 3.11 + **FastAPI** + Uvicorn (OpenAPI/Swagger UI at `/docs`)
- **Primary Database**: **Neon PostgreSQL** (ACID transactions, Atomic CAS, idempotency keys, webhook deduplication; SQLite WAL fallback for local unit tests)
- **Geospatial Cache**: **Upstash Redis** (`GEOADD`, `GEORADIUS`, and `SETEX` with 60s TTL for rider online status; in-memory fallback if `REDIS_URL` is unset)
- **Metrics**: **Prometheus** (`prometheus-client` exposing `/metrics`)

### Database Schemas (`app/db.py`)
1. **`users`**: `id` (PK), `role` (`customer | restaurant | rider | admin`), `name`, `lat`, `lng`, `capacity`, `active_orders`, `created_at`
2. **`orders`**: `id` (PK), `customer_id`, `restaurant_id`, `rider_id`, `status`, `total`, `items_json`, `delivery_lat`, `delivery_lng`, `restaurant_lat`, `restaurant_lng`, `payment_status`, `delay_reason`, `created_at`, `updated_at`
3. **`idempotency_keys`**: `key` (PK), `user_id`, `response_status`, `response_body`, `created_at`
4. **`dispatch_offers`**: `id` (PK), `order_id`, `rider_id`, `status` (`PENDING | ACCEPTED | REJECTED | EXPIRED | SUPERSEDED`), `expires_at`, `created_at` (indexed on `(rider_id, status)` and `(order_id, status)`)
5. **`processed_webhooks`**: `event_id` (PK), `order_id`, `processed_at`

---

## Results and Metrics We Got

- **Integration Tests (`pytest -v`)**: `2 passed` (covers idempotent order creation, forged/replayed webhook rejection, legal/illegal state transitions, async dispatch offer + accept, and grounded AI support).
- **100-Order / 100-Rider Stress Test**:
  - **Total time**: `3.28s` for 100 orders + 100 payment webhooks + 100 `ACCEPTED → READY` transitions + async dispatch + rider accepts.
  - **Double-assignments**: `0`.
- **Live Observability**: Real-time counters and dispatch latency histograms exposed at `GET /metrics`.

---

## How We Tested and the Stress Test

1. **Automated Integration Tests**:
   ```bash
   pytest -v
   ```
2. **High-Concurrency Stress Test**:
   - Spun up 100 riders, 10 restaurants, and 50 customers via `POST /api/eval/actors`.
   - Created 100 orders with unique `Idempotency-Key` headers, signed 100 payment webhooks, transitioned all orders to `READY`, and had riders race to accept offers.
   - Verified **0 double-assignments** and strict capacity enforcement.
3. **200-Order / 100-Moving-Rider Simulator**:
   ```bash
   python scripts/simulator.py
   ```

---

## How to Start the Server

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .\.venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # Fill in DATABASE_URL, REDIS_URL, JWT_SECRET
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Once running, open **`http://localhost:8000/docs`** for Swagger UI or **`http://localhost:8000/metrics`** for Prometheus metrics.
