"""
消息数据层。
从 boss_state.py 提取的消息相关函数。
"""

from collections import Counter
from datetime import datetime
from typing import List, Optional

from ..core.database import get_db, _row_to_dict, _rows_to_list


# ══════════════════════════════════════
#  Messages
# ══════════════════════════════════════


def add_message(
    conversation_id: int, sender: str, content: str, ai_generated: bool = False, delivery_status: str = ""
) -> int:
    db = get_db()
    # These calls record a send just confirmed by the browser, not imported history.
    sent_at = datetime.now().astimezone().isoformat(timespec="seconds") if sender == "me" else ""
    cur = db.execute(
        "INSERT INTO messages (conversation_id, sender, content, delivery_status, ai_generated, sent_at) VALUES (?, ?, ?, ?, ?, ?)",
        (conversation_id, sender, content, delivery_status, 1 if ai_generated else 0, sent_at),
    )
    db.commit()
    return cur.lastrowid


def get_messages(conversation_id: int, limit: int = 50) -> List[dict]:
    return _rows_to_list(
        get_db()
        .execute(
            "SELECT * FROM (SELECT * FROM messages WHERE conversation_id=? ORDER BY created_at DESC, id DESC LIMIT ?) ORDER BY created_at ASC, id ASC",
            (conversation_id, limit),
        )
        .fetchall()
    )


def get_recent_messages(conversation_id: int, limit: int = 5) -> List[dict]:
    return _rows_to_list(
        get_db()
        .execute(
            "SELECT * FROM messages WHERE conversation_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
            (conversation_id, limit),
        )
        .fetchall()
    )


def with_known_send_times(messages: List[dict], old_messages: List[dict]) -> List[dict]:
    """Keep confirmed absolute send times when BOSS omits per-message times."""
    old_counts = Counter((row["sender"], row["content"]) for row in old_messages)
    new_counts = Counter((msg.get("sender", "hr"), (msg.get("content") or "").strip()) for msg in messages)
    confirmed_times = {}
    for row in old_messages:
        key = (row["sender"], row["content"])
        if row["sender"] != "me" or old_counts[key] != 1 or new_counts[key] != 1:
            continue
        try:
            timestamp = datetime.fromisoformat(row["sent_at"] or "")
        except ValueError:
            continue
        # Only absolute, zoned times are safe to retain; relative BOSS labels can age.
        if timestamp.tzinfo is not None:
            confirmed_times[key] = row["sent_at"]
    return [
        {**msg, "sent_at": confirmed_times.get((msg.get("sender", "hr"), (msg.get("content") or "").strip()), "")}
        if not (msg.get("time") or msg.get("sent_at")) else msg
        for msg in messages
    ]


def replace_conversation_messages(conversation_id: int, messages: List[dict]):
    """用 BOSS 当前消息历史覆盖本地缓存，避免 Web 端展示过期或错会话内容。"""
    db = get_db()
    old_messages = [dict(row) for row in db.execute(
        "SELECT sender,content,ai_generated,sent_at FROM messages WHERE conversation_id=?", (conversation_id,)
    ).fetchall()]
    old_ai = {row["content"] for row in old_messages if row["ai_generated"]}
    messages = with_known_send_times(messages, old_messages)
    # 收集要插入的数据，先构建再批量操作，避免 DELETE 后 INSERT 失败导致数据丢失
    rows = []
    for msg in messages:
        sender = msg.get("sender", "hr")
        content = (msg.get("content") or "").strip()
        delivery_status = (msg.get("status") or msg.get("delivery_status") or "").strip()
        sent_at = (msg.get("time") or msg.get("sent_at") or "").strip()
        if not content:
            continue
        ai_generated = 1 if sender == "me" and content in old_ai else 0
        location_key = msg.get("location_request_key") or ""
        location_pending = int(bool(msg.get("location_pending"))) if location_key else None
        rows.append((conversation_id, sender, content, delivery_status, ai_generated, sent_at, location_key, location_pending))

    try:
        db.execute("DELETE FROM messages WHERE conversation_id=?", (conversation_id,))
        db.executemany(
            "INSERT INTO messages (conversation_id, sender, content, delivery_status, ai_generated, sent_at, location_request_key, location_pending) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise


def get_last_hr_message(conversation_id: int) -> Optional[dict]:
    return _row_to_dict(
        get_db()
        .execute(
            "SELECT * FROM messages WHERE conversation_id=? AND sender='hr' ORDER BY created_at DESC LIMIT 1",
            (conversation_id,),
        )
        .fetchone()
    )


def message_exists(conversation_id: int, content: str, sender: str) -> bool:
    row = (
        get_db()
        .execute(
            "SELECT id FROM messages WHERE conversation_id=? AND content=? AND sender=? ORDER BY created_at DESC LIMIT 1",
            (conversation_id, content, sender),
        )
        .fetchone()
    )
    return row is not None
