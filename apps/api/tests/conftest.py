from __future__ import annotations

import os
from pathlib import Path
import pytest

# Keep test traffic away from the operator's local campaign database.
os.environ["DATABASE_URL"] = "sqlite:///./test_ringo_scraper.db"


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
