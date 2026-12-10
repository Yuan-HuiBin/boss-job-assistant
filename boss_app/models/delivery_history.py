"""按 BOSS 职位 ID 持久化查重，追踪参数、重启和回收站均不影响。"""

from urllib.parse import urljoin, urlsplit

from ..core.database import get_db


def job_key(url: str) -> str:
    parsed = urlsplit(urljoin("https://www.zhipin.com", url))
    if parsed.scheme != "https" or parsed.hostname not in {"www.zhipin.com", "zhipin.com"}:
        return ""
    path = parsed.path.rstrip("/")
    return path if path.startswith("/job_detail/") and path.endswith(".html") else ""


def delivery_block_reason(url: str) -> str:
    key = job_key(url)
    if not key:
        return "岗位链接无效"
    db = get_db()
    attempt = db.execute("SELECT state FROM job_delivery_attempts WHERE job_key=?", (key,)).fetchone()
    if attempt:
        if attempt["state"] == "confirmed":
            return "此前已投递或沟通过，不重复投递"
        return "此前已尝试投递，发送结果待核查，避免重复投递"
    # 包含软删除记录以及带不同跟踪参数的历史 URL。
    rows = db.execute("SELECT job_url, status, greeting_sent_at FROM applications WHERE instr(job_url, ?) > 0", (key,)).fetchall()
    for row in rows:
        if job_key(row["job_url"]) == key and (row["status"] == "applied" or row["greeting_sent_at"]):
            return "本地历史显示已投递，不重复投递"
    return ""


def find_application_by_job_key(url: str) -> dict | None:
    key = job_key(url)
    if not key:
        return None
    rows = get_db().execute("""SELECT * FROM applications
                               WHERE instr(job_url, ?) > 0 AND deleted_at IS NULL ORDER BY id""", (key,)).fetchall()
    return next((dict(row) for row in rows if job_key(row["job_url"]) == key), None)


def claim_delivery(url: str, application_id: int | None = None) -> bool:
    """在点击之前原子占用岗位；异常/崩溃后的 pending 也禁止自动重发。"""
    key = job_key(url)
    if not key or delivery_block_reason(url):
        return False
    db = get_db()
    result = db.execute("INSERT OR IGNORE INTO job_delivery_attempts (job_key, state, application_id) VALUES (?, 'pending', ?)",
                        (key, application_id))
    db.commit()
    return result.rowcount == 1


def confirm_delivery(url: str, application_id: int | None = None) -> None:
    key = job_key(url)
    if not key:
        return
    db = get_db()
    db.execute("""INSERT INTO job_delivery_attempts (job_key, state, application_id) VALUES (?, 'confirmed', ?)
                  ON CONFLICT(job_key) DO UPDATE SET state='confirmed',
                  application_id=COALESCE(excluded.application_id, application_id), updated_at=CURRENT_TIMESTAMP""",
               (key, application_id))
    db.commit()
