"""Testes unitários do provedor Melhor Envio e validação de configuração (Etapa 10)."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
import logging
import secrets
import threading
from typing import Any
import uuid

import httpx
from pydantic import ValidationError
import pytest

from app.core.config import Settings
from app.services.shipping import (
    MelhorEnvioShippingProvider,
    ShippingError,
    ShippingItemDimensions,
    ShippingRateLimitError,
    clear_quote_cache,
    get_shipping_provider,
)
from app.services.shipping import melhorenvio
from app.services.shipping.melhorenvio import _BoundedTTLCache

STRONG_SECRET = secrets.token_urlsafe(64)
TEST_TOKEN = "me_sandbox_super_secret_token_do_not_log"


def _make_settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        app_env="development",
        jwt_secret_key=STRONG_SECRET,
        cookie_secure=False,
        **overrides,
    )


class _StubClient:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def __enter__(self) -> "_StubClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def post(
        self, url: str, *, json: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        return self._handler(url, json, headers)


def test_config_requires_melhorenvio_fields_and_hides_token(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("MELHOR_ENVIO_TOKEN", "MELHOR_ENVIO_ORIGIN_CEP", "MELHOR_ENVIO_USER_AGENT"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValidationError) as exc_info:
        _make_settings(shipping_provider="melhorenvio")
    err_text = str(exc_info.value)
    assert "MELHOR_ENVIO_TOKEN" in err_text
    assert "MELHOR_ENVIO_ORIGIN_CEP" in err_text
    assert "MELHOR_ENVIO_USER_AGENT" in err_text

    # CEP inválido não pode vazar o token no erro de validação.
    with pytest.raises(ValidationError) as bad_cep_exc:
        _make_settings(
            shipping_provider="melhorenvio",
            melhor_envio_token=TEST_TOKEN,
            melhor_envio_origin_cep="1234",
            melhor_envio_user_agent="LojaAlmofadas (contato@exemplo.com.br)",
        )
    assert TEST_TOKEN not in str(bad_cep_exc.value)
    assert TEST_TOKEN not in repr(bad_cep_exc.value.errors())
    assert TEST_TOKEN not in bad_cep_exc.value.json()

    valid = _make_settings(
        shipping_provider="melhorenvio",
        melhor_envio_env="sandbox",
        melhor_envio_token=TEST_TOKEN,
        melhor_envio_origin_cep="01001-000",
        melhor_envio_user_agent="LojaAlmofadas (contato@exemplo.com.br)",
        melhor_envio_allowed_services="1, 2, 17",
    )
    assert valid.melhor_envio_origin_cep == "01001000"
    assert valid.melhor_envio_allowed_services == ["1", "2", "17"]
    assert TEST_TOKEN not in repr(valid)
    provider = get_shipping_provider(valid)
    assert isinstance(provider, MelhorEnvioShippingProvider)


@pytest.mark.parametrize("services", [
    "0,-1,abc", ", ,", " ", "1,", "1,,2", "0", "-1", "01", "１", "[]",
    '[1, ""]', "[true]", "[1.5]", "[null]", [], [False], [0],
])
def test_invalid_service_filters_do_not_disable_filtering(services):
    with pytest.raises(ValidationError, match="MELHOR_ENVIO_ALLOWED_SERVICES"):
        _make_settings(melhor_envio_allowed_services=services)


@pytest.mark.parametrize(("services", "expected"), [
    (None, []), ("", []), (" 1, 2 ", ["1", "2"]), ('[1, " 17 "]', ["1", "17"]),
])
def test_valid_service_filters(services, expected):
    assert _make_settings(melhor_envio_allowed_services=services).melhor_envio_allowed_services == expected


@pytest.mark.parametrize("agent", ["Xuxão", "Test\r", "\nTest", "Test\tAgent", "Test\x7f"])
def test_bad_agent_fails_without_exposing_token(agent, monkeypatch):
    monkeypatch.setenv("MELHOR_ENVIO_TOKEN", TEST_TOKEN)
    with pytest.raises(ValidationError, match="MELHOR_ENVIO_USER_AGENT") as exc:
        _make_settings(melhor_envio_user_agent=agent)
    assert TEST_TOKEN not in repr(exc.value.errors())
    assert TEST_TOKEN not in exc.value.json()


def test_invalid_token_type_does_not_expose_raw_input():
    with pytest.raises(ValidationError) as exc:
        _make_settings(melhor_envio_token=[TEST_TOKEN])
    assert TEST_TOKEN not in repr(exc.value.errors())
    assert TEST_TOKEN not in exc.value.json()


def test_melhorenvio_quote_multiple_items_parsing_filtering_and_sorting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_quote_cache()
    captured: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def handler(
        url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        captured.append((url, payload, headers))
        return httpx.Response(
            200,
            json=[
                {
                    "id": 2,
                    "name": "SEDEX",
                    "price": "38.50",
                    "custom_price": "35.90",
                    "delivery_time": 3,
                    "custom_delivery_time": 2,
                    "company": {"id": 1, "name": "Correios"},
                },
                {
                    "id": 1,
                    "name": "PAC",
                    "price": "21.40",
                    "delivery_time": 7,
                    "company": {"id": 1, "name": "Correios"},
                },
                {
                    "id": 3,
                    "name": ".Package",
                    "error": "Serviço indisponível para o trecho",
                    "price": "15.00",
                    "delivery_time": 5,
                    "company": {"id": 2, "name": "Jadlog"},
                },
                {
                    "id": 4,
                    "name": "Frete Zerado Bug",
                    "price": "0.00",
                    "delivery_time": 4,
                    "company": {"id": 2, "name": "Jadlog"},
                },
                {
                    "id": 5,
                    "name": "Frete Negativo",
                    "price": "-10.00",
                    "delivery_time": 4,
                    "company": {"id": 2, "name": "Jadlog"},
                },
                {
                    "id": 6,
                    "name": "Prazo Zero",
                    "price": "19.90",
                    "delivery_time": 0,
                    "company": {"id": 2, "name": "Jadlog"},
                },
            ],
        )

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubClient(handler))

    provider = MelhorEnvioShippingProvider(
        env="sandbox",
        token=TEST_TOKEN,
        origin_cep="01001000",
        user_agent="LojaAlmofadas (contato@exemplo.com.br)",
    )
    v1 = uuid.uuid4()
    v2 = uuid.uuid4()
    items = [
        ShippingItemDimensions(
            variant_id=v1,
            quantity=2,
            weight_grams=450,
            height_cm=12,
            width_cm=45,
            length_cm=45,
            unit_price_cents=5990,
        ),
        ShippingItemDimensions(
            variant_id=v2,
            quantity=1,
            weight_grams=1250,
            height_cm=25,
            width_cm=40,
            length_cm=140,
            unit_price_cents=12990,
        ),
    ]

    options = provider.quote_shipping(items, "20040-002")

    assert len(captured) == 1
    url, body, headers = captured[0]
    assert url == "https://sandbox.melhorenvio.com.br/api/v2/me/shipment/calculate"
    assert headers["Authorization"] == f"Bearer {TEST_TOKEN}"
    assert headers["User-Agent"] == "LojaAlmofadas (contato@exemplo.com.br)"
    assert body == {
        "from": {"postal_code": "01001000"},
        "to": {"postal_code": "20040002"},
        "products": [
            {
                "id": str(v1),
                "width": 45,
                "height": 12,
                "length": 45,
                "weight": 0.45,
                "insurance_value": 59.9,
                "quantity": 2,
            },
            {
                "id": str(v2),
                "width": 40,
                "height": 25,
                "length": 140,
                "weight": 1.25,
                "insurance_value": 129.9,
                "quantity": 1,
            },
        ],
    }

    assert [opt.service_id for opt in options] == ["1", "2"]
    assert options[0].carrier == "Correios"
    assert options[0].service_name == "PAC"
    assert options[0].price_cents == 2140
    assert options[0].delivery_days == 7
    assert options[0].provider == "melhorenvio"

    assert options[1].service_name == "SEDEX"
    assert options[1].price_cents == 3590
    assert options[1].delivery_days == 2


def test_melhorenvio_allowed_services_and_cache_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def handler(
        url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert url == "https://melhorenvio.com.br/api/v2/me/shipment/calculate"
        return httpx.Response(
            200,
            json=[
                {
                    "id": 1,
                    "name": "PAC",
                    "price": "22.00",
                    "delivery_time": 6,
                    "company": {"name": "Correios"},
                },
                {
                    "id": 2,
                    "name": "SEDEX",
                    "price": "39.00",
                    "delivery_time": 2,
                    "company": {"name": "Correios"},
                },
            ],
        )

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubClient(handler))

    cache = _BoundedTTLCache(max_size=16)
    provider = MelhorEnvioShippingProvider(
        env="production",
        token=TEST_TOKEN,
        origin_cep="01001000",
        user_agent="LojaAlmofadas (contato@exemplo.com.br)",
        allowed_services=["2"],
        cache=cache,
    )
    v1 = uuid.uuid4()
    v2 = uuid.uuid4()
    item_a = ShippingItemDimensions(
        variant_id=v1,
        quantity=1,
        weight_grams=400,
        height_cm=10,
        width_cm=45,
        length_cm=45,
        unit_price_cents=5000,
    )
    item_b = ShippingItemDimensions(
        variant_id=v2,
        quantity=2,
        weight_grams=600,
        height_cm=15,
        width_cm=50,
        length_cm=50,
        unit_price_cents=7000,
    )

    first = provider.quote_shipping([item_a, item_b], "20040002")
    # Mesmo carrinho em ordem diferente deve reutilizar o cache.
    second = provider.quote_shipping([item_b, item_a], "20040-002")

    assert calls == 1
    assert [opt.service_id for opt in first] == ["2"]
    assert second == first


@pytest.mark.parametrize(
    "failure_mode",
    ["timeout", "network", "http_401", "http_403", "http_422", "http_429", "http_502"],
)
def test_melhorenvio_errors_raise_shipping_error_without_leaking_token(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_mode: str,
) -> None:
    def handler(
        url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        if failure_mode == "timeout":
            raise httpx.ReadTimeout("timed out")
        if failure_mode == "network":
            raise httpx.ConnectError("connection failed")
        return httpx.Response(int(failure_mode[5:]), text=f"provider error {TEST_TOKEN}")

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubClient(handler))

    provider = MelhorEnvioShippingProvider(
        env="sandbox",
        token=TEST_TOKEN,
        origin_cep="01001000",
        user_agent="LojaAlmofadas (contato@exemplo.com.br)",
        cache=_BoundedTTLCache(max_size=8),
    )
    item = ShippingItemDimensions(
        variant_id=uuid.uuid4(),
        quantity=1,
        weight_grams=400,
        height_cm=10,
        width_cm=45,
        length_cm=45,
        unit_price_cents=5000,
    )

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ShippingError):
            provider.quote_shipping([item], "20040002")

    assert TEST_TOKEN not in caplog.text


@pytest.fixture
def shipping_pair():
    provider = MelhorEnvioShippingProvider(
        env="sandbox", token=TEST_TOKEN, origin_cep="01001000", user_agent="Test",
        cache=_BoundedTTLCache(max_size=2),
    )
    return provider, ShippingItemDimensions(uuid.uuid4(), 1, 400, 10, 45, 45, 5990)


VALID = {"id": "1", "name": "PAC", "price": "19.90", "delivery_time": 5}


@pytest.mark.parametrize("bad", [
    {"error": {"message": "unavailable"}}, {"error": "unavailable"},
    {"custom_price": ""}, {"price": "１２.３４"}, {"price": "21474836.48"},
    {"delivery_time": "١"}, {"delivery_time": "2147483648"}, {"delivery_time": 2**31},
    {"delivery_time": "9" * 5000}, {"company": {"name": "x" * 121}},
    {"custom_price": "NaN"}, {"custom_price": "Infinity"}, {"custom_price": "1e100"},
    {"custom_price": "abc"}, {"delivery_time": "²"}, {"id": []}, {"name": "x" * 121},
])
def test_invalid_options_are_unavailable_and_not_cached(monkeypatch, shipping_pair, bad):
    provider, item = shipping_pair
    responses = iter([[{**VALID, **bad}], {"unexpected": True}, [], [VALID]])
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubClient(
        lambda *args: httpx.Response(200, json=next(responses))
    ))
    for _ in range(2):
        with pytest.raises(ShippingError):
            provider.quote_shipping([item], "01001000")
    assert provider.quote_shipping([item], "01001000") == []
    assert provider.quote_shipping([item], "01001000")[0].price_cents == 1990


@pytest.mark.parametrize("invalid_id", [
    True, 0, -1, 1.0, {}, [], None, "", "0", "01", " 1", "1\n", "١", "1" * 65,
])
def test_invalid_ids_are_discarded_without_losing_valid_option(shipping_pair, invalid_id):
    provider, _ = shipping_pair
    options = provider._parse_response([{**VALID, "id": invalid_id}, VALID])
    assert [option.service_id for option in options] == ["1"]


def test_invalid_json_then_valid_numeric_limits(monkeypatch, shipping_pair):
    provider, item = shipping_pair
    entry = {**VALID, "id": 17, "name": "x" * 120, "company": {"name": "y" * 120},
             "custom_price": 21474836.47, "delivery_time": "2147483647"}
    responses = iter([httpx.Response(200, content=b"{bad"), httpx.Response(200, json=[entry])])
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubClient(lambda *args: next(responses)))
    with pytest.raises(ShippingError, match="Invalid JSON"):
        provider.quote_shipping([item], "01001000")
    option, = provider.quote_shipping([item], "01001000")
    assert option.price_cents == option.delivery_days == 2_147_483_647
    assert option.service_id == "17"
    assert len(option.carrier) == len(option.service_name) == 120


@pytest.mark.parametrize("fail", [False, True])
def test_singleflight_shares_result_and_releases_slots(monkeypatch, shipping_pair, fail):
    provider, item = shipping_pair
    waiting = threading.Event()
    started = threading.Event()
    release = threading.Event()
    calls = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout=5)

    def handler(url, payload, headers):
        calls.append(payload)
        started.set()
        assert release.wait(5)
        if fail and len(calls) == 1:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, json=[VALID])

    monkeypatch.setattr(melhorenvio, "Future", ObservedFuture)
    monkeypatch.setattr(melhorenvio, "_HTTP_SLOTS", threading.BoundedSemaphore(1))
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubClient(handler))
    quote = provider.quote_shipping
    merged = replace(item, quantity=2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(quote, [item, item], "01001000")
        try:
            assert started.wait(5)
            second = pool.submit(quote, [merged], "01001000")
            assert waiting.wait(5)
            with pytest.raises(ShippingRateLimitError):
                quote([item], "01001000")
        finally:
            release.set()
        for future in (first, second):
            if fail:
                with pytest.raises(ShippingError, match="timed out"):
                    future.result(timeout=5)
            else:
                assert future.result(timeout=5)[0].price_cents == 1990
    assert len(calls) == 1
    assert len(calls[0]["products"]) == 1
    assert calls[0]["products"][0]["quantity"] == 2
    assert quote([merged], "01001000")
    assert len(calls) == (2 if fail else 1)


def test_cache_ttl_lru_and_price_changes(monkeypatch, shipping_pair):
    provider, item = shipping_pair
    calls = []
    now = 1

    def handler(url, payload, headers):
        calls.append(payload)
        return httpx.Response(200, json=[VALID])

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubClient(handler))
    monkeypatch.setattr(melhorenvio, "time", type("Clock", (), {"monotonic": lambda: now}))
    changed = replace(item, unit_price_cents=6000)
    for line in [item, changed, item, replace(item, height_cm=15), changed]:
        provider.quote_shipping([line], "01001000")
    assert len(calls) == 4
    now += 300
    provider.quote_shipping([changed], "01001000")
    assert len(calls) == 5
