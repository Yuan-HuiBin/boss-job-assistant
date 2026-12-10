"""会话 & 聊天相关 API 路由。

包含会话列表、消息查看/同步/发送、自动回复开关、微信号交换记录等接口。
"""

import asyncio
from typing import List

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..core.websocket import ws_manager
from ..models.conversation import (
    get_or_create_conversation,
    get_conversation,
    list_active_conversations,
    update_conversation_last_message,
    update_conversation_status,
    set_auto_reply,
    get_wechat_exchanges,
)
from ..models.message import (
    add_message,
    get_messages,
    replace_conversation_messages,
)
from ..core import state

router = APIRouter()


# ══════════════════════════════════════
#  Helpers
# ══════════════════════════════════════


def _clean_messages_for_web(messages: List[dict]) -> List[dict]:
    """清理 BOSS DOM 里混入的已读/送达状态，保持 Web 端只展示聊天正文。"""
    cleaned = []
    status_words = ("已读", "未读", "送达", "发送失败", "已发送")
    for msg in messages:
        item = dict(msg)
        content = (item.get("content") or "").strip()
        for word in status_words:
            if content.startswith(word):
                content = content[len(word) :].strip()
            if content.endswith(word):
                content = content[: -len(word)].strip()
        item["content"] = content
        # sender → role 映射：前端使用 role 字段
        sender = item.get("sender", "hr")
        if sender == "me":
            item["role"] = "ai" if item.get("ai_generated") else "user"
        else:
            item["role"] = "hr"
        if content:
            cleaned.append(item)
    return cleaned


# ══════════════════════════════════════
#  Pydantic Models
# ══════════════════════════════════════


class SendMessageRequest(BaseModel):
    content: str


# ══════════════════════════════════════
#  会话列表 & 详情
# ══════════════════════════════════════


@router.get("/api/wechat-exchanges")
def list_wechat_exchanges():
    """返回所有已获取到 HR 微信号的会话。"""
    records = get_wechat_exchanges()
    return {"exchanges": records}


@router.get("/api/conversations")
def list_conversations(incoming_only: bool = False):
    convs = list_active_conversations(incoming_only=incoming_only)
    return {"conversations": convs}


@router.get("/api/conversations/{conv_id}")
def get_conversation_detail(conv_id: int):
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    messages = _clean_messages_for_web(get_messages(conv_id, 100))
    from ..services.contact_actions import ensure_action_table
    from ..core.database import get_db
    ensure_action_table()
    actions = [dict(row) for row in get_db().execute(
        "SELECT action,status,updated_at FROM contact_actions WHERE conversation_id=? ORDER BY id", (conv_id,)
    ).fetchall()]
    return {"conversation": conv, "messages": messages, "actions": actions}


@router.get("/api/conversations/{conv_id}/messages")
def get_conversation_messages(conv_id: int, limit: int = 50):
    # 这个接口被前端频繁轮询，必须只读本地缓存，不能每次都控制浏览器。
    limit = min(max(limit, 1), 200)
    return {"messages": _clean_messages_for_web(get_messages(conv_id, limit))}


@router.post("/api/conversations/{conv_id}/sync")
async def sync_conversation_messages(conv_id: int):
    """按需从当前 BOSS 浏览器会话同步一次消息。"""
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    if not state.automation or state.automation.page is None:
        return {
            "success": False,
            "message": "浏览器未启动",
            "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
        }

    hr_name = conv.get("hr_name", "")
    if not hr_name:
        raise HTTPException(status_code=400, detail="会话缺少HR姓名")

    sync_lock = state.chat_sync_lock
    if sync_lock is None:
        sync_lock = asyncio.Lock()
        state.chat_sync_lock = sync_lock
    if sync_lock.locked():
        return {
            "success": False,
            "message": "浏览器正忙，先显示缓存",
            "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
        }

    try:
        async with sync_lock:
            chat = await state.automation.get_chat_automation()
            chat._chat_current = None
            opened = await asyncio.wait_for(chat.open_conversation_by_name(hr_name, conv.get("hr_company", "")), timeout=8)
            if not opened:
                return {
                    "success": False,
                    "message": f"无法打开 {hr_name} 的会话",
                    "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
                }

            chat._chat_current = conv
            from ..services.chat_metadata import sync_conversation_metadata
            conv, _ = await sync_conversation_metadata(chat, conv)
            chat._chat_current = conv
            if conv is None:
                raise HTTPException(status_code=409, detail="网页当前招聘方与所选会话不一致，请稍后同步")
            live_messages = await asyncio.wait_for(chat.read_visible_messages(), timeout=5)
            if live_messages:
                # 比较完整正文，不能把开头相同、楼层/门牌不同的地址合并。
                seen_keys = set()
                deduped = []
                for msg in live_messages:
                    key = (msg.get("sender", ""), msg.get("content") or "", msg.get("location_request_key") or "")
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    deduped.append(msg)
                replace_conversation_messages(conv_id, deduped)
                last = live_messages[-1]
                update_conversation_last_message(conv_id, last.get("content", ""), last.get("sender", "hr"))
    except asyncio.TimeoutError:
        return {
            "success": False,
            "message": "同步超时，先显示缓存",
            "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
        }

    return {
        "success": True,
        "conversation": get_conversation(conv_id),
        "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
    }


@router.post("/api/conversations/{conv_id}/send")
async def send_manual_message(conv_id: int, req: SendMessageRequest):
    if not state.automation:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    hr_name = conv.get("hr_name", "")
    if not hr_name:
        raise HTTPException(status_code=400, detail="会话缺少HR姓名")

    # 获取或创建同步锁
    sync_lock = state.chat_sync_lock
    if sync_lock is None:
        sync_lock = asyncio.Lock()
        state.chat_sync_lock = sync_lock

    try:
        async with sync_lock:
            # 先打开对应会话
            chat = await state.automation.get_chat_automation()
            chat._chat_current = None
            opened = await asyncio.wait_for(chat.open_conversation_by_name(hr_name, conv.get("hr_company", "")), timeout=8)
            if not opened:
                raise HTTPException(status_code=500, detail=f"无法在浏览器中打开 {hr_name} 的会话")

            chat._chat_current = conv
            # 慢速输入每字约 40ms，另留定位、读取和等待回执的时间。
            send_timeout = max(20, len(req.content) * 0.04 + 15)
            browser_ok = await asyncio.wait_for(chat.send_message(req.content, False), timeout=send_timeout)
            if not browser_ok:
                raise HTTPException(status_code=500, detail="浏览器未确认消息送达，请同步查看 BOSS 会话")
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="浏览器操作超时，消息发送结果待确认，请同步查看 BOSS 会话")

    add_message(conv_id, "me", req.content, ai_generated=False, delivery_status="已发送")
    update_conversation_last_message(conv_id, req.content, "me")
    await ws_manager.broadcast(
        {
            "type": "manual_message_sent",
            "conversation_id": conv_id,
        }
    )
    return {"success": True, "browser_sent": browser_ok}


@router.post("/api/conversations/{conv_id}/open")
async def open_conversation_in_browser(conv_id: int):
    """在浏览器中打开对应会话。"""
    if not state.automation:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    hr_name = conv.get("hr_name", "")
    if not hr_name:
        raise HTTPException(status_code=400, detail="会话缺少HR姓名")
    async with state.chat_sync_lock:
        chat = await state.automation.get_chat_automation()
        chat._chat_current = None
        success = await chat.open_conversation_by_name(hr_name, conv.get("hr_company", ""))
        if success:
            chat._chat_current = conv
    return {
        "success": success,
        "message": f"已在后台打开 {hr_name} 的会话" if success else "打开失败",
    }


@router.post("/api/conversations/{conv_id}/pause")
async def pause_auto_reply(conv_id: int):
    set_auto_reply(conv_id, False)
    await ws_manager.broadcast(
        {
            "type": "auto_reply_toggled",
            "conversation_id": conv_id,
            "enabled": False,
        }
    )
    return {"status": "ok"}


@router.post("/api/conversations/{conv_id}/resume")
async def resume_auto_reply(conv_id: int):
    set_auto_reply(conv_id, True)
    update_conversation_status(conv_id, "active")
    await ws_manager.broadcast(
        {
            "type": "auto_reply_toggled",
            "conversation_id": conv_id,
            "enabled": True,
        }
    )
    return {"status": "ok"}


@router.get("/api/debug/dom-structure")
async def debug_dom_structure():
    """调试：返回 BOSS 聊天页面的 DOM 结构，用于定位消息元素选择器。"""
    if not state.automation or state.automation.page is None:
        return {"error": "浏览器未启动"}
    try:
        async with state.chat_sync_lock:
            chat = await state.automation.get_chat_automation()
            info = await chat.page.evaluate("""() => {
            const vw = window.innerWidth;
            const chatArea = document.querySelector('[class*="chat-content"], [class*="message-list"], [class*="chat-window"], .chat-conversation');
            const items = document.querySelectorAll('li, [class*="message-item"], [class*="chat-item"], [class*="msg-item"]');
            const sample = [];
            let count = 0;
            for (const el of items) {
                if (count >= 10) break;
                const r = el.getBoundingClientRect();
                if (r.width < 50 || r.height < 10) continue;
                if (r.left + r.width / 2 < vw * 0.3) continue;
                const cls = el.className || '';
                const parentCls = el.parentElement?.className || '';
                const gpCls = el.parentElement?.parentElement?.className || '';
                const text = (el.innerText || '').substring(0, 80);
                const style = getComputedStyle(el);
                const pStyle = el.parentElement ? getComputedStyle(el.parentElement) : {};
                sample.push({
                    tag: el.tagName,
                    cls: cls.substring(0, 120),
                    parentCls: parentCls.substring(0, 120),
                    gpCls: gpCls.substring(0, 120),
                    textAlign: style.textAlign,
                    justifyContent: style.justifyContent,
                    parentJustify: pStyle.justifyContent || '',
                    left: Math.round(r.left),
                    right: Math.round(r.right),
                    center: Math.round(r.left + r.width / 2),
                    vw: vw,
                    text: text
                });
                count++;
            }
            return {
                chatContainerCls: chatArea ? chatArea.className : 'NOT FOUND',
                totalItems: items.length,
                sample: sample
            };
        }""")
        return info
    except Exception as e:
        return {"error": str(e)}
