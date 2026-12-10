"""
会话数据层。
从 boss_state.py 提取的会话相关函数。
"""

import re
from typing import List, Optional

from ..core.database import get_db, _row_to_dict, _rows_to_list


# ══════════════════════════════════════
#  Conversations
# ══════════════════════════════════════


def get_or_create_conversation(application_id: int, hr_name: str, hr_company: str, job_title: str) -> int:
    db = get_db()
    if application_id:
        row = db.execute("SELECT id FROM conversations WHERE application_id=?", (application_id,)).fetchone()
        if row:
            update_conversation_job(row["id"], hr_company=hr_company, job_title=job_title)
            return row["id"]
    # 按 HR 名字查重（精确匹配，去空白）
    name = hr_name.strip() if hr_name else ""
    if name:
        rows = db.execute("SELECT id, hr_company FROM conversations WHERE hr_name=? AND status!='closed'", (name,)).fetchall()
        matches = [r for r in rows if (r["hr_company"] or "") == (hr_company or "") or
                   _same_company(r["hr_company"], hr_company)]
        row = matches[0] if len(matches) == 1 else None
        if row is None and not hr_company and len(rows) == 1:
            row = rows[0]
        if row is None and hr_company and len(rows) == 1 and not rows[0]["hr_company"]:
            row = rows[0]
        if row:
            update_conversation_job(row["id"], hr_company=hr_company, job_title=job_title)
            return row["id"]
    cur = db.execute(
        """INSERT INTO conversations (application_id, hr_name, hr_company, job_title)
           VALUES (?, ?, ?, ?)""",
        (application_id, name, hr_company, job_title),
    )
    db.commit()
    return cur.lastrowid


def get_conversation(conv_id: int) -> Optional[dict]:
    row = get_db().execute(_CONVERSATION_SELECT + " WHERE c.id=?", (conv_id,)).fetchone()
    return _with_job(row) if row else None


_CONVERSATION_SELECT = """SELECT c.*, a.company AS linked_company, a.job_title AS linked_job_title,
    a.job_url AS linked_job_url, a.salary AS linked_salary, a.city AS linked_city
    FROM conversations c LEFT JOIN applications a ON a.id=c.application_id"""


def _with_job(row):
    conv = dict(row)
    for field, source in (("hr_company", "company"), ("job_title", "job_title"),
                          ("job_url", "job_url"), ("salary", "salary"), ("city", "city")):
        fallback = conv.pop("linked_" + source)
        conv[field] = conv.get(field) or fallback or ""
    return conv


def _normalized(value):
    return re.sub(r"\s+", "", value or "").replace("（", "(").replace("）", ")").casefold()


def _same_company(first, second):
    first, second = _normalized(first), _normalized(second)
    if not first or not second:
        return False
    if first == second:
        return True
    for short, full in ((first, second), (second, first)):
        prefix = re.sub(r"(?:\.{3}|…+)$", "", short)
        if prefix != short and len(prefix) >= 4 and full.startswith(prefix):
            return True
    return False


def update_conversation_job(conv_id: int, *, hr_company="", job_title="", job_url="", salary="", city=""):
    """回填页面确认的岗位信息，只按职位链接或唯一的公司+岗位关联本机记录。"""
    from .delivery_history import job_key, find_application_by_job_key

    current = get_conversation(conv_id)
    if not current:
        return None
    incoming = {key: (value or "").strip() for key, value in {
        "hr_company": hr_company, "job_title": job_title, "job_url": job_url,
        "salary": salary, "city": city,
    }.items()}
    if not job_key(incoming["job_url"]):
        incoming["job_url"] = ""
    values = {key: incoming[key] or current.get(key, "") for key in incoming}
    # 截断的公司名不覆盖已经读到的完整名称。
    if _same_company(incoming["hr_company"], current["hr_company"]) and len(current["hr_company"]) > len(incoming["hr_company"]):
        values["hr_company"] = current["hr_company"]
    changed_job = bool(incoming["job_title"] and current["job_title"] and
                       _normalized(incoming["job_title"]) != _normalized(current["job_title"]))
    changed_job |= bool(incoming["job_url"] and current["job_url"] and
                        job_key(incoming["job_url"]) != job_key(current["job_url"]))
    if changed_job:
        for key in ("job_url", "salary", "city"):
            values[key] = incoming[key]
    matched = find_application_by_job_key(values["job_url"]) if values["job_url"] else None
    if matched is None and values["hr_company"] and values["job_title"]:
        matches = [dict(row) for row in get_db().execute("SELECT * FROM applications WHERE deleted_at IS NULL")
                   if _normalized(row["job_title"]) == _normalized(values["job_title"]) and
                   _same_company(row["company"], values["hr_company"]) and
                   (not values["city"] or not row["city"] or _normalized(row["city"]) == _normalized(values["city"]))]
        if len(matches) == 1:
            matched = matches[0]
    application_id = matched["id"] if matched else None if changed_job else current["application_id"]
    if matched:
        for key, source in (("hr_company", "company"), ("job_title", "job_title"),
                            ("job_url", "job_url"), ("salary", "salary"), ("city", "city")):
            values[key] = values[key] or matched.get(source) or ""
        if _same_company(values["hr_company"], matched["company"]) and len(matched["company"]) > len(values["hr_company"]):
            values["hr_company"] = matched["company"]
    values["application_id"] = application_id
    changes = {key: value for key, value in values.items() if value != current.get(key)}
    if changes:
        db = get_db()
        db.execute("UPDATE conversations SET " + ", ".join(f"{key}=?" for key in changes) +
                   ", updated_at=CURRENT_TIMESTAMP WHERE id=?", (*changes.values(), conv_id))
        db.commit()
    return get_conversation(conv_id)


def list_active_conversations(limit: int = 200, incoming_only: bool = False) -> List[dict]:
    incoming = " AND EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id=c.id AND m.sender='hr')" if incoming_only else ""
    return [_with_job(row) for row in get_db().execute(
        _CONVERSATION_SELECT + " WHERE c.status!='closed'" + incoming +
        " ORDER BY c.updated_at DESC, c.id DESC LIMIT ?", (limit,)).fetchall()]


def find_conversation_by_hr_name(hr_name: str) -> Optional[dict]:
    return _row_to_dict(
        get_db()
        .execute(
            "SELECT * FROM conversations WHERE hr_name=? ORDER BY updated_at DESC LIMIT 1",
            (hr_name,),
        )
        .fetchone()
    )


def update_conversation_last_message(conv_id: int, text: str, sender: str, unread_delta: int = 0):
    db = get_db()
    db.execute(
        """UPDATE conversations SET last_message_text=?, last_message_from=?,
           last_message_at=CURRENT_TIMESTAMP, unread_count=MAX(0, unread_count+?),
           updated_at=CURRENT_TIMESTAMP WHERE id=?""",
        (text[:200], sender, unread_delta, conv_id),
    )
    db.commit()


def update_conversation_status(conv_id: int, status: str):
    get_db().execute(
        "UPDATE conversations SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (status, conv_id),
    )
    get_db().commit()


def update_conversation_interest(conv_id: int, level: str, emotion: str = "", dialogue_stage: str = ""):
    fields, vals = {}, {}
    if level:
        vals["interest_level"] = level
    if emotion:
        vals["emotion"] = emotion
    if dialogue_stage:
        vals["dialogue_stage"] = dialogue_stage
    if not vals:
        return
    db = get_db()
    sets = ", ".join(f"{k}=?" for k in vals)
    params = list(vals.values()) + [conv_id]
    db.execute(f"UPDATE conversations SET {sets}, updated_at=CURRENT_TIMESTAMP WHERE id=?", params)
    db.commit()


def update_conversation_wechat(conv_id: int, wechat_id: str):
    get_db().execute(
        "UPDATE conversations SET hr_wechat=?, wechat_shared_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (wechat_id, conv_id),
    )
    get_db().commit()


def mark_resume_sent(conv_id: int):
    get_db().execute("UPDATE conversations SET resume_sent=1, updated_at=CURRENT_TIMESTAMP WHERE id=?", (conv_id,))
    get_db().commit()


def mark_phone_shared(conv_id: int):
    get_db().execute("UPDATE conversations SET phone_shared=1, updated_at=CURRENT_TIMESTAMP WHERE id=?", (conv_id,))
    get_db().commit()


def get_wechat_exchanges(limit: int = 200) -> List[dict]:
    """返回所有已获取到微信号的会话，包含岗位详情。"""
    return _rows_to_list(
        get_db()
        .execute(
            """SELECT c.id, c.hr_name, c.hr_company, c.job_title, c.hr_wechat,
                      c.wechat_shared_at, c.interest_level,
                      a.city, a.salary, a.experience, a.education, a.description
               FROM conversations c
               LEFT JOIN applications a ON c.application_id = a.id
               WHERE c.hr_wechat IS NOT NULL AND c.hr_wechat != ''
               ORDER BY c.wechat_shared_at DESC
               LIMIT ?""",
            (limit,),
        )
        .fetchall()
    )


def set_auto_reply(conv_id: int, enabled: bool):
    get_db().execute(
        "UPDATE conversations SET auto_reply_enabled=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (1 if enabled else 0, conv_id),
    )
    get_db().commit()
