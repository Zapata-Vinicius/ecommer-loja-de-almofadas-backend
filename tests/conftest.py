import os
import secrets

# Ambiente de teste determinístico: definido antes de importar `app`, pois
# `Settings()` é instanciado no import. TestClient usa http://, então o
# cookie precisa de Secure=false (permitido apenas em APP_ENV=test/development).
os.environ["APP_ENV"] = "test"
os.environ["ENVIRONMENT"] = "development"
os.environ["COOKIE_SECURE"] = "false"
os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(64)

from collections.abc import Generator

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import SessionLocal, engine
from app.main import app


@pytest.fixture(autouse=True)
def clean_database() -> Generator[None, None, None]:
    yield
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE "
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
