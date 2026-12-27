# Architecture — Tomato Live

## System Diagram

```
[ Clients / Riders / Restaurants ]
               │
               ▼
[ Token Bucket Rate Limiter (O(1)) ]
               │
               ▼
[ FastAPI App (JWT Auth + Validation) ]
   ├──► POST /api/orders (Idempotency-Key) ──► [ SQLite WAL (ACID) ]
   ├──► POST /api/orders/{id}/status (READY) ─► [ Async Dispatch Queue ] ──► [ Background Worker ]
   ├──► POST /api/riders/{id}/location ───────► [ In-Memory Geo Store (60s TTL) ]
   └──► GET  /api/orders/{id}/track ──────────► [ SSE Pub/Sub Broadcaster ]
```

## Key Design Decisions & Trade-offs

1. **Zero Double-Assignment (Atomic CAS)**:
   - `POST /api/riders/{id}/offers/{offerId}/accept` runs inside `BEGIN IMMEDIATE` SQLite transaction.
   - Executes `UPDATE orders SET rider_id = ? WHERE id = ? AND rider_id IS NULL AND status = 'READY'`.
   - If `rowcount == 0`, the offer is marked `SUPERSEDED` and `409 Conflict` is returned.
2. **Late Accept After 30s Timeout**:
   - Every offer has `expires_at = created_at + 30s`.
   - If a rider accepts after `expires_at`, the offer is marked `EXPIRED` and rejected with `409 OFFER_EXPIRED`.
3. **High-Frequency Location Writes**:
   - Rider pings (every 5s) write to an O(1) in-memory dictionary (`app/geo.py`) instead of hitting disk on every ping, avoiding write amplification.
4. **SSE over WebSockets**:
   - Order tracking is unidirectional (server → customer), so SSE works over standard HTTP with automatic browser reconnection.
