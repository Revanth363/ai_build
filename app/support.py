import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth import Actor, get_current_actor
from app.db import get_connection
from app.errors import AppError
from app.geo import estimate_eta_minutes, get_rider_location

router = APIRouter(prefix="/api/support", tags=["AI Support"])


class SupportAskRequest(BaseModel):
    order_id: str
    question: str


def _tool_get_order_snapshot(order_id: str) -> dict:
    """Grounded tool call: fetches real order & rider state from DB + geo store."""
    conn = get_connection()
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        raise AppError("ORDER_NOT_FOUND", "Order not found", status_code=404)

    rider_loc = get_rider_location(order["rider_id"]) if order["rider_id"] else None
    eta_minutes = None
    if rider_loc:
        eta_minutes = estimate_eta_minutes(
            rider_loc.lat, rider_loc.lng, order["delivery_lat"], order["delivery_lng"]
        )

    age_minutes = round((time.time() - order["created_at"]) / 60.0, 1)
    return {
        "order_id": order["id"],
        "status": order["status"],
        "payment_status": order["payment_status"],
        "rider_id": order["rider_id"],
        "rider_online": rider_loc is not None,
        "eta_minutes": eta_minutes,
        "age_minutes": age_minutes,
        "delay_reason": order["delay_reason"],
    }


def _classify_delay(snapshot: dict) -> str:
    if snapshot["delay_reason"]:
        return snapshot["delay_reason"]
    status = snapshot["status"]
    if status == "CANCELLED":
        return "ORDER_CANCELLED"
    if status == "DELIVERED":
        return "DELIVERED_ON_TIME"
    if status == "READY" and not snapshot["rider_id"]:
        return "NO_RIDER_AVAILABLE"
    if status in ("PLACED", "ACCEPTED") and snapshot["age_minutes"] > 15:
        return "RESTAURANT_PREP_DELAY"
    if snapshot["rider_id"] and not snapshot["rider_online"]:
        return "RIDER_OFFLINE"
    if snapshot["eta_minutes"] and snapshot["eta_minutes"] > 25:
        return "TRAFFIC_OR_DISTANCE_DELAY"
    return "ON_TRACK"


@router.post("/ask")
async def ask_support(body: SupportAskRequest, actor: Actor = Depends(get_current_actor)):
    snapshot = _tool_get_order_snapshot(body.order_id)
    delay_classification = _classify_delay(snapshot)

    status = snapshot["status"]
    eta_part = f" Estimated arrival in {snapshot['eta_minutes']} min." if snapshot["eta_minutes"] else ""
    rider_part = f" Rider {snapshot['rider_id']} is assigned." if snapshot["rider_id"] else " No rider assigned yet."

    answer = (
        f"Order {snapshot['order_id']} is currently in '{status}' status "
        f"(payment: {snapshot['payment_status']}).{rider_part}{eta_part} "
        f"Ops classification: {delay_classification}."
    )

    return {
        "order_id": snapshot["order_id"],
        "status": status,
        "delay_classification": delay_classification,
        "answer": answer,
        "grounded_data": snapshot,
    }
