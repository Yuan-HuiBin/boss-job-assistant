"""独立沟通页的来信同步、动作范围和生命周期。全部使用虚构会话。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from boss_app.services.automation import BossAutomation
from boss_app.services.chat_sync import run_cycle
from boss_app.models.conversation import get_or_create_conversation, list_active_conversations, set_auto_reply
from boss_app.models.message import add_message, get_messages
from boss_app.models.settings import set_setting


def browser_for(messages):
    return SimpleNamespace(
        page=SimpleNamespace(url="https://www.zhipin.com/web/geek/chat"),
        _chat_current=None, _chat_snapshot=(),
        navigate_to_chat=AsyncMock(return_value=True),
        check_page_safety=AsyncMock(return_value=True),
        poll_conversation_list=AsyncMock(return_value=[{"hr_name": "陈女士", "company": "甲公司", "has_unread": True}]),
        open_conversation_by_name=AsyncMock(return_value=True),
        read_visible_messages=AsyncMock(return_value=messages),
        send_resume=AsyncMock(return_value=True), send_wechat=AsyncMock(return_value=True),
        send_phone=AsyncMock(return_value=True), send_message=AsyncMock(),
    )


def test_multiple_incoming_requests_and_open_chat_without_badge(test_db):
    async def scenario():
        for flag in ("auto_send_resume_enabled", "auto_exchange_wechat_enabled", "auto_exchange_phone_enabled", "auto_reply_enabled"):
            set_setting(flag, "true")
        browser = browser_for([{"sender": "hr", "content": "麻烦发一下简历"},
                               {"sender": "hr", "content": "可以交换微信，并留个电话吗"}])
        result = await run_cycle(browser)
        assert result["new_messages"] == 1
        assert {a["action"] for a in result["actions"]} == {"resume", "wechat", "phone"}
        browser.send_resume.assert_awaited_once()
        browser.send_phone.assert_awaited_once()
        browser.send_wechat.assert_awaited_once()
        browser.send_message.assert_not_awaited()  # 旧的自动回复开关也不会自动回答项目问题。
        browser.poll_conversation_list.return_value = []
        browser.read_visible_messages.return_value.append({"sender": "hr", "content": "你做过哪些项目？"})
        result = await run_cycle(browser)
        assert result["new_messages"] == 1 and not result["actions"]
        assert get_messages(result["conversation_ids"][0])[-1]["content"] == "你做过哪些项目？"
        assert (await run_cycle(browser))["new_messages"] == 0
        browser.send_resume.assert_awaited_once()
        browser.send_message.assert_not_awaited()
    asyncio.run(scenario())


def test_read_conversations_are_ignored_and_paused_conversations_still_sync(test_db):
    async def scenario():
        conv_id = get_or_create_conversation(None, "陈女士", "甲公司", "")
        set_auto_reply(conv_id, False)
        set_setting("auto_send_resume_enabled", "true")
        browser = browser_for([{"sender": "hr", "content": "请发简历"}])
        browser.poll_conversation_list.return_value.append({"hr_name": "无新消息", "has_unread": False})
        result = await run_cycle(browser)
        assert result["checked"] == 1 and result["new_messages"] == 1
        browser.send_resume.assert_not_awaited()
        browser.open_conversation_by_name.assert_awaited_once_with("陈女士", "甲公司")
        assert len(list_active_conversations(incoming_only=True)) == 1
    asyncio.run(scenario())


def test_missing_boss_time_does_not_make_confirmed_sends_look_new(test_db):
    async def scenario():
        conv_id = get_or_create_conversation(None, "陈女士", "甲公司", "")
        add_message(conv_id, "me", "我有相关经验")
        add_message(conv_id, "hr", "请介绍项目")
        before = get_messages(conv_id)
        browser = browser_for([{"sender": "me", "content": "我有相关经验"},
                               {"sender": "hr", "content": "请介绍项目"}])
        assert (await run_cycle(browser))["new_messages"] == 0
        assert (await run_cycle(browser))["new_messages"] == 0
        assert get_messages(conv_id) == before
    asyncio.run(scenario())


def test_receipt_only_change_is_saved_without_replaying_incoming_requests(test_db):
    async def scenario():
        set_setting("auto_send_resume_enabled", "true")
        browser = browser_for([{"sender": "me", "content": "我有相关经验", "status": "发送中"},
                               {"sender": "hr", "content": "请发一下简历"}])
        first = await run_cycle(browser)
        conv_id = first["conversation_ids"][0]
        assert get_messages(conv_id)[0]["delivery_status"] == "发送中"
        browser.read_visible_messages.return_value[0]["status"] = "送达"
        second = await run_cycle(browser)
        assert second["conversation_ids"] == [conv_id]
        assert second["new_messages"] == 0 and not second["actions"]
        assert get_messages(conv_id)[0]["delivery_status"] == "送达"
        assert not (await run_cycle(browser))["conversation_ids"]
        browser.send_resume.assert_awaited_once()
    asyncio.run(scenario())


def test_only_received_conversations_and_company_identity(test_db):
    first = get_or_create_conversation(None, "同名女士", "甲公司", "")
    second = get_or_create_conversation(None, "同名女士", "乙公司", "")
    assert first != second
    assert get_or_create_conversation(None, "同名女士", "甲公司", "") == first
    add_message(first, "me", "您好")
    add_message(second, "hr", "你好")
    assert [c["id"] for c in list_active_conversations(incoming_only=True)] == [second]


def test_chat_tab_reused_and_recreated_without_changing_delivery_page(test_db, monkeypatch):
    async def scenario():
        parent = BossAutomation()
        delivery_page = SimpleNamespace(is_closed=Mock(return_value=False))
        page = SimpleNamespace(url="https://www.zhipin.com/web/geek/chat", is_closed=Mock(return_value=False), set_default_timeout=Mock(),
                               set_default_navigation_timeout=Mock(), on=Mock(), close=AsyncMock())
        context = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock())
        parent.page, parent._ctx = delivery_page, context
        monkeypatch.setattr(BossAutomation, "navigate_to_chat", AsyncMock(return_value=True))
        child = await parent.get_chat_automation()
        assert child is not parent and child.page is page
        assert child.headless is False and parent.headless is False
        assert child._ctx is context and parent.page is delivery_page
        assert await parent.get_chat_automation() is child
        context.new_page.assert_awaited_once()
        page.is_closed.return_value = True
        replacement = await parent.get_chat_automation()
        assert replacement is not child and parent.page is delivery_page
        page.is_closed.return_value = False
        await replacement.close()
        page.close.assert_awaited_once()
        context.close.assert_not_awaited()
    asyncio.run(scenario())


def test_loading_or_failed_start_keeps_chat_tab_for_retry(test_db, monkeypatch):
    async def scenario():
        for outcome in (False, RuntimeError("slow page")):
            parent = BossAutomation()
            parent.page = SimpleNamespace(is_closed=lambda: False)
            page = SimpleNamespace(url="https://www.zhipin.com/web/geek/chat", is_closed=lambda: False,
                                   set_default_timeout=Mock(), set_default_navigation_timeout=Mock(),
                                   on=Mock(), close=AsyncMock())
            parent._ctx = SimpleNamespace(new_page=AsyncMock(return_value=page))
            navigate = AsyncMock(side_effect=outcome) if isinstance(outcome, Exception) else AsyncMock(return_value=outcome)
            monkeypatch.setattr(BossAutomation, "navigate_to_chat", navigate)
            chat = await parent.get_chat_automation()
            assert chat.page is page and await parent.get_chat_automation() is chat
            page.close.assert_not_awaited()
            parent._ctx.new_page.assert_awaited_once()
    asyncio.run(scenario())


def test_navigation_timeout_preserves_page_and_uses_dom_ready(test_db, monkeypatch):
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError
    async def scenario():
        browser = BossAutomation()
        browser._shared_context = True
        browser.page = SimpleNamespace(url="about:blank", close=AsyncMock(),
                                       goto=AsyncMock(side_effect=PlaywrightTimeoutError("timeout")))
        monkeypatch.setattr(browser, "chat_page_status", AsyncMock(return_value={"state": "loading"}))
        assert not await browser.navigate_to_chat("all")
        assert browser.page.goto.await_args.kwargs["wait_until"] == "domcontentloaded"
        browser.page.close.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize("page_state", ["ready", "loading"])
def test_reentering_chat_reads_existing_page_without_reloading(test_db, monkeypatch, page_state):
    browser = BossAutomation()
    browser._shared_context = True
    browser.page = SimpleNamespace(url="https://www.zhipin.com/web/geek/chat?ka=header-chat",
                                   goto=AsyncMock(), reload=AsyncMock(), close=AsyncMock())
    status = AsyncMock(return_value={"state": page_state})
    monkeypatch.setattr(browser, "chat_page_status", status)

    async def scenario():
        for _ in range(3):
            assert await browser.navigate_to_chat("all") is (page_state == "ready")
        assert status.await_count == 3
        browser.page.goto.assert_not_awaited()
        browser.page.reload.assert_not_awaited()
        browser.page.close.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize("shared", [True, False])
@pytest.mark.parametrize("ready", [True, False])
def test_keep_alive_only_reads_status(test_db, monkeypatch, shared, ready):
    browser = BossAutomation()
    browser._shared_context = shared
    browser.page = SimpleNamespace(url="https://www.zhipin.com/web/passport/zp/verify.html",
                                   goto=AsyncMock(), reload=AsyncMock(), evaluate=AsyncMock(),
                                   mouse=SimpleNamespace(move=AsyncMock()))
    status = AsyncMock(return_value={"state": "ready" if ready else "verification_required"})
    logged_in = AsyncMock(return_value=ready)
    monkeypatch.setattr(browser, "chat_page_status", status)
    monkeypatch.setattr(browser, "check_logged_in", logged_in)
    assert asyncio.run(browser.keep_alive()) is ready
    (status if shared else logged_in).assert_awaited_once()
    browser.page.goto.assert_not_awaited()
    browser.page.reload.assert_not_awaited()
    browser.page.evaluate.assert_not_awaited()
    browser.page.mouse.move.assert_not_awaited()


@pytest.mark.parametrize("url", [
    "about:blank", "https://www.zhipin.com/", "https://www.zhipin.com/web/user/",
    "https://www.zhipin.com/web/passport/zp/verify.html?redirect=/web/geek/chat",
])
def test_monitor_leaves_redirected_page_in_place(test_db, url):
    async def scenario():
        browser = browser_for([])
        browser.page.url = url
        for _ in range(3):
            result = await run_cycle(browser)
            assert result["checked"] == 0 and result["new_messages"] == 0
        assert browser.page.url == url
        browser.navigate_to_chat.assert_not_awaited()
        browser.poll_conversation_list.assert_not_awaited()
        browser.open_conversation_by_name.assert_not_awaited()

        chat = BossAutomation()
        chat._shared_context = True
        chat.page = SimpleNamespace(url=url, goto=AsyncMock(), reload=AsyncMock())
        assert not await chat.open_conversation_by_name("陈女士", "甲公司")
        chat.page.goto.assert_not_awaited()
        chat.page.reload.assert_not_awaited()
    asyncio.run(scenario())


def test_explicit_start_stop_and_delivery_lock_does_not_block_chat(test_db, monkeypatch):
    from boss_app.routes import system
    from boss_app.core.monitor import ChatMonitor
    async def scenario():
        parent = SimpleNamespace(page=SimpleNamespace(is_closed=lambda: False),
                                 get_chat_automation=AsyncMock(return_value=object()))
        monitor = ChatMonitor()
        entered = asyncio.Event()
        async def cycle(*args):
            assert system.state.browser_sync_lock.locked()
            async with system.state.chat_sync_lock:
                entered.set()
                await asyncio.Event().wait()
        monkeypatch.setattr(monitor, "_loop", cycle)
        monkeypatch.setattr(system, "chat_monitor", monitor)
        monkeypatch.setattr(system.state, "automation", parent)
        monkeypatch.setattr(system.state, "browser_sync_lock", asyncio.Lock())
        monkeypatch.setattr(system.state, "chat_sync_lock", asyncio.Lock())
        monkeypatch.setattr(system, "_browser_lifecycle_lock", asyncio.Lock())
        monkeypatch.setattr(system, "ws_manager", SimpleNamespace(broadcast=AsyncMock()))
        assert not monitor.running
        async with system.state.browser_sync_lock:
            await system.start_monitor()
            task = monitor.task
            await asyncio.wait_for(entered.wait(), 1)
            await system.start_monitor()
            assert monitor.task is task
            parent.get_chat_automation.assert_awaited_once()
            await system.stop_monitor()
            assert task.done() and not monitor.running and not system.state.chat_sync_lock.locked()
    asyncio.run(scenario())
