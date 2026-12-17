import pytest
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.db.session import engine


def test_health_hides_database_connection_failure(client, monkeypatch):
    def fail_connect():
        raise OperationalError(None, None, RuntimeError("database credentials"))

    with monkeypatch.context() as patch:
        patch.setattr(engine, "connect", fail_connect)
        response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "error", "storage": "local"}


def test_logout_clears_cookie_with_matching_attributes(client, monkeypatch):
    monkeypatch.setattr(settings, "cookie_domain", ".example.com")
    monkeypatch.setattr(settings, "cookie_secure", True)
    monkeypatch.setattr(settings, "cookie_samesite", "none")

    response = client.post("/api/v1/auth/logout")
    assert response.status_code == 204
    cookie = response.headers["set-cookie"].lower()
    for attribute in ("domain=.example.com", "path=/", "httponly", "secure", "samesite=none", "max-age=0"):
        assert attribute in cookie


@pytest.mark.parametrize(
    "environment, same_site, headers, expected",
    [
        ("staging", "none", {}, "csrf_origin_required"),
        ("production", "lax", {}, "csrf_origin_required"),
        ("development", "none", {}, "csrf_origin_required"),
        ("development", "lax", {}, None),
        ("staging", "none", {"Origin": "https://loja.example.com:8443", "Sec-Fetch-Site": "cross-site"}, None),
        ("staging", "none", {"Origin": "https://loja.example.com"}, "csrf_origin_not_allowed"),
        ("staging", "none", {"Origin": "null", "Referer": "https://loja.example.com:8443/cart"}, "csrf_origin_not_allowed"),
        ("staging", "none", {"Referer": "https://loja.example.com:8443/cart"}, None),
        ("staging", "none", {"Referer": "https://loja.example.com:8443/cart", "Sec-Fetch-Site": "cross-site"}, "csrf_origin_not_allowed"),
        ("staging", "none", {"Origin": "http://testserver:80"}, None),
    ],
)
def test_csrf_requires_trusted_origin_for_cookie_requests(client, monkeypatch, environment, same_site, headers, expected):
    monkeypatch.setattr(settings, "environment", environment)
    monkeypatch.setattr(settings, "cookie_samesite", same_site)
    monkeypatch.setattr(settings, "cors_origins", ["https://loja.example.com:8443/"])
    client.cookies.set(settings.cookie_name, "session")
    response = client.post("/api/v1/auth/logout", headers=headers)
    if expected:
        assert response.status_code == 403
        assert response.json() == {"detail": {"code": expected}}
    else:
        assert response.status_code == 204


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("PATCH", "/api/v1/admin/products/00000000-0000-0000-0000-000000000000", {"json": {}}),
        ("POST", "/api/v1/admin/products/00000000-0000-0000-0000-000000000000/images",
         {"files": {"file": ("photo.png", b"data", "image/png")}}),
    ],
)
def test_csrf_blocks_untrusted_json_and_multipart(client, monkeypatch, method, path, body):
    monkeypatch.setattr(settings, "environment", "staging")
    client.cookies.set(settings.cookie_name, "session")
    response = client.request(method, path, headers={"Origin": "https://untrusted.example"}, **body)
    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "csrf_origin_not_allowed"}}


def test_csrf_leaves_webhook_without_cookie_to_signature_validation(client, monkeypatch):
    monkeypatch.setattr(settings, "environment", "staging")
    monkeypatch.setattr(settings, "cookie_samesite", "none")
    response = client.post("/api/v1/webhooks/payments/mock", json={})
    assert response.status_code == 401
