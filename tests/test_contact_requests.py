"""BOSS 官方请求卡片的正文与替代按钮必须区分。"""

import asyncio

import pytest

from boss_app.models.settings import set_setting
from boss_app.services.chat_sync import run_cycle
from boss_app.services.contact_actions import detect_requested_actions
from test_chat_incoming import browser_for


RESUME_CARD = "我想要一份您的附件简历，您是否同意\n拒绝\n同意\n\n或者发送\n\n电话号码\n微信号码"


@pytest.mark.parametrize("text,expected", [
    (RESUME_CARD, {"resume"}),
    ("请发一下您的附件简历", {"resume"}),
    ("我想要一份您的附件简历", {"resume"}),
    ("您是否同意发送一份附件简历", {"resume"}),
    ("我想与您交换微信，您是否同意\n拒绝\n同意\n或者发送\n电话号码", {"wechat"}),
    ("我想与您交换电话，您是否同意\n拒绝\n同意\n或者发送\n微信号码", {"phone"}),
    ("不需要发送附件简历，先别留电话，也不用加微信", set()),
])
def test_official_card_only_requests_its_primary_action(text, expected):
    assert detect_requested_actions(text) == expected


def test_resume_card_and_separate_followup_requests_are_processed_once(test_db):
    async def scenario():
        for flag in ('auto_send_resume_enabled', 'auto_exchange_wechat_enabled', 'auto_exchange_phone_enabled'):
            set_setting(flag, 'true')
        browser = browser_for([{'sender': 'hr', 'content': RESUME_CARD},
                               {'sender': 'hr', 'content': '请留个电话号码'}])
        first = await run_cycle(browser)
        assert {a['action'] for a in first['actions']} == {'resume', 'phone'}
        browser.send_resume.assert_awaited_once()
        browser.send_phone.assert_awaited_once()
        browser.send_wechat.assert_not_awaited()
        assert not (await run_cycle(browser))['actions']
        browser.send_resume.assert_awaited_once()
    asyncio.run(scenario())


def test_replied_or_disabled_resume_request_does_not_send(test_db):
    async def scenario():
        set_setting('auto_send_resume_enabled', 'false')
        browser = browser_for([{'sender': 'hr', 'content': RESUME_CARD}])
        assert not (await run_cycle(browser))['actions']
        browser.send_resume.assert_not_awaited()
        set_setting('auto_send_resume_enabled', 'true')
        browser.read_visible_messages.return_value.append({'sender': 'me', 'content': '已发送附件简历'})
        assert not (await run_cycle(browser))['actions']
        browser.send_resume.assert_not_awaited()
    asyncio.run(scenario())


def test_enabling_resume_processes_unchanged_request_once(test_db):
    async def scenario():
        set_setting('auto_send_resume_enabled', 'false')
        browser = browser_for([{'sender': 'hr', 'content': RESUME_CARD}])
        first = await run_cycle(browser)
        assert first['new_messages'] == 1 and not first['actions']
        set_setting('auto_send_resume_enabled', 'true')
        second = await run_cycle(browser)
        assert second['new_messages'] == 0
        assert [a['action'] for a in second['actions']] == ['resume']
        assert not (await run_cycle(browser))['actions']
        browser.send_resume.assert_awaited_once()
        browser.send_wechat.assert_not_awaited()
        browser.send_phone.assert_not_awaited()
    asyncio.run(scenario())


def cached_resume_request(name='陈女士', company='甲公司'):
    from boss_app.models.conversation import get_or_create_conversation
    from boss_app.models.message import replace_conversation_messages
    conv_id = get_or_create_conversation(None, name, company, 'Python 开发')
    messages = [{'sender': 'me', 'content': '您好，希望进一步沟通'}, {'sender': 'hr', 'content': RESUME_CARD}]
    replace_conversation_messages(conv_id, messages)
    return conv_id, messages


def test_restarting_monitor_processes_read_cached_request_once(test_db):
    async def scenario():
        set_setting('auto_send_resume_enabled', 'true')
        conv_id, messages = cached_resume_request()
        browser = browser_for(messages)
        browser.poll_conversation_list.return_value[0]['has_unread'] = False
        assert browser._chat_current is None
        result = await run_cycle(browser)
        assert result['new_messages'] == 0
        assert [(a['conversation_id'], a['action']) for a in result['actions']] == [(conv_id, 'resume')]
        browser.open_conversation_by_name.assert_awaited_once_with('陈女士', '甲公司')
        browser.send_resume.assert_awaited_once()
        # 再创建监控实例也从数据库中的动作记录去重。
        replacement = browser_for(messages)
        replacement.poll_conversation_list.return_value[0]['has_unread'] = False
        assert not (await run_cycle(replacement))['actions']
        replacement.send_resume.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize('block', ['disabled', 'paused', 'closed', 'sent', 'replied', 'cancelled', 'recorded', 'unconfirmed', 'wrong-chat'])
def test_cached_request_is_rechecked_before_sending(test_db, block):
    from unittest.mock import AsyncMock
    from boss_app.core.database import get_db
    from boss_app.models.conversation import mark_resume_sent, set_auto_reply, update_conversation_status
    from boss_app.services.contact_actions import ensure_action_table

    async def scenario():
        set_setting('auto_send_resume_enabled', 'false' if block == 'disabled' else 'true')
        conv_id, messages = cached_resume_request()
        browser = browser_for(messages.copy())
        browser.poll_conversation_list.return_value[0]['has_unread'] = False
        if block == 'paused':
            set_auto_reply(conv_id, False)
        elif block == 'closed':
            update_conversation_status(conv_id, 'closed')
        elif block == 'sent':
            mark_resume_sent(conv_id)
        elif block == 'replied':
            browser.read_visible_messages.return_value.append({'sender': 'me', 'content': '附件已经给您了'})
        elif block == 'cancelled':
            browser.read_visible_messages.return_value.append({'sender': 'hr', 'content': '暂时不用发简历了，谢谢'})
        elif block in {'recorded', 'unconfirmed'}:
            ensure_action_table()
            get_db().execute("INSERT INTO contact_actions (conversation_id,action,trigger_hash,status) VALUES (?,'resume','fixture',?)",
                             (conv_id, 'request_sent' if block == 'recorded' else 'unconfirmed'))
            get_db().commit()
        elif block == 'wrong-chat':
            browser.read_current_chat_info = AsyncMock(return_value={'hr_name': '王女士', 'company': '乙公司'})
        assert not (await run_cycle(browser))['actions']
        browser.send_resume.assert_not_awaited()
    asyncio.run(scenario())


def test_cached_resume_retry_does_not_starve_other_conversation(test_db, monkeypatch):
    from types import SimpleNamespace
    from boss_app.services import chat_sync
    clock = [100.0]
    monkeypatch.setattr(chat_sync, 'time', SimpleNamespace(monotonic=lambda: clock[0]))

    async def scenario():
        set_setting('auto_send_resume_enabled', 'true')
        cached_resume_request()
        cached_resume_request('王女士', '乙公司')
        browser = browser_for([{'sender': 'hr', 'content': RESUME_CARD}])
        browser.poll_conversation_list.return_value = []
        browser.open_conversation_by_name.return_value = False
        await run_cycle(browser)
        assert browser.open_conversation_by_name.await_count == 1
        first_name = browser.open_conversation_by_name.await_args.args[0]
        browser.open_conversation_by_name.return_value = True
        clock[0] += 2
        result = await run_cycle(browser)
        assert browser.open_conversation_by_name.await_args.args[0] != first_name
        assert [a['action'] for a in result['actions']] == ['resume']
        browser.send_resume.assert_awaited_once()
        clock[0] += 31
        await run_cycle(browser)
        assert browser.open_conversation_by_name.await_args.args[0] == first_name
    asyncio.run(scenario())


def test_default_resume_action_is_on_but_explicit_off_survives_initialization(test_db):
    from boss_app.models.settings import DEFAULT_SETTINGS, get_setting, init_default_settings
    assert DEFAULT_SETTINGS['auto_send_resume_enabled'] == 'true'
    init_default_settings()
    assert get_setting('auto_send_resume_enabled') == 'true'
    set_setting('auto_send_resume_enabled', 'false')
    init_default_settings()
    assert get_setting('auto_send_resume_enabled') == 'false'
