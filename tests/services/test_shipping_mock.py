"""Testes unitários do MockShippingProvider (Etapa 4A)."""

from types import SimpleNamespace
import uuid

from app.services.shipping import (
    MOCK_PAC_OPTION,
    MOCK_SEDEX_OPTION,
    MockShippingProvider,
    ShippingItemDimensions,
)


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


def test_mock_shipping_create_label_stub() -> None:
    provider = MockShippingProvider()
    order_id = uuid.uuid4()
    fake_order = SimpleNamespace(id=order_id)

    label = provider.create_label(fake_order, nfe_key="35261200000000000000550010000000011000000010")  # type: ignore[arg-type]

    assert label.provider == "mock"
    assert label.tracking_code == f"MOCK{order_id.hex[:10].upper()}"
    assert str(order_id) in label.label_pdf_url
