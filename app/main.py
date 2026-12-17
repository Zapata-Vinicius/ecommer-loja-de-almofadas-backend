from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import (
    addresses,
    admin_collections,
    admin_orders,
    admin_products,
    admin_team,
    auth,
    collections,
    dev_payments,
    orders,
    products,
    shipping,
    uploads,
    webhooks,
)
from app.core.config import settings
from app.core.middleware import UploadBodyLimitMiddleware

app = FastAPI(title=settings.app_name)

origins = [origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()]
if not settings.is_production:
    origins += [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
    ]
app.add_middleware(UploadBodyLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Idempotency-Key"],
    expose_headers=["Idempotency-Replayed"],
)

app.include_router(auth.router, prefix="/api/v1")
app.include_router(addresses.router, prefix="/api/v1")
app.include_router(products.router, prefix="/api/v1")
app.include_router(collections.router, prefix="/api/v1")
app.include_router(uploads.router, prefix="/api/v1")
app.include_router(shipping.router, prefix="/api/v1")
app.include_router(orders.router, prefix="/api/v1")
app.include_router(admin_orders.router, prefix="/api/v1")
app.include_router(admin_products.router, prefix="/api/v1")
app.include_router(admin_collections.router, prefix="/api/v1")
app.include_router(admin_team.router, prefix="/api/v1")
app.include_router(webhooks.router, prefix="/api/v1")
if settings.payment_provider == "mock" and not settings.is_production:
    app.include_router(dev_payments.router, prefix="/api/v1")


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    return {"status": "ok"}
