import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth import Actor, require_roles
from app.db import get_connection, transaction
from app.errors import AppError
from app.geo import estimate_eta_minutes, update_rider_location
from app.realtime import broadcaster

router = APIRouter(prefix="/api/riders", tags=["Riders"])


class LocationPingRequest(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


@router.post("/{rider_id}/location")
async def post_location(
    rider_id: str,
    body: LocationPingRequest,
    actor: Actor = Depends(require_roles("rider", "admin")),
):
    if actor.role == "rider" and actor.id != rider_id:
        raise AppError("FORBIDDEN", "Riders can only update their own location", status_code=403)

    loc = update_rider_location(rider_id, body.lat, body.lng)

    conn = get_connection()
    active_orders = conn.execute(
        "SELECT id, status, delivery_lat, delivery_lng FROM orders WHERE rider_id = ? AND status IN ('READY', 'PICKED_UP')",
        (rider_id,),
    ).fetchall()

    for order in active_orders:
        eta = estimate_eta_minutes(loc.lat, loc.lng, order["delivery_lat"], order["delivery_lng"])
        await broadcaster.publish(
            order["id"],
            "location_update",
            {
                "order_id": order["id"],
                "rider_id": rider_id,
                "lat": loc.lat,
                "lng": loc.lng,
                "eta_minutes": eta,
                "status": order["status"],
                "timestamp": loc.updated_at,
            },
        )

    return {"rider_id": rider_id, "lat": loc.lat, "lng": loc.lng, "updated_at": loc.updated_at}


@router.get("/{rider_id}/offers")
async def get_offers(
    rider_id: str,
    actor: Actor = Depends(require_roles("rider", "admin")),
):
    if actor.role == "rider" and actor.id != rider_id:
        raise AppError("FORBIDDEN", "Riders can only view their own offers", status_code=403)

    now = time.time()
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT id AS offer_id, order_id
        FROM dispatch_offers
        WHERE rider_id = ? AND status = 'PENDING' AND expires_at > ?
        ORDER BY created_at ASC
        """,
        (rider_id, now),
    ).fetchall()

    return {"offers": [{"offer_id": r["offer_id"], "order_id": r["order_id"]} for r in rows]}


@router.post("/{rider_id}/offers/{offer_id}/accept")
async def accept_offer(
    rider_id: str,
    offer_id: str,
    actor: Actor = Depends(require_roles("rider", "admin")),
):
    if actor.role == "rider" and actor.id != rider_id:
        raise AppError("FORBIDDEN", "Riders can only accept their own offers", status_code=403)

    now = time.time()
    with transaction() as tx:
        offer = tx.execute(
            "SELECT * FROM dispatch_offers WHERE id = ? AND rider_id = ?",
            (offer_id, rider_id),
        ).fetchone()
        if not offer:
            raise AppError("OFFER_NOT_FOUND", "Offer not found", status_code=404)

        if offer["status"] != "PENDING":
            raise AppError(
                "OFFER_NOT_PENDING",
                f"Offer is already {offer['status']}",
                status_code=409,
            )

        if offer["expires_at"] <= now:
            tx.execute("UPDATE dispatch_offers SET status = 'EXPIRED' WHERE id = ?", (offer_id,))
            raise AppError("OFFER_EXPIRED", "Offer has expired (30s timeout)", status_code=409)

        rider = tx.execute(
            "SELECT id, capacity, active_orders FROM users WHERE id = ? AND role = 'rider'",
            (rider_id,),
        ).fetchone()
        if not rider:
            raise AppError("RIDER_NOT_FOUND", "Rider not found", status_code=404)

        if rider["active_orders"] >= rider["capacity"]:
            raise AppError("RIDER_AT_CAPACITY", "Rider has reached maximum capacity", status_code=409)

        # Atomic CAS on order: only assign if rider_id IS NULL and status == 'READY'
        cursor = tx.execute(
            "UPDATE orders SET rider_id = ?, updated_at = ? WHERE id = ? AND rider_id IS NULL AND status = 'READY'",
            (rider_id, now, offer["order_id"]),
        )
        if cursor.rowcount == 0:
            tx.execute("UPDATE dispatch_offers SET status = 'SUPERSEDED' WHERE id = ?", (offer_id,))
            raise AppError(
                "ORDER_ALREADY_ASSIGNED",
                "Order was already assigned to another rider or is no longer READY",
                status_code=409,
            )

        tx.execute("UPDATE users SET active_orders = active_orders + 1 WHERE id = ?", (rider_id,))
        tx.execute("UPDATE dispatch_offers SET status = 'ACCEPTED' WHERE id = ?", (offer_id,))
        tx.execute(
            "UPDATE dispatch_offers SET status = 'SUPERSEDED' WHERE order_id = ? AND id != ? AND status = 'PENDING'",
            (offer["order_id"], offer_id),
        )

    await broadcaster.publish(
        offer["order_id"],
        "rider_assigned",
        {"order_id": offer["order_id"], "rider_id": rider_id, "offer_id": offer_id},
    )

    return {"status": "ACCEPTED", "order_id": offer["order_id"], "rider_id": rider_id, "offer_id": offer_id}
