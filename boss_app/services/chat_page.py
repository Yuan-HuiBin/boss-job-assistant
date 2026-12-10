"""沟通页面就绪检测及不包含会话正文的诊断记录。"""

import logging
import time
from logging.handlers import RotatingFileHandler
from urllib.parse import urlsplit

from ..config import DATA_DIR
from .scraper import SECURITY_CHECK_MESSAGES


def record_event(event, *, url="", state="", detail=""):
    """仅记录页面路径、状态和错误类别，不记录 URL 参数或消息内容。"""
    logger = logging.getLogger("boss.chat_page")
    try:
        if not logger.handlers:
            directory = DATA_DIR / "runtime"
            directory.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(directory / "chat-monitor.log", maxBytes=256_000, backupCount=1, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
            logger.propagate = False
        parsed = urlsplit(url)
        logger.info("%s state=%s page=%s%s detail=%s", event, state, parsed.hostname or "", parsed.path, detail)
    except OSError:
        pass  # 诊断不可写不能影响监控。


async def page_status(browser):
    page = browser.page
    def result(state, message):
        if getattr(browser, "_chat_page_state", "") != state:
            record_event("page_state", url=page.url if page else "", state=state)
            browser._chat_page_state = state
        return {"state": state, "message": message}
    if page is None or page.is_closed():
        return result("closed", "沟通标签页已关闭，请重新开始监控")
    url = page.url
    parsed = urlsplit(url)
    security = browser._security_navigation_state(url)
    if security:
        return result(security, SECURITY_CHECK_MESSAGES[security] + " 请打开「后台沟通画面」，页面已保留")
    if browser._is_login_url(url):
        return result("login_required", "沟通页需要登录，请打开「后台沟通画面」完成登录")
    if not browser._is_boss_url(parsed) or parsed.path.rstrip("/") != "/web/geek/chat":
        return result("page_error", "沟通页未进入聊天页面，已保留，请打开「后台沟通画面」检查")
    try:
        if await browser._login_prompt_visible():
            return result("login_required", "沟通页需要登录，请打开「后台沟通画面」完成登录")
        signals = await page.evaluate("""() => {
            const visible = el => {
                const style = getComputedStyle(el);
                return el.getClientRects().length && style.visibility !== 'hidden' && style.opacity !== '0';
            };
            const shown = selectors => [...document.querySelectorAll(selectors)].filter(visible);
            const panels = shown('[role="dialog"], [role="alert"], [class*="verify"], [class*="captcha"], [class*="dialog"], [class*="modal"], [class*="popup"], .toast')
                .filter(el => !el.closest('.message-item, [class*="message-item"], .user-list, [class^="user-list_"]')
                    && !el.querySelector('.message-list, .user-list, [class^="user-list_"]'));
            const warning = panels.map(el => el.innerText || '').join(' ');
            const body = document.body?.innerText || '';
            const skeleton = shown('[class*="skeleton"], [class*="Skeleton"]').length > 0;
            const rows = shown('.user-list .name-text, [class^="user-list_"] .name-text, .friend-content .name-text, [class*="session-item"] .name-text');
            const empty = /暂无联系人|暂无消息|还没有沟通|暂无沟通|没有联系人|暂无聊天|与您进行过沟通的\\s*Boss\\s*都会在左侧列表中显示/i.test(body);
            return {
                verification: /安全验证|滑动验证|请完成验证|拖动滑块/.test(warning) ||
                    (!rows.length && body.length < 200 && /安全验证|滑动验证|请完成验证/.test(body)),
                restricted: /账号异常|限制使用|账号冻结|操作太频繁|稍后再试|休息一下/.test(warning),
                skeleton,
                ready: !skeleton && (rows.length > 0 || empty)
            };
        }""")
        if page.url != url:
            return result("loading", "沟通页正在跳转，标签页已保留")
        if signals["verification"]:
            return result("verification_required", "沟通页需要本人完成安全验证，请打开「后台沟通画面」")
        if signals["restricted"]:
            return result("restricted", "沟通页显示账号或操作频率提示，请打开「后台沟通画面」检查")
        if signals["ready"]:
            browser.last_page_error = ""
            return result("ready", "正在检查招聘方新消息")
    except Exception as exc:
        record_event("state_read_failed", url=url, detail=type(exc).__name__)
    waited = time.monotonic() - getattr(browser, "_chat_opened_at", time.monotonic())
    message = "聊天列表仍在加载，标签页已保留；可在该页检查网络或验证提示" if waited >= 30 else "等待聊天列表加载，标签页保持打开"
    return result("loading", message)
