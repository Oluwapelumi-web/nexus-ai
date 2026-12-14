"""Keep API tests independent of developer-specific origins in the project .env."""

import pytest


@pytest.fixture(autouse=True)
def use_testserver_as_default_allowed_origin(monkeypatch):
    monkeypatch.setenv("OWNER_ALLOWED_ORIGINS", "http://testserver")
