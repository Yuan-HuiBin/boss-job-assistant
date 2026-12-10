"""浏览器生命周期和扫码状态回归：不启动真实浏览器。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from boss_app.services.scraper import BossScraper


@pytest.fixture
def lifecycle(monkeypatch):
    from boss_app.routes import system

    monkeypatch.setattr(system.state, "automation", None)
    monkeypatch.setattr(system.state, "browser_sync_lock", asyncio.Lock())
    monkeypatch.setattr(system.state, "chat_sync_lock", asyncio.Lock())
    monkeypatch.setattr(system, "_browser_lifecycle_lock", asyncio.Lock())
    monkeypatch.setattr(system, "chat_monitor", SimpleNamespace(start=Mock(), stop=Mock(), stop_and_wait=AsyncMock()))
    monkeypatch.setattr(system, "auto_scheduler", SimpleNamespace(start=Mock(), stop=Mock(), stop_and_wait=AsyncMock()))
    monkeypatch.setattr(system, "ws_manager", SimpleNamespace(broadcast=AsyncMock()))
    monkeypatch.setattr(system, "get_setting", lambda key, default="": "true" if key == "auto_schedule_enabled" else default)

    browser = SimpleNamespace(
        page=SimpleNamespace(is_closed=lambda: False), start=AsyncMock(), close=AsyncMock(),
        open_login_page=AsyncMock(), login=AsyncMock(side_effect=AssertionError("不能等待扫码")),
        _save_state=AsyncMock(), session_status=AsyncMock(), heartbeat=AsyncMock(return_value=True),
        navigate_to_chat=AsyncMock(return_value=True),
    )
    constructor = Mock(return_value=browser)
    monkeypatch.setattr(system, "BossAutomation", constructor)
    return system, browser, constructor


@pytest.mark.parametrize("already_running", [True, False])
@pytest.mark.parametrize("login_state,expected_status", [
    ("login_required", "awaiting_login"),
    ("verification_required", "verification_required"),
    ("security_check", "security_check"),
    ("verification_loop", "verification_loop"),
    ("ready", "ready"),
])
def test_relogin_returns_without_waiting_for_scan(lifecycle, already_running, login_state, expected_status):
    system, browser, constructor = lifecycle

    async def scenario():
        if already_running:
            system.state.automation = browser

        async def open_page():
            assert system.state.browser_sync_lock.locked()
            return login_state

        browser.open_login_page.side_effect = open_page
        response = await asyncio.wait_for(system.relogin(), timeout=1)
        assert response["status"] == expected_status
        if expected_status == "verification_required":
            assert "扫码" not in response["message"]
        assert system.state.automation is browser
        assert constructor.call_count == (0 if already_running else 1)
        if not already_running:
            constructor.assert_called_once_with(headless=False)
            browser.start.assert_awaited_once_with(open_home=True)
        browser.login.assert_not_awaited()
        browser.close.assert_not_awaited()
        browser.open_login_page.assert_awaited_once()
        system.chat_monitor.start.assert_not_called()
        system.auto_scheduler.start.assert_called_once()

    asyncio.run(scenario())


def test_concurrent_start_creates_one_browser(lifecycle):
    system, browser, constructor = lifecycle

    async def scenario():
        responses = await asyncio.gather(system.start_automation(), system.start_automation())
        assert [r["status"] for r in responses] == ["started", "already_started"]
        constructor.assert_called_once()
        browser.start.assert_awaited_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("requested,chrome_installed,channel", [
    ("chrome", True, "chrome"), ("msedge", True, "msedge"), ("chromium", True, "chromium"),
    ("firefox", True, "firefox"), ("", True, "chrome"), ("", False, "chromium"),
])
def test_browser_start_selects_channel_and_keeps_headed_launch_in_background(
    requested, chrome_installed, channel, monkeypatch, tmp_path,
):
    from boss_app.services import scraper as module

    page = Mock(url="https://www.zhipin.com/", goto=AsyncMock())
    cdp = SimpleNamespace(send=AsyncMock(), detach=AsyncMock())
    context = SimpleNamespace(pages=[page], add_init_script=AsyncMock(), new_cdp_session=AsyncMock(return_value=cdp))
    chromium = SimpleNamespace(launch_persistent_context=AsyncMock(return_value=context))
    firefox_path = tmp_path / "firefox.exe"
    firefox_path.touch()
    firefox = SimpleNamespace(executable_path=str(firefox_path), launch_persistent_context=AsyncMock(return_value=context))
    playwright = SimpleNamespace(chromium=chromium, firefox=firefox)
    monkeypatch.setattr(module, "async_playwright", lambda: SimpleNamespace(start=AsyncMock(return_value=playwright)))
    monkeypatch.setattr(module, "PROFILE_DIR", tmp_path)
    program_files = tmp_path / "Program Files"
    if chrome_installed:
        chrome_path = program_files / "Google/Chrome/Application/chrome.exe"
        chrome_path.parent.mkdir(parents=True)
        chrome_path.touch()
    monkeypatch.setenv("PROGRAMFILES", str(program_files))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(program_files))
    monkeypatch.setenv("BOSS_BROWSER", requested)
    monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))

    scraper = module.BossScraper(headless=channel == "firefox")
    background_launch = AsyncMock(return_value=context)
    monkeypatch.setattr(scraper, "_launch_background_context", background_launch)
    asyncio.run(scraper.start())

    assert scraper.browser_channel == channel
    engine = firefox if channel == "firefox" else chromium
    if channel != "firefox":
        background_launch.assert_awaited_once_with(tmp_path / channel, channel)
        engine.launch_persistent_context.assert_not_awaited()
        context.add_init_script.assert_awaited_once_with(script=module.BOSS_CONSOLE_COMPAT_SCRIPT)
        assert cdp.send.await_args.args[0] == "Emulation.setDeviceMetricsOverride"
        cdp.detach.assert_not_awaited()
    else:
        args = engine.launch_persistent_context.await_args.kwargs
        assert args["headless"] is True
        assert "args" not in args
        assert "chromium_sandbox" not in args
        background_launch.assert_not_awaited()
        context.add_init_script.assert_not_awaited()


def test_headed_firefox_reports_unsupported_background_mode(monkeypatch):
    from boss_app.services import scraper as module
    playwright = SimpleNamespace(stop=AsyncMock())
    monkeypatch.setenv("BOSS_BROWSER", "firefox")
    monkeypatch.setattr(module, "async_playwright", lambda: SimpleNamespace(start=AsyncMock(return_value=playwright)))

    async def scenario():
        browser = module.BossScraper()
        try:
            with pytest.raises(module.BrowserSessionError, match="Chrome、Edge 或 Chromium"):
                await browser.start()
        finally:
            await browser.close()
    asyncio.run(scenario())


def test_failed_browser_start_cleans_up(lifecycle):
    system, browser, _ = lifecycle
    browser.start.side_effect = RuntimeError("profile unavailable")
    response = asyncio.run(system.start_automation())
    assert response["status"] == "error"
    assert system.state.automation is None
    browser.close.assert_awaited_once()
    system.chat_monitor.start.assert_not_called()


def test_stop_waits_for_active_browser_operation(lifecycle):
    system, browser, _ = lifecycle

    async def scenario():
        system.state.automation = browser
        stopped_background = asyncio.Event()
        system.chat_monitor.stop_and_wait.side_effect = stopped_background.set
        await system.state.browser_sync_lock.acquire()
        task = asyncio.create_task(system.stop_automation())
        await asyncio.wait_for(stopped_background.wait(), timeout=1)
        browser.close.assert_not_awaited()
        system.state.browser_sync_lock.release()
        assert (await task)["status"] == "stopped"
        browser._save_state.assert_awaited_once()
        browser.close.assert_awaited_once()
        assert system.state.automation is None

    asyncio.run(scenario())


@pytest.mark.parametrize("operation", ["manual_heartbeat", "navigate_to_chat_page"])
def test_manual_actions_share_browser_lock(lifecycle, operation):
    system, browser, _ = lifecycle

    async def locked_call():
        lock = system.state.chat_sync_lock if operation == "navigate_to_chat_page" else system.state.browser_sync_lock
        assert lock.locked()
        return True

    browser.get_chat_automation = AsyncMock(return_value=browser)
    browser.page.bring_to_front = AsyncMock(side_effect=locked_call)
    browser.heartbeat.side_effect = locked_call
    browser.navigate_to_chat.side_effect = locked_call
    system.state.automation = browser
    assert asyncio.run(getattr(system, operation)())["status"] == "ok"


def test_session_busy_does_not_interleave_page_reads(lifecycle):
    system, browser, _ = lifecycle

    async def scenario():
        system.state.automation = browser
        async with system.state.browser_sync_lock:
            response = await system.browser_session()
        assert response["state"] == "busy"
        assert response["logged_in"] is None
        browser.session_status.assert_not_awaited()

    asyncio.run(scenario())


@pytest.mark.parametrize("error,expected", [(TimeoutError(), "loading"), (RuntimeError("page closed"), "page_error")])
def test_session_read_failure_is_reported(lifecycle, error, expected):
    system, browser, _ = lifecycle
    system.state.automation = browser
    browser.session_status.side_effect = error
    assert asyncio.run(system.browser_session())["state"] == expected


def test_console_disconnect_preserves_browser_until_closed(monkeypatch):
    from boss_app.core import websocket as module

    async def scenario():
        manager = module.WebSocketManager()
        client = SimpleNamespace(accept=AsyncMock())
        browser = SimpleNamespace(browser_running=Mock(side_effect=[True, True, False]))
        monkeypatch.setattr(module.state, "automation", browser)
        monkeypatch.setattr(module, "AUTO_SHUTDOWN_DELAY", 0)
        exit_process = Mock()
        monkeypatch.setattr(module, "os", SimpleNamespace(_exit=exit_process))

        await manager.connect(client)
        manager.disconnect(client)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        exit_process.assert_not_called()
        await asyncio.wait_for(manager._shutdown_task, timeout=1)
        assert browser.browser_running.call_count == 3
        exit_process.assert_called_once_with(0)

    asyncio.run(scenario())


def test_closed_page_is_not_reported_as_running(lifecycle):
    system, browser, _ = lifecycle
    browser.page.is_closed = lambda: True
    system.state.automation = browser
    response = asyncio.run(system.browser_session())
    assert response["state"] == "closed"
    browser.session_status.assert_not_awaited()


def scraper_at(body, *, logged_in=False, login_prompt=False):
    scraper = BossScraper()
    scraper.page = SimpleNamespace(url="https://www.zhipin.com/web/geek/chat?private=value", is_closed=lambda: False)
    scraper._body_text = AsyncMock(return_value=body)
    scraper.is_logged_in_page = AsyncMock(return_value=logged_in)
    scraper._login_prompt_visible = AsyncMock(return_value=login_prompt)
    scraper._ctx = SimpleNamespace(storage_state=AsyncMock())
    return scraper


@pytest.mark.parametrize("body,prompt,expected", [
    ("扫码登录", True, "login_required"),
    ("加载中，请稍候", False, "loading"),
    ("安全验证 请完成验证", True, "verification_required"),
])
def test_session_states_do_not_require_navigation(body, prompt, expected):
    scraper = scraper_at(body, login_prompt=prompt)
    response = asyncio.run(scraper.session_status())
    assert response["state"] == expected
    assert response["logged_in"] is False
    assert "private" not in response["url"]
    scraper._ctx.storage_state.assert_not_awaited()


@pytest.mark.parametrize("url,body,expected_url,expected_state", [
    ("https://www.zhipin.com/web/user?private=value", "", "https://www.zhipin.com/web/user", "login_required"),
    ("https://www.zhipin.com/web/user", "安全验证", "https://www.zhipin.com/web/user", "verification_required"),
    ("https://example.com/web/user?private=value", "", "", "page_error"),
])
def test_session_classifies_login_route_and_external_redirect(url, body, expected_url, expected_state):
    scraper = scraper_at(body, logged_in=True)
    scraper.page.url = url
    response = asyncio.run(scraper.session_status())
    assert response["url"] == expected_url
    assert response["state"] == expected_state
    assert response["logged_in"] is False
    scraper.is_logged_in_page.assert_not_awaited()
    scraper._ctx.storage_state.assert_not_awaited()


def test_session_never_confirms_login_if_url_changes_while_checking_account():
    scraper = scraper_at("BOSS直聘")

    async def read_account():
        scraper.page.url = "about:blank"
        return True

    scraper.is_logged_in_page.side_effect = read_account
    response = asyncio.run(scraper.session_status())
    assert response["state"] == "loading"
    assert response["logged_in"] is False
    scraper._ctx.storage_state.assert_not_awaited()


def test_new_login_is_saved_once_and_clears_old_load_error(tmp_path, monkeypatch):
    from boss_app.services import scraper as module
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "session.json")
    scraper = scraper_at("已登录", logged_in=True)
    scraper.last_page_error = "old timeout"

    async def scenario():
        assert (await scraper.session_status())["logged_in"] is True
        assert (await scraper.session_status())["state"] == "ready"

    asyncio.run(scenario())
    scraper._ctx.storage_state.assert_awaited_once()
    assert scraper.last_page_error == ""


@pytest.mark.parametrize("security_url", [
    "https://www.zhipin.com/web/passport/zp/security.html?token=private-{}",
])
def test_repeated_boss_security_check_never_confirms_login_or_reloads_page(security_url):
    scraper = scraper_at("BOSS 直聘", logged_in=True)
    scraper.page.main_frame = SimpleNamespace(url="")
    scraper.page.goto = AsyncMock()
    scraper.page.bring_to_front = AsyncMock()

    async def scenario():
        for sequence in range(3):
            url = security_url.format(sequence)
            scraper.page.url = scraper.page.main_frame.url = url
            scraper._record_security_redirect(scraper.page.main_frame)
        scraper.page.url = "https://www.zhipin.com/web/user/"
        result = await scraper.session_status()
        assert result["state"] == "verification_loop"
        assert result["logged_in"] is False
        assert await scraper.open_login_page() == "verification_loop"

    asyncio.run(scenario())
    scraper.page.goto.assert_not_awaited()
    scraper.is_logged_in_page.assert_not_awaited()
    scraper._ctx.storage_state.assert_not_awaited()


def test_boss_security_check_can_recover_without_reopening_login(monkeypatch, tmp_path):
    from boss_app.services import scraper as module

    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "state.json")
    clock = Mock(return_value=100)
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=clock))
    scraper = scraper_at("BOSS 直聘", logged_in=True)
    scraper.page.url = "https://www.zhipin.com/web/passport/zp/security.html"
    scraper.page.main_frame = SimpleNamespace(url=scraper.page.url)
    scraper._record_security_redirect(SimpleNamespace(url=scraper.page.url))
    assert not scraper._security_redirects
    scraper._record_security_redirect(scraper.page.main_frame)
    scraper.page.url = "https://www.zhipin.com/web/geek/jobs?_security_check=private-value"

    async def scenario():
        pending = await scraper.session_status()
        assert pending["state"] == "security_check"
        assert not pending["logged_in"]
        assert "private" not in pending["url"]
        clock.return_value += module.SECURITY_SETTLE_SECONDS + 1
        scraper.page.url = "https://www.zhipin.com/web/geek/jobs"
        assert (await scraper.session_status())["state"] == "ready"

    asyncio.run(scenario())
    scraper._ctx.storage_state.assert_awaited_once()


def test_save_failure_does_not_erase_successful_login(tmp_path, monkeypatch):
    from boss_app.services import scraper as module
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "session.json")
    scraper = scraper_at("已登录", logged_in=True)
    scraper._ctx.storage_state.side_effect = OSError("disk unavailable")
    response = asyncio.run(scraper.session_status())
    assert response["logged_in"] is True
    assert "保存失败" in response["message"]
    assert not scraper._login_saved


def test_blank_page_is_an_error_instead_of_infinite_loading():
    scraper = scraper_at("")
    scraper.page.url = "about:blank"
    assert asyncio.run(scraper.session_status())["state"] == "page_error"


def test_login_redirect_to_blank_page_cannot_report_success():
    scraper = scraper_at("")
    scraper.page.url = "about:blank"
    scraper.page.goto = AsyncMock()
    scraper.page.bring_to_front = AsyncMock()
    from boss_app.services.scraper import BrowserSessionError
    with pytest.raises(BrowserSessionError, match="空白页"):
        asyncio.run(scraper.open_login_page())
    scraper.page.bring_to_front.assert_not_awaited()


@pytest.mark.parametrize("destination,body,expected_status", [
    ("about:blank", "", "page_error"),
    ("https://www.zhipin.com/shenyang/", "BOSS直聘", "page_error"),
    ("https://www.zhipin.com/web/passport/zp/verify.html", "安全验证", "verification_required"),
    ("https://www.zhipin.com/web/passport/zp/security.html", "请稍候", "security_check"),
    ("https://www.zhipin.com/web/geek/chat", "BOSS直聘", "ready"),
])
def test_login_document_can_redirect_after_loading(destination, body, expected_status, monkeypatch, tmp_path):
    from boss_app.services import scraper as module

    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "session.json")
    scraper = scraper_at(body, logged_in=expected_status == "ready")
    scraper.page.url = "https://www.zhipin.com/web/user/?ka=header-login"
    scraper.page.goto = AsyncMock()
    scraper.page.bring_to_front = AsyncMock()

    async def navigate_away(predicate, **_):
        assert not predicate(scraper.page.url)
        scraper.page.url = destination
        assert predicate(destination)

    scraper.page.wait_for_url = AsyncMock(side_effect=navigate_away)
    if expected_status == "page_error":
        with pytest.raises(module.BrowserSessionError, match="空白页|跳转离开"):
            asyncio.run(scraper.open_login_page())
        status = asyncio.run(scraper.session_status())
        assert status["state"] == expected_status
        assert "打开 BOSS 官网" in status["message"]
        scraper.page.goto.assert_awaited_once()
    else:
        assert asyncio.run(scraper.open_login_page()) == expected_status


def test_open_login_reuses_signed_in_home(monkeypatch, tmp_path):
    from boss_app.services import scraper as module

    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "session.json")
    scraper = scraper_at("BOSS 直聘", logged_in=True)
    scraper.page.url = "https://www.zhipin.com/"
    scraper.page.bring_to_front = AsyncMock()
    scraper.page.goto = AsyncMock()
    assert asyncio.run(scraper.open_login_page()) == "ready"
    scraper.page.bring_to_front.assert_not_awaited()
    scraper.page.goto.assert_not_awaited()


def test_login_preview_inputs_stay_in_background(lifecycle):
    system, browser, _ = lifecycle
    system.state.automation = browser
    browser.page.mouse = SimpleNamespace(click=AsyncMock(), move=AsyncMock(), down=AsyncMock(), up=AsyncMock())
    browser.page.keyboard = SimpleNamespace(insert_text=AsyncMock(), press=AsyncMock())
    browser.page.bring_to_front = AsyncMock()
    async def scenario():
        for payload in ({"action":"click", "x":10, "y":20},
                        {"action":"drag", "x":10, "y":20, "end_x":30, "end_y":20},
                        {"action":"text", "text":"demo"}, {"action":"key", "key":"Tab"}):
            assert (await system.browser_input(system.BrowserInput(**payload)))["status"] == "ok"
        browser.page.mouse.click.assert_awaited_once_with(10, 20)
        browser.page.mouse.up.assert_awaited_once()
        browser.page.keyboard.insert_text.assert_awaited_once_with("demo")
        browser.page.keyboard.press.assert_awaited_once_with("Tab")
        browser.page.bring_to_front.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize("destination", [
    "https://www.zhipin.com/", "https://www.zhipin.com/web/passport/zp/security.html",
])
def test_fetch_detail_leaves_redirected_page_open(monkeypatch, destination):
    from boss_app.services import scraper as module

    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    scraper = scraper_at("")
    scraper.page.url = "https://www.zhipin.com/web/geek/jobs"
    scraper.page.keyboard = SimpleNamespace(press=AsyncMock())
    scraper.page.wait_for_load_state = AsyncMock()
    scraper.page.reload = AsyncMock()
    target = "https://www.zhipin.com/job_detail/test-job.html"

    async def redirected(url, **_):
        assert url == target
        scraper.page.url = destination

    scraper.page.goto = AsyncMock(side_effect=redirected)
    detail = asyncio.run(scraper.fetch_detail(target))
    assert not detail["description"]
    assert scraper.page.url == destination
    scraper.page.goto.assert_awaited_once()
    scraper.page.reload.assert_not_awaited()


def test_scheduler_does_not_navigate_before_login(test_db, monkeypatch):
    from boss_app.core import scheduler as module

    async def scenario():
        lock = asyncio.Lock()
        monkeypatch.setattr(module.state, "browser_sync_lock", lock)

        async def logged_out():
            assert lock.locked()
            return False

        browser = SimpleNamespace(page=object(), check_logged_in=AsyncMock(side_effect=logged_out), search=AsyncMock())
        ws = SimpleNamespace(broadcast=AsyncMock())
        response = await module.AutoScheduler()._execute(browser, ws)
        browser.search.assert_not_awaited()
        assert "登录" in response["errors"][0]
        assert ws.broadcast.await_args.args[0]["reason"] == "login_required"

    asyncio.run(scenario())
