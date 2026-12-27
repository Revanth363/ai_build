import asyncio
import json
import time
import uuid

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.auth import Actor, get_current_actor, require_roles
from app.db import get_connection, transaction
from app.dispatch import enqueue_order_for_dispatch
from app.errors import AppError
from app.geo import estimate_eta_minutes, get_rider_location
from app.realtime import broadcaster

router = APIRouter(prefix="/api/orders", tags=["Orders"])

LEGAL_TRANSITIONS: dict[str, set[str]] = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}


class OrderItem(BaseModel):
    name: str
    qty: int = Field(ge=1)
    price: float = Field(gt=0)


class CreateOrderRequest(BaseModel):
    restaurant_id: str
    items: list[OrderItem] = Field(min_length=1)
    delivery_lat: float = Field(ge=-90, le=90)
    delivery_lng: float = Field(ge=-180, le=180)


class UpdateStatusRequest(BaseModel):
    status: str
    delay_reason: str | None = None


def _serialize_order(row) -> dict:
    eta_minutes = None
    rider_loc = get_rider_location(row["rider_id"]) if row["rider_id"] else None
    if rider_loc:
        eta_minutes = estimate_eta_minutes(
            rider_loc.lat, rider_loc.lng, row["delivery_lat"], row["delivery_lng"]
        )
    elif row["status"] in ("PLACED", "ACCEPTED", "READY"):
        eta_minutes = estimate_eta_minutes(
            row["restaurant_lat"], row["restaurant_lng"], row["delivery_lat"], row["delivery_lng"]
        ) + 10

    return {
        "id": row["id"],
        "customer_id": row["customer_id"],
        "restaurant_id": row["restaurant_id"],
        "rider_id": row["rider_id"],
        "status": row["status"],
        "total": row["total"],
        "payment_status": row["payment_status"],
        "items": json.loads(row["items_json"]),
        "delivery_lat": row["delivery_lat"],
        "delivery_lng": row["delivery_lng"],
        "eta_minutes": eta_minutes,
        "delay_reason": row["delay_reason"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@router.post("", status_code=201)
async def create_order(
    body: CreateOrderRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: Actor = Depends(require_roles("customer", "admin")),
):
    if not idempotency_key:
        raise AppError("MISSING_IDEMPOTENCY_KEY", "Idempotency-Key header is required", status_code=400)

    conn = get_connection()
    existing = conn.execute(
        "SELECT response_status, response_body FROM idempotency_keys WHERE key = ? AND user_id = ?",
        (idempotency_key, actor.id),
    ).fetchone()
    if existing:
        return JSONResponse(
            status_code=existing["response_status"],
            content=json.loads(existing["response_body"]),
        )

    restaurant = conn.execute(
        "SELECT id, lat, lng FROM users WHERE id = ? AND role = 'restaurant'",
        (body.restaurant_id,),
    ).fetchone()
    if not restaurant:
        raise AppError("RESTAURANT_NOT_FOUND", "Restaurant not found", status_code=404)

    total = round(sum(item.qty * item.price for item in body.items), 2)
    order_id = f"ord_{uuid.uuid4().hex[:12]}"
    now = time.time()
    items_json = json.dumps([item.model_dump() for item in body.items])

    with transaction() as tx:
        tx.execute(
            """
            INSERT INTO orders (
                id, customer_id, restaurant_id, rider_id, status, total, items_json,
                delivery_lat, delivery_lng, restaurant_lat, restaurant_lng,
                payment_status, created_at, updated_at
            ) VALUES (?, ?, ?, NULL, 'PLACED', ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (
                order_id,
                actor.id,
                body.restaurant_id,
                total,
                items_json,
                body.delivery_lat,
                body.delivery_lng,
                restaurant["lat"] or 12.9716,
                restaurant["lng"] or 77.5946,
                now,
                now,
            ),
        )
        row = tx.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        payload = _serialize_order(row)
        tx.execute(
            """
            INSERT INTO idempotency_keys (key, user_id, response_status, response_body, created_at)
            VALUES (?, ?, 201, ?, ?)
            """,
            (idempotency_key, actor.id, json.dumps(payload), now),
        )

    return JSONResponse(status_code=201, content=payload)


@router.post("/{order_id}/status")
async def update_order_status(
    order_id: str,
    body: UpdateStatusRequest,
    actor: Actor = Depends(get_current_actor),
):
    target_status = body.status.upper()
    now = time.time()

    with transaction() as tx:
        order = tx.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not order:
            raise AppError("ORDER_NOT_FOUND", "Order not found", status_code=404)

        current_status = order["status"]
        if target_status not in LEGAL_TRANSITIONS.get(current_status, set()):
            raise AppError(
                "INVALID_STATE_TRANSITION",
                f"Cannot transition order from {current_status} to {target_status}",
                status_code=409,
                details={"current_status": current_status, "target_status": target_status},
            )

        if target_status == "ACCEPTED" and order["payment_status"] != "PAID":
            raise AppError(
                "PAYMENT_REQUIRED",
                "Order cannot be accepted before payment succeeds",
                status_code=409,
            )

        tx.execute(
            "UPDATE orders SET status = ?, delay_reason = COALESCE(?, delay_reason), updated_at = ? WHERE id = ?",
            (target_status, body.delay_reason, now, order_id),
        )

        # Free rider capacity on terminal states
        if target_status in ("DELIVERED", "CANCELLED") and order["rider_id"]:
            tx.execute(
                "UPDATE users SET active_orders = MAX(0, active_orders - 1) WHERE id = ?",
                (order["rider_id"],),
            )

        updated = tx.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        payload = _serialize_order(updated)

    if target_status == "READY":
        await enqueue_order_for_dispatch(order_id)

    await broadcaster.publish(order_id, "status_update", payload)
    return payload


@router.get("/{order_id}")
async def get_order(order_id: str, actor: Actor = Depends(get_current_actor)):
    conn = get_connection()
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        raise AppError("ORDER_NOT_FOUND", "Order not found", status_code=404)
    return _serialize_order(order)


@router.get("/{order_id}/track")
async def track_order(order_id: str, actor: Actor = Depends(get_current_actor)):
    conn = get_connection()
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        raise AppError("ORDER_NOT_FOUND", "Order not found", status_code=404)

    async def event_stream():
        queue = broadcaster.subscribe(order_id)
        try:
            initial = json.dumps({"event": "snapshot", "data": _serialize_order(order)})
            yield f"data: {initial}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            broadcaster.unsubscribe(order_id, queue)

    return StreamingResponse(event_stream(), media_type="text/event-stream")
