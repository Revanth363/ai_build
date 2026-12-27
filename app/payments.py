import hashlib
import hmac
import json
import time

from fastapi import APIRouter, Header, Request

from app.config import settings
from app.db import transaction
from app.errors import AppError

router = APIRouter(prefix="/api/payments", tags=["Payments"])


def _verify_signature(raw_body: bytes, signature_header: str | None) -> None:
    if not signature_header:
        raise AppError("INVALID_SIGNATURE", "Missing X-Signature header", status_code=401)

    parts = {}
    for item in signature_header.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            parts[k.strip()] = v.strip()

    timestamp = parts.get("t")
    v1 = parts.get("v1")
    if not timestamp or not v1:
        raise AppError("INVALID_SIGNATURE", "Malformed X-Signature header", status_code=401)

    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    expected = hmac.new(
        settings.webhook_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected, v1):
        raise AppError("INVALID_SIGNATURE", "Webhook signature verification failed", status_code=401)


@router.post("/webhook")
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
):
    raw_body = await request.body()
    _verify_signature(raw_body, x_signature)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError:
        raise AppError("INVALID_PAYLOAD", "Invalid JSON payload", status_code=400)

    event_id = payload.get("id")
    event_type = payload.get("type")
    data = payload.get("data") or {}
    order_id = data.get("order_id")

    if not event_id or not event_type or not order_id:
        raise AppError("INVALID_PAYLOAD", "Missing id, type, or data.order_id", status_code=400)

    now = time.time()
    with transaction() as tx:
        already = tx.execute(
            "SELECT event_id FROM processed_webhooks WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if already:
            return {"status": "already_processed", "event_id": event_id}

        order = tx.execute("SELECT id, payment_status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not order:
            raise AppError("ORDER_NOT_FOUND", "Order not found for payment webhook", status_code=404)

        if event_type == "payment.succeeded":
            tx.execute(
                "UPDATE orders SET payment_status = 'PAID', updated_at = ? WHERE id = ?",
                (now, order_id),
            )

        tx.execute(
            "INSERT INTO processed_webhooks (event_id, order_id, processed_at) VALUES (?, ?, ?)",
            (event_id, order_id, now),
        )

    return {"status": "processed", "event_id": event_id, "order_id": order_id}
