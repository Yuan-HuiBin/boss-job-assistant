"""同步来信，处理新请求并补查尚未完成的简历请求。"""

from urllib.parse import urlsplit
import re
import time

from ..models.conversation import (
    get_or_create_conversation, get_conversation, update_conversation_last_message,
    list_active_conversations,
    update_conversation_job,
    _same_company,
)
from ..models.message import get_messages, replace_conversation_messages, with_known_send_times
from ..models.settings import DEFAULT_SETTINGS, get_setting
from .contact_actions import action_conversation_ids, detect_requested_actions, perform_action, location_action_recorded
from .chat_metadata import sync_conversation_metadata


def snapshot(messages):
    return tuple((m.get("sender", "hr"), m.get("content", "").strip(),
                  m.get("time") or m.get("sent_at") or "") for m in messages if m.get("content", "").strip())


def receipt_snapshot(messages):
    return tuple((m.get("status") or m.get("delivery_status") or "").strip()
                 for m in messages if (m.get("content") or "").strip())


def location_snapshot(messages):
    return tuple((m.get("location_request_key") or "", bool(m.get("location_pending")))
                 for m in messages if (m.get("content") or "").strip())


async def sync_location_requests(browser, conv, messages, result):
    if get_setting("auto_accept_location_enabled", DEFAULT_SETTINGS["auto_accept_location_enabled"]) != "true":
        return
    for msg in messages:
        key = msg.get("location_request_key")
        if msg.get("sender") != "hr" or not key or not msg.get("location_pending"):
            continue
        outcome = await perform_action(conv["id"], "location", msg["content"], browser, conv["hr_name"], request_key=key)
        if not outcome.get("duplicate"):
            result["actions"].append({"conversation_id": conv["id"], "action": "location", **outcome})


def unanswered_incoming(messages):
    """只取本人最后一次回复之后的招聘方消息。"""
    incoming = []
    for message in reversed(messages):
        if message.get("sender") == "me":
            break
        if message.get("sender", "hr") == "hr" and message.get("content", "").strip():
            incoming.append(message["content"])
    return list(reversed(incoming))


def requested_actions(incoming):
    requested = set().union(*(detect_requested_actions(text) for text in incoming))
    # 后续明确说不用再发简历时，不能从更早的请求补发。
    for text in reversed(incoming):
        if "resume" in detect_requested_actions(text):
            break
        if re.search(r"简历|\bcv\b|resume", text, re.I) and re.search(r"不用|不需要|不要|不必|无需|暂不|先别|别发", text):
            requested.discard("resume")
            break
    return requested


async def sync_incoming(browser, conv, result, *, opened=False, metadata_only=False):
    if not opened and not await browser.open_conversation_by_name(conv["hr_name"], conv.get("hr_company", "")):
        return
    conv, metadata_changed = await sync_conversation_metadata(browser, conv)
    browser._chat_current = conv
    if conv is None:
        return  # 网页仍显示另一位招聘方，等待下轮，不串写消息。
    if metadata_changed and conv["id"] not in result["conversation_ids"]:
        result["conversation_ids"].append(conv["id"])
    messages = await browser.read_visible_messages()
    if not messages:
        return
    cached = get_messages(conv["id"], 200)
    messages = with_known_send_times(messages, cached)
    current = snapshot(messages)
    previous = snapshot(cached)
    browser._chat_current = conv
    browser._chat_snapshot = current
    same_messages = current == previous
    if (not same_messages or receipt_snapshot(messages) != receipt_snapshot(cached)
            or location_snapshot(messages) != location_snapshot(cached)):
        replace_conversation_messages(conv["id"], messages)
        last = messages[-1]
        update_conversation_last_message(conv["id"], last["content"], last.get("sender", "hr"))
        if conv["id"] not in result["conversation_ids"]:
            result["conversation_ids"].append(conv["id"])
    enabled = not metadata_only and conv.get("auto_reply_enabled", True) and conv.get("status") == "active"
    if enabled:
        await sync_location_requests(browser, conv, messages, result)
    incoming = unanswered_incoming(messages)
    if not incoming:
        return
    if not same_messages:
        result["new_messages"] += 1
    if not enabled:
        return
    trigger = "\n".join(incoming)
    flags = {"resume": "auto_send_resume_enabled", "wechat": "auto_exchange_wechat_enabled", "phone": "auto_exchange_phone_enabled"}
    requested = requested_actions(incoming)
    if same_messages:
        requested.intersection_update({"resume"})  # 相同消息只补查漏发简历，不重放历史联系方式请求。
    if conv.get("resume_sent"):
        requested.discard("resume")
    for action in sorted(requested):
        if get_setting(flags[action], DEFAULT_SETTINGS[flags[action]]) != "true":
            continue
        outcome = await perform_action(conv["id"], action, trigger, browser, conv["hr_name"])
        if not outcome.get("duplicate"):
            result["actions"].append({"conversation_id": conv["id"], "action": action, **outcome})


async def sync_pending_resume(browser, result, processed):
    """监控重启后也检查已读的待发送请求，每轮最多打开一个会话。"""
    if get_setting("auto_send_resume_enabled", DEFAULT_SETTINGS["auto_send_resume_enabled"]) != "true":
        return
    recorded = action_conversation_ids("resume")
    retry_at = getattr(browser, "_chat_resume_retry_at", {})
    browser._chat_resume_retry_at = retry_at
    now = time.monotonic()
    for conv in list_active_conversations(incoming_only=True):
        conv_id = conv["id"]
        if conv_id in processed or conv_id in recorded or conv.get("resume_sent") or retry_at.get(conv_id, 0) > now:
            continue
        if conv.get("status") != "active" or not conv.get("auto_reply_enabled", True):
            continue
        if "resume" not in requested_actions(unanswered_incoming(get_messages(conv_id, 200))):
            continue
        retry_at[conv_id] = now + 30
        processed.add(conv_id)
        result["checked"] += 1
        # 重新定位并读取网页，确认尚未回复，不能仅凭本地缓存发送。
        await sync_incoming(browser, conv, result)
        break


async def sync_pending_locations(browser, result, processed):
    """Recheck read requests after restart or enabling the default location option."""
    if get_setting("auto_accept_location_enabled", DEFAULT_SETTINGS["auto_accept_location_enabled"]) != "true":
        return
    retry_at = getattr(browser, "_chat_location_retry_at", {})
    browser._chat_location_retry_at = retry_at
    now = time.monotonic()
    for conv in list_active_conversations(incoming_only=True):
        conv_id = conv["id"]
        if conv_id in processed or retry_at.get(conv_id, 0) > now:
            continue
        if conv.get("status") != "active" or not conv.get("auto_reply_enabled", True):
            continue
        pending = False
        for msg in get_messages(conv_id, 200):
            if msg.get("sender") != "hr":
                continue
            key = msg.get("location_request_key")
            if key and msg.get("location_pending") and not location_action_recorded(conv_id, key):
                pending = True
                break
            if not key and re.search(r"(?:您|你)?是否接受(?:此|该)?工作地点", msg.get("content", "")):
                pending = True  # A legacy cache has no button state; read the live card first.
                break
        if not pending:
            continue
        retry_at[conv_id] = now + 30
        processed.add(conv_id)
        result["checked"] += 1
        await sync_incoming(browser, conv, result)
        break


async def run_cycle(browser):
    result = {"checked": 0, "new_messages": 0, "replies_sent": 0, "conversation_ids": [], "actions": []}
    page_url = urlsplit(browser.page.url)
    if page_url.hostname not in {"www.zhipin.com", "zhipin.com"} or page_url.path.rstrip("/") != "/web/geek/chat":
        return result  # 创建标签页时已打开沟通页，轮询不自动导航或刷新。
    if not await browser.check_page_safety():
        return result
    rows = await browser.poll_conversation_list()
    unread = [r for r in rows if r.get("has_unread") and r.get("hr_name")]
    result["checked"] = len(unread)
    processed = set()
    start = getattr(browser, "_chat_scan_cursor", 0) % max(1, len(unread))
    pending = unread[start:] + unread[:start]
    browser._chat_scan_cursor = (start + 3) % max(1, len(unread))
    for row in pending[:3]:
        name, company = row["hr_name"].strip(), row.get("company", "").strip()
        conv_id = get_or_create_conversation(None, name, company, row.get("job_title", ""))
        conv = get_conversation(conv_id)
        processed.add(conv_id)
        await sync_incoming(browser, conv, result)
    # 列表中的公司可直接补齐；岗位要打开右侧卡片读取，每轮最多补查一个。
    # 暂时找不到或卡片尚未加载时稍后重试，不把失败永久记成已完成。
    retry_at = getattr(browser, "_chat_metadata_retry_at", {})
    browser._chat_metadata_retry_at = retry_at
    now = time.monotonic()
    pending_metadata = []
    for conv in list_active_conversations(incoming_only=True):
        if conv["id"] in processed or (conv.get("hr_company") and conv.get("job_title")):
            continue
        matches = [r for r in rows if r.get("hr_name") == conv["hr_name"] and
                   (not conv.get("hr_company") or not r.get("company") or _same_company(r["company"], conv["hr_company"]))]
        if len(matches) == 1:
            row = matches[0]
            updated = update_conversation_job(conv["id"], hr_company=row.get("company", ""), job_title=row.get("job_title", ""))
            if any(updated.get(key) != conv.get(key) for key in ("hr_company", "job_title")):
                result["conversation_ids"].append(conv["id"])
            if not (updated.get("hr_company") and updated.get("job_title")) and retry_at.get(conv["id"], 0) <= now:
                pending_metadata.append((updated, row))
    if pending_metadata:
        conv, row = pending_metadata[0]
        retry_at[conv["id"]] = now + 30
        processed.add(conv["id"])
        await sync_incoming(browser, conv, result, opened=bool(row.get("is_active")), metadata_only=True)
        updated = get_conversation(conv["id"])
        if updated.get("hr_company") and updated.get("job_title"):
            retry_at.pop(conv["id"], None)
    # 网站会把当前会话的新来信直接标成已读，继续检查刚处理过的当前会话。
    current = browser._chat_current
    if current and current["id"] not in processed:
        active = [r for r in rows if r.get("is_active")]
        if active and not any(r.get("hr_name") == current["hr_name"] and
                              (not current.get("hr_company") or _same_company(r.get("company"), current["hr_company"]) or
                               (not r.get("company") and sum(row.get("hr_name") == current["hr_name"] for row in rows) == 1))
                              for r in active):
            browser._chat_current = None
        else:
            conv = get_conversation(current["id"])
            if conv:
                processed.add(conv["id"])
                # 没有可靠的当前行标识时重新定位，避免用户手动切会话后串聊。
                await sync_incoming(browser, conv, result, opened=bool(active))
    await sync_pending_locations(browser, result, processed)
    await sync_pending_resume(browser, result, processed)
    return result
