import random
import time
import uuid

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.auth import create_token
from app.config import settings
from app.db import transaction
from app.errors import AppError
from app.geo import update_rider_location

router = APIRouter(prefix="/api/eval", tags=["Eval Hooks"])


class NearPoint(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class CreateActorsRequest(BaseModel):
    riders: int = Field(default=0, ge=0, le=500)
    restaurants: int = Field(default=0, ge=0, le=500)
    customers: int = Field(default=0, ge=0, le=500)
    near: NearPoint
    rider_capacity: int = Field(default=2, ge=1, le=10)


@router.post("/actors")
async def create_eval_actors(body: CreateActorsRequest):
    if not settings.enable_eval_hooks:
        raise AppError("EVAL_DISABLED", "Eval hooks are disabled", status_code=403)

    now = time.time()
    riders_out = []
    restaurants_out = []
    customers_out = []

    with transaction() as tx:
        for i in range(body.riders):
            rid = f"rider_{uuid.uuid4().hex[:8]}"
            lat = body.near.lat + random.uniform(-0.01, 0.01)
            lng = body.near.lng + random.uniform(-0.01, 0.01)
            tx.execute(
                """
                INSERT INTO users (id, role, name, lat, lng, capacity, active_orders, created_at)
                VALUES (?, 'rider', ?, ?, ?, ?, 0, ?)
                """,
                (rid, f"Rider {i+1}", lat, lng, body.rider_capacity, now),
            )
            update_rider_location(rid, lat, lng)
            riders_out.append({"id": rid, "token": create_token(rid, "rider"), "capacity": body.rider_capacity})

        for i in range(body.restaurants):
            rest_id = f"rest_{uuid.uuid4().hex[:8]}"
            lat = body.near.lat + random.uniform(-0.01, 0.01)
            lng = body.near.lng + random.uniform(-0.01, 0.01)
            tx.execute(
                """
                INSERT INTO users (id, role, name, lat, lng, capacity, active_orders, created_at)
                VALUES (?, 'restaurant', ?, ?, ?, 0, 0, ?)
                """,
                (rest_id, f"Restaurant {i+1}", lat, lng, now),
            )
            restaurants_out.append({"id": rest_id, "token": create_token(rest_id, "restaurant")})

        for i in range(body.customers):
            cust_id = f"cust_{uuid.uuid4().hex[:8]}"
            tx.execute(
                """
                INSERT INTO users (id, role, name, lat, lng, capacity, active_orders, created_at)
                VALUES (?, 'customer', ?, ?, ?, 0, 0, ?)
                """,
                (cust_id, f"Customer {i+1}", body.near.lat, body.near.lng, now),
            )
            customers_out.append({"id": cust_id, "token": create_token(cust_id, "customer")})

    return {
        "riders": riders_out,
        "restaurants": restaurants_out,
        "customers": customers_out,
    }
