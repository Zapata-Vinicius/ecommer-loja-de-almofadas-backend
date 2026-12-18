"""Only a dedicated, local PostgreSQL database may be reset by tests."""

import os
import re

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError


def require_test_database(*targets: URL | str) -> URL:
    error = RuntimeError(
        "TEST_DATABASE_URL deve apontar para PostgreSQL local com banco test, "
        "test_* ou *_test, sem parâmetros de conexão."
    )
    try:
        url = make_url(os.environ.get("TEST_DATABASE_URL", ""))
    except (ArgumentError, ValueError):
        raise error from None
    if (
        url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}
        or url.host not in {"localhost", "127.0.0.1", "::1"}
        or url.query
        or not re.fullmatch(r"test(?:_[a-z0-9_]+)?|[a-z0-9_]+_test", url.database or "")
        or os.getenv("PGHOSTADDR") or os.getenv("PGSERVICE")
    ):
        raise error
    url = url.set(drivername="postgresql+psycopg")
    if any(make_url(target) != url for target in targets):
        raise error
    return url
