"""回归检查：公开页、加载页和跳转失败不能被报告为已登录/搜索成功。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from boss_app.services.scraper import BossScraper, BrowserSessionError
from boss_app.services.automation import BossAutomation


def page_at(url, body="Java开发工程师 职位描述 任职要求 立即沟通 消息 " * 8, account=False):
    return SimpleNamespace(
        url=url, title=AsyncMock(return_value="BOSS直聘"),
        inner_text=AsyncMock(return_value=body),
        evaluate=AsyncMock(return_value=account), goto=AsyncMock(),
    )


@pytest.mark.parametrize("url,body,account,expected", [
    ("https://www.zhipin.com/job_detail/example.html", None, False, False),
    ("https://www.zhipin.com/shenyang/", None, True, True),
    ("https://www.zhipin.com/shenyang/?ka=header-login", None, True, True),
    ("https://www.zhipin.com/web/user?redirect=%2F", None, True, False),
    ("https://www.zhipin.com/web/geek/jobs", "加载中，请稍候", False, False),
    ("https://example.com/web/geek/chat", None, True, False),
    ("about:blank", None, True, False),
])
def test_login_requires_positive_account_evidence(url, body, account, expected):
    scraper = BossScraper()
    scraper.page = page_at(url, account=account)
    if body is not None:
        scraper.page.inner_text.return_value = body
    assert asyncio.run(scraper.is_logged_in_page()) is expected


@pytest.mark.parametrize("job_list_rendered", [True, False])
def test_security_check_needs_loaded_jobs_as_well_as_account_header(job_list_rendered):
    scraper = BossScraper()
    scraper.page = page_at("https://www.zhipin.com/web/geek/jobs?_security_check=opaque")
    scraper.page.evaluate.side_effect = [job_list_rendered, True]
    assert asyncio.run(scraper.is_logged_in_page()) is job_list_rendered


def test_login_dialog_takes_priority_over_job_description():
    scraper = BossScraper()
    scraper.page = page_at("https://www.zhipin.com/job_detail/example.html",
                           body="职位描述 立即沟通 请登录 扫码登录 " * 10, account=True)
    assert asyncio.run(scraper.is_logged_in_page()) is False


def test_search_redirect_does_not_collect_home_recommendations(monkeypatch):
    from boss_app.services import scraper as module
    monkeypatch.setattr(module, "async_pause", AsyncMock())
    scraper = BossScraper()
    scraper.page = page_at("https://www.zhipin.com/shenyang/")
    scraper._extract_jobs_from_api = AsyncMock(return_value=[{"title": "无关的推荐职位"}])
    with pytest.raises(BrowserSessionError, match="搜索页"):
        asyncio.run(scraper.search("Python", "101070100", max_pages=1))
    scraper.page.goto.assert_awaited_once()
    scraper._extract_jobs_from_api.assert_not_awaited()


def test_chat_redirect_cannot_report_success(monkeypatch):
    from boss_app.services import automation as module
    monkeypatch.setattr(module, "async_pause", AsyncMock())
    automation = BossAutomation()
    automation.page = page_at("https://www.zhipin.com/shenyang/", account=True)
    automation.check_page_safety = AsyncMock(return_value=True)
    assert asyncio.run(automation.navigate_to_chat()) is False
    automation.check_page_safety.assert_not_awaited()


@pytest.mark.parametrize("logged_in", [False, True])
def test_doctor_checks_login_separately_from_browser(test_db, monkeypatch, logged_in):
    from boss_app.routes import system
    automation = SimpleNamespace(page=SimpleNamespace(is_closed=lambda:False), check_logged_in=AsyncMock(return_value=logged_in))
    monkeypatch.setattr(system.state, "automation", automation)
    result = asyncio.run(system.doctor())
    assert result["checks"]["browser"]["ok"] is True
    assert result["checks"]["boss_login"]["ok"] is logged_in
    automation.check_logged_in.assert_awaited_once()
