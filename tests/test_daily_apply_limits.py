"""每日上限使用隔离数据库和虚构浏览器验证，不发送招聘消息。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from boss_app.models.settings import get_daily_apply_limit, init_default_settings, set_setting
from boss_app.services import automation


@pytest.mark.parametrize("value,expected", [("50", 50), ("100", 100), ("", 100), ("invalid", 100), ("0", 1), ("101", 100)])
def test_daily_limit_reader_uses_consistent_range_and_fallback(test_db, value, expected):
    set_setting("daily_apply_limit", value)
    assert get_daily_apply_limit() == expected


def test_initialization_preserves_saved_daily_limit(test_db):
    from boss_app.core.database import init_db
    set_setting("daily_apply_limit", "50")
    init_db()
    init_default_settings()
    assert get_daily_apply_limit() == 50


@pytest.mark.parametrize("limit,count,blocked", [(50, 30, False), (100, 99, False), (50, 50, True), (100, 100, True)])
def test_browser_application_uses_saved_limit_above_30(test_db, monkeypatch, limit, count, blocked):
    set_setting("daily_apply_limit", str(limit))
    monkeypatch.setattr(automation, "get_today_application_count", lambda: count)
    monkeypatch.setattr(automation, "async_pause", AsyncMock())
    browser = automation.BossAutomation()
    browser.page = SimpleNamespace(goto=AsyncMock())
    browser.check_page_safety = AsyncMock(return_value=False)
    browser.page_safety_error = "离线测试在页面检查处停止"
    result = asyncio.run(browser.apply_to_job("https://www.zhipin.com/job_detail/limit-fixture.html", resume_checked=True))
    if blocked:
        assert "上限" in result["message"]
        browser.page.goto.assert_not_awaited()
    else:
        browser.page.goto.assert_awaited_once()
        assert result["message"] == browser.page_safety_error
