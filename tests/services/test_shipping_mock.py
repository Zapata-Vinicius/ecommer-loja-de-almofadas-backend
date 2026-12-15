"""Testes unitários do MockShippingProvider (Etapas 4A e 5A)."""

from pathlib import Path
from types import SimpleNamespace
import uuid

from app.services.shipping import (
    MOCK_PAC_OPTION,
    MOCK_SEDEX_OPTION,
    MockShippingProvider,
    ShippingItemDimensions,
)
from app.services.storage.local import LocalStorageAdapter


def test_mock_shipping_quote_returns_two_fixed_options() -> None:
    provider = MockShippingProvider()
    items = [
        ShippingItemDimensions(
            variant_id=uuid.uuid4(),
            quantity=2,
            weight_grams=400,
            height_cm=10,
            width_cm=45,
            length_cm=45,
        )
    ]

    options = provider.quote_shipping(items, "01001000")

    assert options == [MOCK_PAC_OPTION, MOCK_SEDEX_OPTION]
    for option in options:
        assert isinstance(option.price_cents, int)
        assert option.price_cents > 0
        assert isinstance(option.estimated_days, int)
        assert option.estimated_days > 0
        assert option.provider == "mock"


def test_mock_shipping_quote_empty_items_returns_empty() -> None:
    provider = MockShippingProvider()
    assert provider.quote_shipping([], "01001000") == []


def test_mock_shipping_create_label_persists_valid_pdf_in_storage(
    tmp_path: Path,
) -> None:
    storage = LocalStorageAdapter(tmp_path / "storage_root")
    provider = MockShippingProvider(storage=storage)
    order_id = uuid.uuid4()
    fake_order = SimpleNamespace(
        id=order_id,
        shipping_service_name="PAC (Mock)",
        shipping_address_snapshot={
            "zip_code": "01001-000",
            "city": "Sao Paulo",
            "state": "SP",
        },
    )

    label = provider.create_label(
        fake_order,  # type: ignore[arg-type]
        nfe_key="35261200000000000000550010000000011000000010",
    )

    assert label.provider == "mock"
    assert label.tracking_code == f"MOCK{order_id.hex[:10].upper()}"
    assert label.label_pdf_url == f"documents/labels/{order_id}.pdf"
    assert storage.exists(label.label_pdf_url)

    pdf_bytes = storage.read(label.label_pdf_url)
    assert pdf_bytes.startswith(b"%PDF-1.4\n")
    assert b"%%EOF" in pdf_bytes
    assert label.tracking_code.encode("ascii") in pdf_bytes
