"""Testes unitários do MockPaymentProvider (Etapa 4A)."""

import json
from types import SimpleNamespace
import uuid

import pytest

from app.models.order import PaymentStatus
from app.services.payment import (
    MockPaymentProvider,
    WebhookPayloadError,
    WebhookSignatureError,
    compute_mock_signature,
)

SECRET = "unit-test-webhook-secret"


def test_create_checkout_is_deterministic() -> None:
    provider = MockPaymentProvider(SECRET)
    order_id = uuid.uuid4()
    fake_order = SimpleNamespace(id=order_id, total_cents=7980)

    first = provider.create_checkout(fake_order)  # type: ignore[arg-type]
    second = provider.create_checkout(fake_order)  # type: ignore[arg-type]

    assert first == second
    assert first.provider == "mock"
    assert first.external_payment_id == f"mock_pay_{order_id.hex}"
    assert first.checkout_url and first.external_payment_id in first.checkout_url
    assert first.pix_qr_code and first.pix_qr_code.startswith("000201MOCK")


def test_verify_and_parse_webhook_valid_signature() -> None:
    provider = MockPaymentProvider(SECRET)
    raw = json.dumps(
        {
            "external_payment_id": "mock_pay_abc",
            "status": "PAID",
            "event_id": "evt_1",
            "paid_at": "2026-12-14T20:00:00Z",
        }
    ).encode("utf-8")
    sig = compute_mock_signature(raw, SECRET)

    event = provider.verify_and_parse_webhook(raw, {"X-Mock-Signature": sig})

    assert event.provider == "mock"
    assert event.external_payment_id == "mock_pay_abc"
    assert event.status == PaymentStatus.PAID
    assert event.event_id == "evt_1"
    assert event.paid_at is not None
    assert event.paid_at.tzinfo is not None


def test_verify_webhook_missing_signature_raises() -> None:
    provider = MockPaymentProvider(SECRET)
    with pytest.raises(WebhookSignatureError):
        provider.verify_and_parse_webhook(b"{}", {})


def test_verify_webhook_wrong_signature_raises() -> None:
    provider = MockPaymentProvider(SECRET)
    raw = b'{"external_payment_id":"mock_pay_1","status":"PAID"}'
    with pytest.raises(WebhookSignatureError):
        provider.verify_and_parse_webhook(raw, {"X-Mock-Signature": "deadbeef"})


@pytest.mark.parametrize(
    "raw",
    [
        b"not-json",
        b"[]",
        b'{"status":"PAID"}',
        b'{"external_payment_id":"x","status":"UNKNOWN"}',
        b'{"external_payment_id":"x","status":"PENDING"}',
        b'{"external_payment_id":"x","status":"PAID","paid_at":"not-a-date"}',
    ],
)
def test_verify_webhook_invalid_payload_raises(raw: bytes) -> None:
    provider = MockPaymentProvider(SECRET)
    sig = compute_mock_signature(raw, SECRET)
    with pytest.raises(WebhookPayloadError):
        provider.verify_and_parse_webhook(raw, {"X-Mock-Signature": sig})
