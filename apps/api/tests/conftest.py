from __future__ import annotations

import os
from pathlib import Path
import pytest

# Keep test traffic away from the operator's local campaign database.
os.environ["DATABASE_URL"] = "sqlite:///./test_ringo_scraper.db"
os.environ["OUTREACH_WORKER_ENABLED"] = "false"
os.environ["APIFY_WORKER_IN_API"] = "false"


@pytest.fixture(autouse=True)
def clean_test_database():
    from app.db.session import Base, engine
    from app.models import Campaign, DiscoveryJob, Lead  # noqa: F401 - register metadata

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


def pytest_sessionfinish(session, exitstatus):
    try:
        from app.db.session import engine
        engine.dispose()
        Path("test_ringo_scraper.db").unlink(missing_ok=True)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def disable_live_getprospect_during_tests(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "getprospect_api_key", "")


@pytest.fixture(autouse=True)
def authenticate_legacy_api_tests(request):
    if request.node.path.name == "test_auth.py":
        yield
        return

    from types import SimpleNamespace
    from app.main import app
    from app.services.auth import get_current_user

    previous = app.dependency_overrides.get(get_current_user)

    test_owner = SimpleNamespace(
        id=999999,
        email="test-owner@example.test",
        display_name="Test Owner",
        role="owner",
        is_active=True,
    )

    app.dependency_overrides[get_current_user] = lambda: test_owner

    try:
        yield
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_current_user, None)
        else:
            app.dependency_overrides[get_current_user] = previous


@pytest.fixture(autouse=True)
def disable_live_ai_during_tests(monkeypatch):
    """Never call real AI providers from tests; AI tests opt in explicitly."""

    from app.core.config import settings
    from app.services import ai

    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "openrouter_api_key", "")
    monkeypatch.setattr(settings, "ollama_base_url", "")
    monkeypatch.setattr(settings, "ai_min_interval_seconds", 0.0)
    ai.reset_ai_state()
    ai.set_transport(None)
    yield
    ai.reset_ai_state()
    ai.set_transport(None)
