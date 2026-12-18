from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes import (
    addresses,
    admin_collections,
    admin_finance,
    admin_orders,
    admin_products,
    admin_team,
    auth,
    collections,
    dev_payments,
    orders,
    payments,
    products,
    shipping,
    uploads,
    webhooks,
)
from app.core.config import settings
from app.core.csrf import CSRFMiddleware, allowed_origins
from app.core.middleware import UploadBodyLimitMiddleware
from app.db.session import engine

app = FastAPI(
    title=settings.app_name,
    docs_url="/docs" if settings.enable_api_docs else None,
    redoc_url="/redoc" if settings.enable_api_docs else None,
    openapi_url="/openapi.json" if settings.enable_api_docs else None,
)

app.add_middleware(UploadBodyLimitMiddleware)
app.add_middleware(CSRFMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Idempotency-Key"],
    expose_headers=["Idempotency-Replayed", "Content-Disposition", "Retry-After"],
)

app.include_router(auth.router, prefix="/api/v1")
app.include_router(addresses.router, prefix="/api/v1")
app.include_router(products.router, prefix="/api/v1")
app.include_router(collections.router, prefix="/api/v1")
app.include_router(uploads.router, prefix="/api/v1")
app.include_router(shipping.router, prefix="/api/v1")
app.include_router(orders.router, prefix="/api/v1")
app.include_router(payments.router, prefix="/api/v1")
app.include_router(admin_orders.router, prefix="/api/v1")
app.include_router(admin_finance.router, prefix="/api/v1")
app.include_router(admin_products.router, prefix="/api/v1")
app.include_router(admin_collections.router, prefix="/api/v1")
app.include_router(admin_team.router, prefix="/api/v1")
app.include_router(webhooks.router, prefix="/api/v1")
if settings.payment_provider == "mock" and not settings.is_production:
    app.include_router(dev_payments.router, prefix="/api/v1")


@app.get("/health", tags=["health"], response_model=dict[str, str])
def health_check() -> dict[str, str] | JSONResponse:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "database": "error", "storage": settings.storage_backend},
        )
    return {"status": "ok", "database": "ok", "storage": settings.storage_backend}
