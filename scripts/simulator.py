import asyncio
import hashlib
import hmac
import json
import random
import time
import uuid

import httpx

BASE_URL = "http://127.0.0.1:8000"
WEBHOOK_SECRET = "whsec_aiopen_r2_test"


def sign_webhook(payload: dict) -> tuple[bytes, str]:
    raw = json.dumps(payload).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(WEBHOOK_SECRET.encode("utf-8"), f"{ts}.".encode("utf-8") + raw, hashlib.sha256).hexdigest()
    return raw, f"t={ts},v1={sig}"


async def main():
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=15.0) as client:
        print("1. Creating 100 riders, 10 restaurants, 50 customers...")
        res = await client.post(
            "/api/eval/actors",
            json={"riders": 100, "restaurants": 10, "customers": 50, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2},
        )
        res.raise_for_status()
        actors = res.json()
        riders = actors["riders"]
        restaurants = actors["restaurants"]
        customers = actors["customers"]

        print("2. Creating 200 orders, paying, and marking READY...")
        order_ids = []
        for i in range(200):
            cust = random.choice(customers)
            rest = random.choice(restaurants)
            o = await client.post(
                "/api/orders",
                json={
                    "restaurant_id": rest["id"],
                    "items": [{"name": "Combo", "qty": 1, "price": 199.0}],
                    "delivery_lat": 12.9716 + random.uniform(-0.02, 0.02),
                    "delivery_lng": 77.5946 + random.uniform(-0.02, 0.02),
                },
                headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": str(uuid.uuid4())},
            )
            o.raise_for_status()
            oid = o.json()["id"]
            order_ids.append(oid)

            raw, sig = sign_webhook({"id": f"evt_{uuid.uuid4().hex[:10]}", "type": "payment.succeeded", "data": {"order_id": oid, "amount": 199.0}})
            await client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sig})
            await client.post(f"/api/orders/{oid}/status", json={"status": "ACCEPTED"}, headers={"Authorization": f"Bearer {rest['token']}"})
            await client.post(f"/api/orders/{oid}/status", json={"status": "READY"}, headers={"Authorization": f"Bearer {rest['token']}"})

        print("3. Simulating moving riders & accepting offers...")
        for _ in range(5):
            for r in riders:
                await client.post(
                    f"/api/riders/{r['id']}/location",
                    json={"lat": 12.9716 + random.uniform(-0.015, 0.015), "lng": 77.5946 + random.uniform(-0.015, 0.015)},
                    headers={"Authorization": f"Bearer {r['token']}"},
                )
                offers = (await client.get(f"/api/riders/{r['id']}/offers", headers={"Authorization": f"Bearer {r['token']}"})).json()["offers"]
                for off in offers:
                    await client.post(
                        f"/api/riders/{r['id']}/offers/{off['offer_id']}/accept",
                        headers={"Authorization": f"Bearer {r['token']}"},
                    )
            await asyncio.sleep(0.5)

        print(f"Done! Simulated {len(order_ids)} orders and {len(riders)} moving riders.")


if __name__ == "__main__":
    asyncio.run(main())
