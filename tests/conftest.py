from collections.abc import Generator
import os
import secrets

from tests.database_guard import require_test_database

# Validar antes de importar a aplicação ou criar qualquer engine.
os.environ.update(
    DATABASE_URL=require_test_database().render_as_string(hide_password=False),
    APP_ENV="test", ENVIRONMENT="development",
    COOKIE_SECURE="false", COOKIE_SAMESITE="lax", COOKIE_DOMAIN="",
    JWT_SECRET_KEY=secrets.token_urlsafe(64),
    CORS_ORIGINS="http://localhost:3000",
    FRONTEND_URL="http://localhost:3000", BACKEND_PUBLIC_URL="",
    ENABLE_API_DOCS="true", CATALOG_PUBLIC_BASE_URL="",
    STORAGE_BACKEND="local", LOCAL_STORAGE_DIR="storage",
    PAYMENT_PROVIDER="mock", PAYMENT_WEBHOOK_SECRET="dev-mock-webhook-secret",
    SHIPPING_PROVIDER="mock", INVOICE_PROVIDER="mock", EMAIL_PROVIDER="console",
    MERCADOPAGO_ENV="sandbox", MELHOR_ENVIO_ENV="sandbox",
    MERCADOPAGO_ACCESS_TOKEN="", MELHOR_ENVIO_TOKEN="",
    R2_ACCOUNT_ID="", R2_ENDPOINT_URL="", R2_PUBLIC_BASE_URL="",
    R2_ACCESS_KEY_ID="", R2_SECRET_ACCESS_KEY="",
    R2_PRIVATE_BUCKET_NAME="", R2_PUBLIC_BUCKET_NAME="",
    MELHOR_ENVIO_ORIGIN_CEP="", MELHOR_ENVIO_USER_AGENT="", MELHOR_ENVIO_ALLOWED_SERVICES="",
    RESEND_API_KEY="", EMAIL_FROM="", EMAIL_VERIFICATION_EXPIRE_HOURS="24",
    PASSWORD_RESET_EXPIRE_MINUTES="60",
)

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.routes.auth import clear_verification_rate_limits
from app.db.session import SessionLocal, engine
from app.main import app


@pytest.fixture(autouse=True)
def clean_database() -> Generator[None, None, None]:
    clear_verification_rate_limits()
    yield
    clear_verification_rate_limits()
    require_test_database(engine.url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE "
                "email_deliveries, password_reset_tokens, email_verification_tokens, "
                "collection_media, collection_products, collections, "
                "idempotency_keys, shipments_and_invoices, order_items, orders, "
                "product_images, product_variants, products, addresses, users "
                "RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture
def db() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    with TestClient(app) as test_client:
        yield test_client
