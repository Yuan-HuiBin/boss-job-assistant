"""记录简历/联系方式操作；结果不明确的动作留给本人核查。"""

import hashlib
import re

from ..core.database import get_db


def detect_requested_actions(text: str) -> set[str]:
    # 官方请求卡片后半段包含「或者发送 / 电话号码 / 微信号码」按钮，
    # 仅分析「您是否同意」前的请求正文，不能将替代选项当成招聘方另一个请求。
    card_end = re.search(r'[，,]?\s*(?:您|你)是否同意', text)
    if card_end and re.search(r'简历|微信|电话', text[:card_end.start()]):
        text = text[:card_end.start()]
    requested = set()
    patterns = {
        "resume": r'(发|看|传|投|给|请求|索要|获取|想要|需要|希望|send).{0,10}(简历|cv|resume)|(简历|cv|resume).{0,5}(发|看|传|投|给|send)',
        "wechat": r'加.{0,2}微信|微信.{0,2}聊|加.{0,2}vx|加.{0,2}v$|微信号|换.{0,2}微信|请求.{0,8}微信|(给|留|发|提供).{0,5}(微信|vx)',
        "phone": r'(给|留|交换|告诉|发|send).{0,4}(电话|手机)|(电话|手机).{0,2}(多少|号码|发|给|交换)',
    }
    for clause in re.split(r'[，,。；;!?！？\n]|但是|不过', text.lower()):
        if re.search(r'不用|不需要|不要|不必|无需|暂不|先别|别发|别加|别留|不方便', clause):
            continue
        for action, pattern in patterns.items():
            if re.search(pattern, clause, re.I):
                requested.add(action)
    return requested


def ensure_action_table():
    get_db().execute("""CREATE TABLE IF NOT EXISTS contact_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        trigger_hash TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'processing',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(conversation_id, action)
    )""")
    get_db().commit()


def action_conversation_ids(action: str) -> set[int]:
    """已提交、正在处理和结果不明的动作均不自动重发。"""
    ensure_action_table()
    return {row["conversation_id"] for row in get_db().execute(
        "SELECT conversation_id FROM contact_actions WHERE action=?", (action,)
    )}


def location_action_key(request_key: str) -> str:
    if not request_key:
        raise ValueError("缺少工作地点请求标识")
    return "location:" + hashlib.sha256(request_key.encode("utf-8")).hexdigest()


def location_action_recorded(conv_id: int, request_key: str) -> bool:
    ensure_action_table()
    return get_db().execute("SELECT 1 FROM contact_actions WHERE conversation_id=? AND action=?",
                            (conv_id, location_action_key(request_key))).fetchone() is not None


async def perform_action(conv_id: int, action: str, trigger: str, automation, hr_name: str = "", *, request_key: str = "") -> dict:
    if action not in {"resume", "wechat", "phone", "location"}:
        raise ValueError("未知聊天操作")
    # Location requests are deduplicated per card, so a later address can also be accepted.
    record_action = location_action_key(request_key) if action == "location" else action
    ensure_action_table()
    db = get_db()
    row = db.execute("SELECT * FROM contact_actions WHERE conversation_id=? AND action=?", (conv_id, record_action)).fetchone()
    if row:
        return {"status": row["status"], "duplicate": True, "message": "该会话已有操作记录，请在 BOSS 页面核查；不会重复发送"}
    trigger_hash = hashlib.sha256(trigger.encode("utf-8")).hexdigest()
    cursor = db.execute(
        "INSERT OR IGNORE INTO contact_actions (conversation_id,action,trigger_hash) VALUES (?,?,?)",
        (conv_id, record_action, trigger_hash),
    )
    db.commit()
    if not cursor.rowcount:
        return {"status": "processing", "duplicate": True, "message": "该操作正在执行"}
    try:
        if action == "resume":
            sent = await automation.send_resume()
        elif action == "wechat":
            sent = await automation.send_wechat(hr_name)
        elif action == "phone":
            sent = await automation.send_phone(hr_name)
        else:
            sent = await automation.accept_work_location(request_key)
        status = ("accepted" if action == "location" else "request_sent") if sent else "unconfirmed"
    except BaseException:
        db.execute("UPDATE contact_actions SET status='unconfirmed',updated_at=CURRENT_TIMESTAMP WHERE conversation_id=? AND action=?", (conv_id, record_action))
        db.commit()
        raise
    db.execute("UPDATE contact_actions SET status=?,updated_at=CURRENT_TIMESTAMP WHERE conversation_id=? AND action=?", (status, conv_id, record_action))
    db.commit()
    if action == "resume" and sent:
        from ..models.conversation import mark_resume_sent
        mark_resume_sent(conv_id)
    message = ("已确认简历附件发送成功" if action == "resume" else "已发出请求，对方接收情况请看 BOSS 会话") if sent else "未确认请求结果，请在 BOSS 页面手动核查"
    if action == "location":
        message = "已接受工作地点" if sent else "未确认工作地点接受结果，请在 BOSS 页面核查"
    return {"status": status, "duplicate": False, "message": message}
