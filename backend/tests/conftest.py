import os
import tempfile

# Isolated indices / database / model dir; must be set before the app is imported.
os.environ.setdefault("SPECTRALOG_INDEX_PREFIX", "pytest-")
os.environ.setdefault("SPECTRALOG_MONGODB_DATABASE", "spectralog_pytest")
os.environ.setdefault("SPECTRALOG_SEED_LOG_COUNT", "600")
os.environ.setdefault("SPECTRALOG_MODEL_DIR", tempfile.mkdtemp(prefix="spectralog-model-"))
os.environ.setdefault("SPECTRALOG_ELASTICSEARCH_WAIT_SECONDS", "10")

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.storage import get_repository

    repo = get_repository()
    try:
        repo.connect(10)
    except ConnectionError as exc:
        pytest.skip(f"Elasticsearch/MongoDB not available: {exc}")
    repo.drop_all()
    from app.main import app

    with TestClient(app) as c:
        yield c
        repo.drop_all()
