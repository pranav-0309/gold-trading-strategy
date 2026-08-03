"""Tests for /api/backtest/* endpoints."""
from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from mrg.main import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _auth() -> dict:
    token = base64.b64encode(b"tester:secret123").decode()
    return {"Authorization": f"Basic {token}"}


def test_list_runs_requires_auth(client: TestClient) -> None:
    response = client.get("/api/backtest/runs")
    assert response.status_code == 401


def test_list_runs_empty(client: TestClient) -> None:
    response = client.get("/api/backtest/runs", headers=_auth())
    assert response.status_code == 200
    assert response.json() == []


def test_create_run_returns_202(client: TestClient) -> None:
    payload = {
        "mode": "full",
        "start_date": "2026-01-01",
        "end_date": "2026-01-03",
    }
    response = client.post("/api/backtest/runs", json=payload, headers=_auth())
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "RUNNING"
    assert body["id"]


def test_get_run_returns_404_for_unknown_id(client: TestClient) -> None:
    response = client.get("/api/backtest/runs/nonexistent", headers=_auth())
    assert response.status_code == 404


def test_get_chart_file_path_traversal_blocked(client: TestClient) -> None:
    response = client.get(
        "/api/backtest/runs/abc/files/..passwd",
        headers=_auth(),
    )
    assert response.status_code == 400