"""搜索跳转、重复请求和后台初评回归；不访问 BOSS、不发送消息。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from boss_app.services.scraper import BossScraper, BrowserSessionError, SECURITY_CHECK_MESSAGES


def browser_at(url):
    browser = BossScraper()
    frame = SimpleNamespace(url=url)
    page = SimpleNamespace(url=url, main_frame=frame, is_closed=lambda: False)

    async def navigate(destination, **_):
        page.url = frame.url = destination

    page.goto = AsyncMock(side_effect=navigate)
    browser.page = page
    return browser


def repeat_security_check(browser):
    for sequence in range(3):
        browser.page.url = browser.page.main_frame.url = (
            f"https://www.zhipin.com/web/passport/zp/security.html?attempt={sequence}"
        )
        browser._record_security_redirect(browser.page.main_frame)


def test_security_loop_returns_home_once_and_blocks_further_searches(monkeypatch):
    from boss_app.services import scraper as module

    browser = browser_at("https://www.zhipin.com/web/geek/jobs")

    async def scenario():
        repeat_security_check(browser)
        recovery_task = browser._security_loop_task
        # 后续导航事件不能创建第二个恢复任务。
        browser._record_security_redirect(browser.page.main_frame)
        assert browser._security_loop_task is recovery_task
        await recovery_task
        assert browser.page.url == "https://www.zhipin.com/"
        browser.page.goto.assert_awaited_once()
        # 经过原检测时间窗后，也不能继续触发同一轮搜索。
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: 10**12))
        assert (await browser.session_status())["state"] == "verification_loop"
        with pytest.raises(BrowserSessionError, match="安全检查"):
            await browser.search("Python", max_pages=1)
        browser.page.goto.assert_awaited_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("destination", [
    "https://www.zhipin.com/web/passport/zp/verify.html",
    "https://www.zhipin.com/web/user/",
    "https://example.com/",
])
def test_loop_recovery_preserves_manual_verification_login_and_other_sites(destination):
    browser = browser_at("https://www.zhipin.com/web/geek/jobs")

    async def scenario():
        repeat_security_check(browser)
        browser.page.url = destination
        await browser._security_loop_task
        browser.page.goto.assert_not_awaited()
        if "verify.html" in destination:
            assert (await browser.session_status())["state"] == "verification_required"

    asyncio.run(scenario())


def test_closing_browser_cancels_pending_loop_recovery():
    browser = browser_at("https://www.zhipin.com/web/geek/jobs")
    context = SimpleNamespace(close=AsyncMock())
    browser._ctx = context

    async def scenario():
        repeat_security_check(browser)
        page = browser.page
        recovery = browser._security_loop_task
        await browser.close()
        assert recovery.cancelled()
        page.goto.assert_not_awaited()
        context.close.assert_awaited_once()
        assert browser.page is None

    asyncio.run(scenario())


def test_security_callback_markers_do_not_count_as_repeated_challenges():
    browser = browser_at("https://www.zhipin.com/web/geek/jobs")

    async def scenario():
        for url in (
            "https://www.zhipin.com/web/geek/jobs?_security_check=before",
            "https://www.zhipin.com/web/passport/zp/security.html",
            "https://www.zhipin.com/web/geek/jobs?_security_check=after",
            "https://www.zhipin.com/web/geek/jobs?_security_check=after&query=Python",
        ):
            browser.page.url = browser.page.main_frame.url = url
            browser._record_security_redirect(browser.page.main_frame)
        assert len(browser._security_redirects) == 1
        assert not browser._security_loop_blocked
        assert browser._security_loop_task is None
        browser.page.goto.assert_not_awaited()

    asyncio.run(scenario())


@pytest.fixture
def search_api(monkeypatch):
    from boss_app.routes import jobs

    monkeypatch.setattr(jobs.state, "browser_sync_lock", asyncio.Lock())
    monkeypatch.setattr(jobs.state, "search_request_lock", asyncio.Lock())
    monkeypatch.setattr(jobs.state, "background_tasks", [])

    async def status():
        assert jobs.state.browser_sync_lock.locked()
        assert jobs.state.search_request_lock.locked()
        return {"state": "ready", "logged_in": True}

    browser = SimpleNamespace(page=object(), session_status=AsyncMock(side_effect=status), search=AsyncMock(return_value=[]))
    monkeypatch.setattr(jobs.state, "automation", browser)
    monkeypatch.setattr(jobs, "get_setting", lambda key, default="": default)
    return jobs, browser


def test_concurrent_search_is_rejected_and_monitor_pause_is_preserved(search_api, monkeypatch):
    from boss_app.core import monitor

    jobs, browser = search_api
    monkeypatch.setattr(monitor.chat_monitor, "paused", False)
    monkeypatch.setattr(monitor, "get_setting", lambda key, default="": "true")

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def search(*args, **kwargs):
            assert jobs.state.browser_sync_lock.locked()
            entered.set()
            await release.wait()
            return []

        browser.search.side_effect = search
        task = asyncio.create_task(jobs.search_jobs(jobs.SearchRequest(keyword="Python")))
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert monitor.chat_monitor._can_automate()  # 独立沟通页不受搜索锁影响
        with pytest.raises(HTTPException) as error:
            await jobs.search_jobs(jobs.SearchRequest(keyword="Java"))
        assert error.value.status_code == 409
        # 用户在搜索期间手动暂停，完成搜索不能把这个暂停撤销。
        monitor.chat_monitor.pause()
        release.set()
        assert (await task)["jobs_found"] == 0
        assert monitor.chat_monitor.paused
        assert not jobs.state.search_request_lock.locked()
        assert not jobs.state.browser_sync_lock.locked()
        browser.search.assert_awaited_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["security_check", "verification_required", "verification_loop"])
def test_search_preserves_security_state_instead_of_reporting_logged_out(search_api, status):
    jobs, browser = search_api
    message = SECURITY_CHECK_MESSAGES[status]
    browser.session_status = AsyncMock(return_value={"state": status, "logged_in": False, "message": message})
    with pytest.raises(HTTPException) as error:
        asyncio.run(jobs.search_jobs(jobs.SearchRequest(keyword="Python")))
    assert error.value.status_code == 409
    assert error.value.detail == message
    browser.search.assert_not_awaited()
    assert not jobs.state.search_request_lock.locked()
    assert not jobs.state.browser_sync_lock.locked()


def test_cancelled_search_releases_both_locks(search_api):
    jobs, browser = search_api

    async def scenario():
        entered = asyncio.Event()

        async def search(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        browser.search.side_effect = search
        task = asyncio.create_task(jobs.search_jobs(jobs.SearchRequest(keyword="Python")))
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not jobs.state.search_request_lock.locked()
        assert not jobs.state.browser_sync_lock.locked()

    asyncio.run(scenario())


def test_background_initial_scoring_saves_scores_without_browser_navigation(test_db, monkeypatch):
    from boss_app.models.application import add_application, get_application_for_scoring
    from boss_app.routes import jobs

    aid = add_application({"title": "Python开发", "company": "测试公司", "url": "https://www.zhipin.com/job_detail/fixture.html"})
    browser = SimpleNamespace(fetch_detail=AsyncMock())
    ws = SimpleNamespace(broadcast=AsyncMock())
    monkeypatch.setattr(jobs.state, "automation", browser)
    monkeypatch.setattr(jobs, "ws_manager", ws)
    monkeypatch.setattr(jobs, "_get_resume_summary", lambda: "测试简历")
    monkeypatch.setattr(jobs, "get_all_active_jobs_for_legitimacy", lambda: [])
    monkeypatch.setattr(jobs, "score_job_combined", lambda *args: {"cv_score": 91, "quality_score": 80})
    asyncio.run(jobs._background_score_and_apply([aid], "Python", "全国", 1, 0, 0))
    browser.fetch_detail.assert_not_awaited()
    saved = get_application_for_scoring(aid)
    assert saved["deleted_at"] is None
    assert saved["score"] == 91
    assert saved["composite_score"] > 0
    assert ws.broadcast.await_args.args[0]["scored"] == 1


def test_scheduler_yields_to_manual_search(test_db, search_api):
    from boss_app.core.scheduler import AutoScheduler

    jobs, browser = search_api
    browser.check_logged_in = AsyncMock(return_value=True)
    ws = SimpleNamespace(broadcast=AsyncMock())

    async def scenario():
        async with jobs.state.search_request_lock:
            result = await AutoScheduler()._execute(browser, ws)
        browser.search.assert_not_awaited()
        browser.check_logged_in.assert_not_awaited()
        assert result["errors"]
        assert ws.broadcast.await_args.args[0]["reason"] == "manual_search"

    asyncio.run(scenario())
