from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.seed import seed_database


@pytest.fixture
def app(tmp_path):
    settings = Settings(
        database_path=tmp_path / "loss-desk-test.db",
        session_secret="test-only-secret",  # noqa: S106
        environment_name="test",
        seed_on_start=True,
    )
    seed_database(settings.database_path)
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


def choose_role(client: TestClient, actor_id: str) -> None:
    response = client.post("/session", data={"actor_id": actor_id}, follow_redirects=False)
    assert response.status_code == 303


def csrf_from(response) -> str:
    match = re.search(r'name="csrf" value="([a-f0-9]{64})"', response.text)
    assert match, "Expected an actor-bound CSRF token in the rendered page."
    return match.group(1)
