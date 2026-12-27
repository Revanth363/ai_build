import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import init_db
from app.dispatch import dispatch_worker_loop
from app.errors import register_error_handlers
from app.eval_hooks import router as eval_router
from app.metrics import router as metrics_router
from app.orders import router as orders_router
from app.payments import router as payments_router
from app.rate_limit import rate_limit_middleware
from app.riders import router as riders_router
from app.support import router as support_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    worker_task = asyncio.create_task(dispatch_worker_loop())
    try:
        yield
    finally:
        worker_task.cancel()
        try:
            await worker_task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Tomato Live — Order Dispatch & Tracking Backend",
    version="1.0.0",
    description="High-concurrency order dispatch, geospatial rider tracking, and real-time SSE backend.",
    lifespan=lifespan,
    docs_url="/docs",
    openapi_url="/openapi.json",
)

app.middleware("http")(rate_limit_middleware)
register_error_handlers(app)

app.include_router(orders_router)
app.include_router(riders_router)
app.include_router(payments_router)
app.include_router(support_router)
app.include_router(eval_router)
app.include_router(metrics_router)


@app.get("/health", tags=["Health"])
async def health():
    return {"status": "ok"}
