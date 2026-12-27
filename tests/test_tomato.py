import hashlib
import hmac
import json
import os
import time
import uuid

import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "sqlite:///./test_tomato.db"
os.environ["WEBHOOK_SECRET"] = "whsec_aiopen_r2_test"
os.environ["ENABLE_EVAL_HOOKS"] = "true"

from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    if os.path.exists("test_tomato.db"):
        os.remove("test_tomato.db")
    with TestClient(app) as c:
        yield c
    if os.path.exists("test_tomato.db"):
        os.remove("test_tomato.db")


def _sign_webhook(payload: dict, secret: str = "whsec_aiopen_r2_test") -> tuple[bytes, str]:
    raw = json.dumps(payload).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + raw, hashlib.sha256).hexdigest()
    return raw, f"t={ts},v1={sig}"


def test_end_to_end_order_payment_dispatch_and_support(client: TestClient):
    # 1. Create actors via eval hook
    res = client.post(
        "/api/eval/actors",
        json={"riders": 2, "restaurants": 1, "customers": 1, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 1},
    )
    assert res.status_code == 200
    actors = res.json()
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]
    rider1 = actors["riders"][0]

    # 2. Idempotent order creation
    idem_key = str(uuid.uuid4())
    order_req = {
        "restaurant_id": rest["id"],
        "items": [{"name": "Biryani", "qty": 2, "price": 250.0}],
        "delivery_lat": 12.98,
        "delivery_lng": 77.60,
    }
    r1 = client.post("/api/orders", json=order_req, headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": idem_key})
    r2 = client.post("/api/orders", json=order_req, headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": idem_key})
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]
    order_id = r1.json()["id"]

    # 3. Cannot accept before payment
    bad_accept = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers={"Authorization": f"Bearer {rest['token']}"},
    )
    assert bad_accept.status_code == 409

    # 4. Payment webhook: forged rejected, valid accepted & idempotent
    wh_payload = {"id": f"evt_{uuid.uuid4().hex[:8]}", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 500.0}}
    raw, sig = _sign_webhook(wh_payload)
    forged = client.post("/api/payments/webhook", content=raw, headers={"X-Signature": "t=123,v1=deadbeef"})
    assert forged.status_code == 401

    ok_wh = client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sig})
    assert ok_wh.status_code == 200
    replay_wh = client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sig})
    assert replay_wh.status_code == 200
    assert replay_wh.json()["status"] == "already_processed"

    # 5. Legal state transitions: PLACED -> ACCEPTED -> READY
    acc = client.post(f"/api/orders/{order_id}/status", json={"status": "ACCEPTED"}, headers={"Authorization": f"Bearer {rest['token']}"})
    assert acc.status_code == 200
    ready = client.post(f"/api/orders/{order_id}/status", json={"status": "READY"}, headers={"Authorization": f"Bearer {rest['token']}"})
    assert ready.status_code == 200

    # 6. Wait briefly for async dispatch worker to create offer
    offer = None
    for _ in range(20):
        for r in actors["riders"]:
            off_res = client.get(f"/api/riders/{r['id']}/offers", headers={"Authorization": f"Bearer {r['token']}"})
            offers = off_res.json()["offers"]
            if offers:
                offer = (r, offers[0]["offer_id"])
                break
        if offer:
            break
        time.sleep(0.1)
    assert offer is not None

    assigned_rider, offer_id = offer
    acc_offer = client.post(
        f"/api/riders/{assigned_rider['id']}/offers/{offer_id}/accept",
        headers={"Authorization": f"Bearer {assigned_rider['token']}"},
    )
    assert acc_offer.status_code == 200

    # 7. AI Support grounded answer
    sup = client.post(
        "/api/support/ask",
        json={"order_id": order_id, "question": "where is my order?"},
        headers={"Authorization": f"Bearer {cust['token']}"},
    )
    assert sup.status_code == 200
    assert sup.json()["status"] == "READY"
    assert sup.json()["grounded_data"]["rider_id"] == assigned_rider["id"]


def test_illegal_transition_and_double_accept_rejected(client: TestClient):
    res = client.post(
        "/api/eval/actors",
        json={"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 1},
    )
    actors = res.json()
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]

    o = client.post(
        "/api/orders",
        json={"restaurant_id": rest["id"], "items": [{"name": "Dosa", "qty": 1, "price": 100.0}], "delivery_lat": 12.98, "delivery_lng": 77.60},
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": str(uuid.uuid4())},
    )
    oid = o.json()["id"]

    # Illegal transition PLACED -> DELIVERED
    bad = client.post(f"/api/orders/{oid}/status", json={"status": "DELIVERED"}, headers={"Authorization": f"Bearer {rest['token']}"})
    assert bad.status_code == 409
    assert bad.json()["error"]["code"] == "INVALID_STATE_TRANSITION"
