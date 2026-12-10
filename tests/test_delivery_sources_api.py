"""投递来源的接口兼容性与输入校验。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from boss_app.routes import delivery


@pytest.mark.parametrize("payload,city,source", [
    ({}, "全国", "direction"),
    ({"city": "上海"}, "上海", "direction"),
    ({"source": "boss_recommend"}, "全国", "boss_recommend"),
])
def test_delivery_source_is_forwarded_without_changing_old_default(monkeypatch, payload, city, source):
    runner = SimpleNamespace(start=AsyncMock(return_value={"running": True}))
    monkeypatch.setattr(delivery, "resume_delivery", runner)
    app = FastAPI()
    app.include_router(delivery.router)
    with TestClient(app) as client:
        assert client.post('/api/delivery/start', json=payload).status_code == 200
    runner.start.assert_awaited_once_with(city, source=source)


@pytest.mark.parametrize("payload", [{"source": "unknown"}, {"city": "不存在的地区"}])
def test_invalid_source_or_city_does_not_start(monkeypatch, payload):
    runner = SimpleNamespace(start=AsyncMock())
    monkeypatch.setattr(delivery, "resume_delivery", runner)
    app = FastAPI()
    app.include_router(delivery.router)
    with TestClient(app) as client:
        assert client.post('/api/delivery/start', json=payload).status_code == 422
    runner.start.assert_not_awaited()
