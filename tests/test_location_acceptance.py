"""Saved settings, read requests, and per-card deduplication for work locations."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from boss_app.core.database import get_db
from boss_app.models.conversation import get_or_create_conversation, set_auto_reply, update_conversation_last_message
from boss_app.models.message import get_messages, replace_conversation_messages
from boss_app.models.settings import get_setting, init_default_settings, set_setting
from boss_app.services.chat_sync import run_cycle


def location_message(key="card-1", *, pending=True, sender="hr"):
    return {"sender": sender, "content": "您是否接受此工作地点？\n工作地址：示例区测试路88号",
            "location_request_key": key, "location_pending": pending}


def location_browser(messages):
    return SimpleNamespace(
        page=SimpleNamespace(url="https://www.zhipin.com/web/geek/chat"),
        _chat_current=None, _chat_snapshot=(),
        check_page_safety=AsyncMock(return_value=True),
        poll_conversation_list=AsyncMock(return_value=[{"hr_name": "陈女士", "company": "甲公司", "job_title": "AI开发", "has_unread": True}]),
        open_conversation_by_name=AsyncMock(return_value=True),
        read_current_chat_info=AsyncMock(return_value={"hr_name": "陈女士", "company": "甲公司", "job_title": "AI开发"}),
        read_visible_messages=AsyncMock(return_value=messages),
        accept_work_location=AsyncMock(return_value=True),
        send_resume=AsyncMock(), send_wechat=AsyncMock(), send_phone=AsyncMock(), send_message=AsyncMock(),
    )


def test_default_location_setting_and_api_save_respect_explicit_off(test_db, monkeypatch):
    from boss_app.routes import settings
    key = "auto_accept_location_enabled"
    assert settings.read_settings()["settings"][key] == "true"
    monkeypatch.setattr(settings.ws_manager, "broadcast", AsyncMock())
    for value in ("false", "true", "false"):
        result = asyncio.run(settings.update_settings(settings.SettingsUpdate(**{key: value})))
        assert result["updated"][key] == value
        init_default_settings()
        assert get_setting(key) == value


def test_default_accepts_each_card_once_including_later_same_address(test_db):
    async def scenario():
        browser = location_browser([location_message()])
        first = await run_cycle(browser)
        assert [(action["action"], action["status"]) for action in first["actions"]] == [("location", "accepted")]
        assert not (await run_cycle(browser))["actions"]
        browser.accept_work_location.assert_awaited_once_with("card-1")
        browser.read_visible_messages.return_value.append(location_message("card-2"))
        third = await run_cycle(browser)
        assert [action["status"] for action in third["actions"]] == ["accepted"]
        assert browser.accept_work_location.await_count == 2
        assert not (await run_cycle(browser))["actions"]
        assert [row["status"] for row in get_db().execute("SELECT status FROM contact_actions")] == ["accepted", "accepted"]
        browser.send_resume.assert_not_awaited()
        browser.send_wechat.assert_not_awaited()
        browser.send_phone.assert_not_awaited()
        browser.send_message.assert_not_awaited()
    asyncio.run(scenario())


def test_enabling_switch_processes_an_unchanged_pending_request(test_db):
    async def scenario():
        set_setting("auto_accept_location_enabled", "false")
        browser = location_browser([location_message()])
        assert not (await run_cycle(browser))["actions"]
        browser.accept_work_location.assert_not_awaited()
        set_setting("auto_accept_location_enabled", "true")
        assert [action["status"] for action in (await run_cycle(browser))["actions"]] == ["accepted"]
        browser.accept_work_location.assert_awaited_once()
    asyncio.run(scenario())


@pytest.mark.parametrize("legacy", [False, True])
def test_read_pending_card_is_rechecked_after_monitor_restart(test_db, legacy):
    async def scenario():
        conv_id = get_or_create_conversation(None, "陈女士", "甲公司", "AI开发")
        message = location_message()
        cached = {"sender": "hr", "content": message["content"]} if legacy else message
        replace_conversation_messages(conv_id, [cached])
        update_conversation_last_message(conv_id, message["content"], "hr")
        browser = location_browser([message])
        browser.poll_conversation_list.return_value[0]["has_unread"] = False
        result = await run_cycle(browser)
        assert [action["status"] for action in result["actions"]] == ["accepted"]
        browser.open_conversation_by_name.assert_awaited_once_with("陈女士", "甲公司")
        browser.accept_work_location.assert_awaited_once_with("card-1")
    asyncio.run(scenario())


@pytest.mark.parametrize("block", ["paused", "handled", "self", "plain-text", "wrong-chat"])
def test_location_action_requires_active_incoming_pending_card(test_db, block):
    async def scenario():
        conv_id = get_or_create_conversation(None, "陈女士", "甲公司", "AI开发")
        message = location_message()
        if block == "paused":
            set_auto_reply(conv_id, False)
        elif block == "handled":
            message["location_pending"] = False
        elif block == "self":
            message["sender"] = "me"
        elif block == "plain-text":
            message = {"sender": "hr", "content": message["content"]}
        browser = location_browser([message])
        if block == "wrong-chat":
            browser.read_current_chat_info.return_value = {"hr_name": "另一位招聘方", "company": "乙公司"}
        assert not (await run_cycle(browser))["actions"]
        browser.accept_work_location.assert_not_awaited()
    asyncio.run(scenario())


def test_unknown_acceptance_is_not_clicked_again(test_db):
    async def scenario():
        browser = location_browser([location_message()])
        browser.accept_work_location.return_value = False
        assert [action["status"] for action in (await run_cycle(browser))["actions"]] == ["unconfirmed"]
        assert not (await run_cycle(browser))["actions"]
        browser.accept_work_location.assert_awaited_once()
    asyncio.run(scenario())


def test_button_state_change_is_saved_without_counting_a_new_message(test_db):
    async def scenario():
        set_setting("auto_accept_location_enabled", "false")
        browser = location_browser([location_message()])
        result = await run_cycle(browser)
        conv_id = result["conversation_ids"][0]
        assert get_messages(conv_id)[0]["location_pending"] == 1
        browser.read_visible_messages.return_value[0]["location_pending"] = False
        result = await run_cycle(browser)
        assert result["new_messages"] == 0
        assert result["conversation_ids"] == [conv_id]
        assert get_messages(conv_id)[0]["location_pending"] == 0
    asyncio.run(scenario())
