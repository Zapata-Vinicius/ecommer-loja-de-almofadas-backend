"""Testes unitários do MockInvoiceProvider (Etapa 5A)."""

from pathlib import Path
import secrets
from types import SimpleNamespace
import uuid

import pytest

from app.core.config import Settings
from app.models.shipment_invoice import NfeStatus
from app.services.invoice import (
    BlingInvoiceProvider,
    InvoiceError,
    MockInvoiceProvider,
    generate_mock_nfe_key,
    get_invoice_provider,
)
from app.services.storage.local import LocalStorageAdapter


def test_generate_mock_nfe_key_is_deterministic_44_digits() -> None:
    order_id = uuid.uuid4()
    key_1 = generate_mock_nfe_key(order_id)
    key_2 = generate_mock_nfe_key(order_id)

    assert key_1 == key_2
    assert len(key_1) == 44
    assert key_1.isdigit()


def test_mock_invoice_provider_issues_nfe_and_saves_valid_pdf(tmp_path: Path) -> None:
    storage = LocalStorageAdapter(tmp_path / "storage_root")
    provider = MockInvoiceProvider(storage=storage)

    order_id = uuid.uuid4()
    fake_order = SimpleNamespace(id=order_id, total_cents=7980)
    fake_items = [SimpleNamespace(id=uuid.uuid4(), quantity=1)]
    fake_customer = SimpleNamespace(
        name="Maria Silva",
        email="maria@example.com",
        cpf_cnpj="12345678901",
    )

    result = provider.issue_nfe(
        fake_order,  # type: ignore[arg-type]
        fake_items,  # type: ignore[arg-type]
        fake_customer,  # type: ignore[arg-type]
    )

    assert result.status == NfeStatus.AUTHORIZED
    assert result.error is None
    assert result.bling_order_id == f"MOCK-BLING-{order_id.hex[:12].upper()}"
    assert result.nfe_key is not None
    assert len(result.nfe_key) == 44
    assert result.nfe_key.isdigit()
    assert result.nfe_pdf_url == f"documents/nfe/{order_id}.pdf"
    assert storage.exists(result.nfe_pdf_url)

    pdf_bytes = storage.read(result.nfe_pdf_url)
    assert pdf_bytes.startswith(b"%PDF-1.4\n")
    assert b"%%EOF" in pdf_bytes
    assert result.nfe_key.encode("ascii") in pdf_bytes


def test_get_invoice_provider_returns_bling_stub_without_raising() -> None:
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="development",
        jwt_secret_key=secrets.token_urlsafe(64),
        cookie_secure=False,
        invoice_provider="bling",
    )
    provider = get_invoice_provider(cfg)
    assert isinstance(provider, BlingInvoiceProvider)

    with pytest.raises(InvoiceError, match="Integração Bling API v3 ainda não configurada."):
        provider.issue_nfe(
            SimpleNamespace(id=uuid.uuid4()),  # type: ignore[arg-type]
            [],
            SimpleNamespace(name="Maria"),  # type: ignore[arg-type]
        )
