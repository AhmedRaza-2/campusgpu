import pytest
from fastapi.testclient import TestClient

from app import clock
from app.config import Settings
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None, data_dir=str(tmp_path / "data"), secret_key="test-secret-test-secret-test-secret-0123456789", dev_login=True,
        run_controller=False, uni_email_rules="@uni.edu", faculty_email_rules="regex:^prof\\.",
        admin_emails="admin@uni.edu", offline_after_seconds=20, node_grace_seconds=45,
        start_timeout_seconds=120, stop_timeout_seconds=90,
    )


@pytest.fixture
def app(settings):
    clock.reset()
    application = create_app(settings)
    yield application
    clock.reset()


@pytest.fixture
def ctx(app):
    return app.state.ctx


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c
