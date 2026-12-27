from fastapi import APIRouter, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

router = APIRouter(tags=["Metrics"])

ORDERS_CREATED = Counter("tomato_orders_created_total", "Total orders created")
ORDERS_TRANSITIONS = Counter("tomato_order_transitions_total", "Order state transitions", ["status"])
DISPATCH_OFFERS_CREATED = Counter("tomato_dispatch_offers_created_total", "Total dispatch offers created")
DISPATCH_OFFERS_ACCEPTED = Counter("tomato_dispatch_offers_accepted_total", "Total dispatch offers accepted")
DISPATCH_LATENCY_SECONDS = Histogram("tomato_dispatch_latency_seconds", "Time to create dispatch offer")
ACTIVE_ONLINE_RIDERS = Gauge("tomato_active_online_riders", "Currently online riders")
RATE_LIMITED_REQUESTS = Counter("tomato_rate_limited_requests_total", "Total HTTP 429 responses")


@router.get("/metrics")
async def metrics():
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
