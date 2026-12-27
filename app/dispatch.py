import asyncio
import time
import uuid

from app.config import settings
from app.db import get_connection, transaction
from app.geo import find_nearest_online_riders

# Async dispatch queue (decouples HTTP request from dispatch worker)
dispatch_queue: asyncio.Queue[str] = asyncio.Queue()


async def enqueue_order_for_dispatch(order_id: str) -> None:
    await dispatch_queue.put(order_id)


def _offer_next_rider(order_id: str) -> bool:
    """
    Find the nearest available online rider with capacity and create a 30s offer.
    Returns True if an offer was created, False if no rider is currently available.
    """
    now = time.time()
    with transaction() as conn:
        order = conn.execute(
            "SELECT id, status, rider_id, restaurant_lat, restaurant_lng FROM orders WHERE id = ?",
            (order_id,),
        ).fetchone()
        if not order or order["status"] != "READY" or order["rider_id"] is not None:
            return False

        # Expire any stale pending offers for this order
        conn.execute(
            "UPDATE dispatch_offers SET status = 'EXPIRED' WHERE order_id = ? AND status = 'PENDING' AND expires_at <= ?",
            (order_id, now),
        )

        # If there is already an active non-expired pending offer, do nothing
        active_offer = conn.execute(
            "SELECT id FROM dispatch_offers WHERE order_id = ? AND status = 'PENDING' AND expires_at > ?",
            (order_id, now),
        ).fetchone()
        if active_offer:
            return True

        # Exclude riders who already received an offer for this order
        tried_rows = conn.execute(
            "SELECT rider_id FROM dispatch_offers WHERE order_id = ?",
            (order_id,),
        ).fetchall()
        excluded = {r["rider_id"] for r in tried_rows}

        # Surge-aware radius: expand search radius when demand exceeds supply
        ready_count = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE status = 'READY' AND rider_id IS NULL"
        ).fetchone()[0]
        online_riders = find_nearest_online_riders(
            order["restaurant_lat"],
            order["restaurant_lng"],
            radius_km=settings.dispatch_radius_km,
            exclude_ids=excluded,
        )
        demand_ratio = ready_count / max(1, len(online_riders))
        effective_radius = settings.dispatch_radius_km * (2.0 if demand_ratio > 1.5 else 1.0)

        candidates = find_nearest_online_riders(
            order["restaurant_lat"],
            order["restaurant_lng"],
            radius_km=effective_radius,
            exclude_ids=excluded,
        )

        # Route batching: prioritize riders with 1 active order within 1.5 km of restaurant
        batched_first: list[tuple[str, float]] = []
        others: list[tuple[str, float]] = []
        for rider_id, dist in candidates:
            rider = conn.execute(
                "SELECT id, capacity, active_orders FROM users WHERE id = ? AND role = 'rider'",
                (rider_id,),
            ).fetchone()
            if not rider or rider["active_orders"] >= rider["capacity"]:
                continue
            if rider["active_orders"] == 1 and rider["capacity"] >= 2 and dist <= 1.5:
                batched_first.append((rider_id, dist))
            else:
                others.append((rider_id, dist))

        for rider_id, _dist in batched_first + others:
            offer_id = f"off_{uuid.uuid4().hex[:12]}"
            expires_at = now + settings.offer_timeout_seconds
            conn.execute(
                """
                INSERT INTO dispatch_offers (id, order_id, rider_id, status, expires_at, created_at)
                VALUES (?, ?, ?, 'PENDING', ?, ?)
                """,
                (offer_id, order_id, rider_id, expires_at, now),
            )
            return True

        return False


async def dispatch_worker_loop() -> None:
    """Background worker that consumes READY orders and manages 30s offer timeouts."""
    while True:
        try:
            try:
                order_id = await asyncio.wait_for(dispatch_queue.get(), timeout=2.0)
                _offer_next_rider(order_id)
                dispatch_queue.task_done()
            except asyncio.TimeoutError:
                pass

            # Sweep expired offers and re-offer unassigned READY orders
            now = time.time()
            conn = get_connection()
            rows = conn.execute(
                """
                SELECT DISTINCT o.id
                FROM orders o
                WHERE o.status = 'READY'
                  AND o.rider_id IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM dispatch_offers d
                      WHERE d.order_id = o.id AND d.status = 'PENDING' AND d.expires_at > ?
                  )
                """,
                (now,),
            ).fetchall()
            for row in rows:
                _offer_next_rider(row["id"])
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(1.0)
