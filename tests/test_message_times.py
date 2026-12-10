"""Distinguish real send times from importing a batch of BOSS history."""

from datetime import datetime

from boss_app.models.conversation import get_or_create_conversation
from boss_app.models.message import add_message, get_messages, replace_conversation_messages


def test_confirmed_send_keeps_absolute_time_when_boss_omits_it(test_db):
    conv_id = get_or_create_conversation(None, "示例招聘方", "测试公司", "")
    add_message(conv_id, "me", "这是刚发出的回复", delivery_status="已发送")
    sent_at = get_messages(conv_id)[0]["sent_at"]
    assert datetime.fromisoformat(sent_at).tzinfo is not None
    replace_conversation_messages(conv_id, [
        {"sender": "me", "content": "这是刚发出的回复"},
        {"sender": "hr", "content": "请发简历"},
    ])
    messages = get_messages(conv_id)
    assert messages[0]["sent_at"] == sent_at
    assert messages[1]["sent_at"] == ""
    # The website's explicit time takes priority when it becomes available.
    replace_conversation_messages(conv_id, [
        {"sender": "me", "content": "这是刚发出的回复", "time": "15:15"},
    ])
    assert get_messages(conv_id)[0]["sent_at"] == "15:15"


def test_repeated_text_does_not_inherit_another_messages_time(test_db):
    conv_id = get_or_create_conversation(None, "示例招聘方", "测试公司", "")
    add_message(conv_id, "me", "好的")
    replace_conversation_messages(conv_id, [
        {"sender": "me", "content": "好的", "time": "昨天 10:00"},
        {"sender": "me", "content": "好的"},
    ])
    assert [msg["sent_at"] for msg in get_messages(conv_id)] == ["昨天 10:00", ""]
