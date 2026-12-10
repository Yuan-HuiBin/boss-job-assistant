"""
BossAutomation — 继承 BossScraper，增加点击/输入/聊天等交互能力。
服务层 (Service Layer) — 从 boss_automation.py 提取。
"""

import asyncio
import json
import random
import re
import time
from urllib.parse import urlsplit
from typing import Optional, List

from playwright.async_api import Locator, TimeoutError as PlaywrightTimeoutError

from .scraper import BossScraper, BrowserSessionError, async_pause, decode_salary, STATE_FILE
from .chat_metadata import read_row_metadata
from .chat_location import READ_LOCATION_JS
from ..config import MAX_DAILY_APPLY_LIMIT
from ..core.database import get_active_resume
from ..models.settings import get_setting as _get_setting, get_daily_apply_limit
from ..models.delivery_history import delivery_block_reason, claim_delivery, confirm_delivery, find_application_by_job_key


def _get_resume_summary() -> str:
    from .career import current_resume_text
    from boss_app.models.settings import get_setting
    text, _ = current_resume_text()
    preferences = get_setting("career_preferences", "")
    prefix = f"本人明确偏好（不是已有经历）：{preferences}\n\n" if preferences else ""
    return prefix + text[:6000]


def _keywords_match(job_title: str, job_desc: str, search_keywords: str) -> bool:
    """检查岗位是否匹配搜索关键词。过滤通用词，支持子串拆分匹配。"""
    if not search_keywords or not search_keywords.strip():
        return True

    title_lower = (job_title or "").lower()
    desc_lower = (job_desc or "").lower()
    combined = title_lower + " " + desc_lower

    raw_keywords = [k.strip().lower() for k in re.split(r'[,，、\s]+', search_keywords) if k.strip()]
    generic_words = {"实习", "实习生", "岗位", "招聘", "工程师", "开发", "应届", "兼职", "全职"}
    core_keywords = [k for k in raw_keywords if len(k) >= 2 and k not in generic_words]

    if not core_keywords:
        return True

    for kw in core_keywords:
        if kw in combined:
            return True

    # 拆分长关键词为子串再匹配
    for kw in core_keywords:
        if len(kw) >= 4:
            parts = re.findall(r'[a-z]+', kw)
            cleaned = re.sub(r'实习|生|岗位|招聘|应届|兼职|全职', '', kw)
            cn_parts = re.findall(r'[一-鿿]{2,}', cleaned)
            parts.extend(cn_parts)
            for part in parts:
                if len(part) >= 2 and part not in generic_words and part in combined:
                    return True

    return False


def check_job_match(job_data: dict, overrides: dict = None) -> tuple[bool, str]:
    """检查岗位是否匹配用户的期望条件。

    Args:
        job_data: 岗位数据
        overrides: 可选覆盖参数，优先于设置。支持 experience_min, experience_max, salary_min, salary_max

    返回 (is_match, reason)
    """
    from ..models.settings import get_setting
    overrides = overrides or {}

    # 获取用户设置（带容错），overrides 优先
    try:
        exp_min = int(overrides.get("experience_min") or get_setting("experience_min", "0"))
    except (ValueError, TypeError):
        exp_min = 0
    try:
        exp_max = int(overrides.get("experience_max") or get_setting("experience_max", "99"))
    except (ValueError, TypeError):
        exp_max = 99
    try:
        salary_min = float(overrides.get("salary_min") or get_setting("salary_min", "0") or "0")
    except (ValueError, TypeError):
        salary_min = 0
    try:
        salary_max = float(overrides.get("salary_max") or get_setting("salary_max", "999") or "999")
    except (ValueError, TypeError):
        salary_max = 999
    salary_unit = get_setting("salary_unit", "K")

    # 检查岗位标题是否包含关键词（可选过滤）
    search_keywords = get_setting("search_keywords", "")
    if search_keywords:
        job_title = job_data.get("title", "") or job_data.get("job_title", "")
        job_desc = (job_data.get("description") or "")[:500]
        if not _keywords_match(job_title, job_desc, search_keywords):
            return False, "关键词不匹配: 岗位标题不含搜索关键词"

    # 检查经验要求
    experience = job_data.get("experience", "")
    if experience:
        # 解析经验要求，如"1-3年"、"应届生"、"经验不限"
        exp_match = re.search(r"(\d+)\s*[-~]\s*(\d+)\s*年", experience)
        if exp_match:
            job_exp_min = int(exp_match.group(1))
            job_exp_max = int(exp_match.group(2))
            # 用户经验范围与岗位要求不匹配
            if exp_max < job_exp_min or exp_min > job_exp_max:
                return False, f"经验不匹配: 岗位要求{experience}, 用户期望{exp_min}-{exp_max}年"
        elif "应届" in experience or "经验不限" in experience:
            pass  # 应届生可以投递
        elif "年以上" in experience:
            exp_year_match = re.search(r"(\d+)\s*年以上", experience)
            if exp_year_match:
                job_exp_min = int(exp_year_match.group(1))
                if exp_max < job_exp_min:
                    return False, f"经验不匹配: 岗位要求{experience}, 用户期望{exp_min}-{exp_max}年"

    # 检查薪资范围
    salary = job_data.get("salary", "")
    if not salary:
        return False, "薪资未知: 岗位无薪资信息"
    salary_decoded = decode_salary(salary)
    # 解析薪资，如"15-25K"、"200-300元/天"
    salary_match = re.search(r"(\d+)\s*[-~]\s*(\d+)\s*([Kk]|元/天|元/月)?", salary_decoded)
    if salary_match:
        job_salary_min = float(salary_match.group(1))
        job_salary_max = float(salary_match.group(2))
        job_unit = salary_match.group(3) or "K"

        # 日薪岗位（元/天）直接保留，不过滤
        if job_unit == "元/天":
            return True, "匹配（日薪）"

        # 月薪岗位（K）按用户设置范围过滤
        if job_unit == "K" and salary_unit == "K":
            if job_salary_min > salary_max or job_salary_max < salary_min:
                return False, f"薪资不匹配: 岗位{salary}, 用户期望{salary_min}-{salary_max}{salary_unit}"

    return True, "匹配"
from ..core.database import init_db, get_db
from ..models.application import (
    add_application,
    get_application_by_url,
    update_application_status,
    get_today_application_count,
    get_application,
)
from ..models.conversation import (
    get_or_create_conversation,
    get_conversation,
    list_active_conversations,
    find_conversation_by_hr_name,
    update_conversation_last_message,
    update_conversation_status,
    update_conversation_interest,
    update_conversation_wechat,
    mark_resume_sent,
    mark_phone_shared,
)
from ..models.message import (
    add_message,
    get_messages,
    get_recent_messages,
    replace_conversation_messages,
    message_exists,
)
from ..models.settings import (
    get_setting,
    increment_daily_stat,
    get_today_auto_reply_count,
    get_daily_stats,
)

# ── 选择器配置（BOSS UI 改版时只改这里，也可通过设置表覆盖）──
SELECTORS = {
    "apply_button": [
        'button:has-text("立即沟通")',
        'a:has-text("立即沟通")',
        'button:has-text("立即投递")',
        'a:has-text("立即投递")',
        'button:has-text("投递简历")',
        'a:has-text("投递简历")',
        '[class*="btn-chat"]',
        '[class*="start-chat"]',
        '[class*="btn-start"]',
        'span:has-text("立即沟通")',
        'div:has-text("立即沟通")',
    ],
    "chat_input": [
        '.startchat-dialog textarea.input-area',
        'textarea[placeholder="请简短描述您的问题"]',
        "#chat-input",
        'div[contenteditable="true"]',
        '[class*="chat-input"]',
        '[placeholder*="请输入"]',
    ],
    "chat_send_button": [
        '.startchat-dialog .send-message:not(.disable)',
        'button[type="send"]',
        ".btn-send",
        'button:has-text("发送")',
        'button[class*="send"]',
    ],
    "conversation_items": [
        '[class^="user-list_"] li',
        '.user-list li',
        'li[role="listitem"]',
        ".friend-content",
        '[class*="chat-item"]',
    ],
    "message_items_in_chat": [
        "li.message-item",
        'li[class*="message-item"]',
        '[class*="message-item"]',
    ],
    "unread_badge": [
        '[class*="unread"]',
        '[class*="badge"]',
        ".red-dot",
    ],
    "greeting_dialog_close": [
        'button[class*="close"]',
        '[class*="dialog-close"]',
        'span:has-text("×")',
        '[class*="modal-close"]',
        'svg[class*="close"]',
    ],
    "resume_attach_btn": [
        'div.toolbar-btn:has-text("发简历")',
        'div:has-text("发简历")',
        'button:has-text("发简历")',
        'span:has-text("发简历")',
    ],
    "resume_confirm_btn": [
        ".btn-sure-v2.btn-confirm",
        ".choose-resume-dialog .btn-confirm",
        'button:has-text("发送")',
        '.boss-popup__content button:has-text("发送")',
    ],
    "wechat_share_btn": [
        ".btn-weixin",
        'div:has-text("换微信")',
        'span:has-text("换微信")',
        '[class*="btn-weixin"]',
    ],
    "phone_share_btn": [
        ".btn-contact",
        'div:has-text("换电话")',
        'span:has-text("换电话")',
        '[class*="btn-contact"]',
    ],
    "back_to_list": [
        '[class*="back"]',
        'span:has-text("返回")',
        'button:has-text("返回")',
        'a[href*="/chat"]',
    ],
}


def _merge_selectors():
    """合并 settings 表中的选择器覆盖。"""
    try:
        raw = get_setting("selector_overrides", "")
        if raw:
            overrides = json.loads(raw)
            for k, v in overrides.items():
                if k in SELECTORS and isinstance(v, list) and len(v) > 0:
                    SELECTORS[k] = v
    except Exception:
        pass


_merge_selectors()

# ── 绝对上限 ──
MAX_APPLY_PER_DAY = MAX_DAILY_APPLY_LIMIT
MAX_AUTO_REPLY_PER_DAY = 200


class BossAutomation(BossScraper):
    """在 BossScraper 基础上增加交互能力"""

    def __init__(self, headless=False):
        super().__init__(headless)
        init_db()
        self._last_click_time = 0.0  # 防抖：记录上次点击时间
        self._chat_automation = None
        self._shared_context = False
        self._chat_current = None
        self._chat_snapshot = ()
        self.page_safety_error = ""

    async def get_chat_automation(self):
        """共享账号登录态，但使用独立页面和独立的交互状态。调用方持沟通锁。"""
        if self._shared_context:
            return self
        if self._ctx is None or self.page is None or self.page.is_closed():
            raise RuntimeError("请先启动助手浏览器并登录")
        chat = self._chat_automation
        if chat is not None and chat.page is not None and not chat.page.is_closed():
            return chat
        chat = BossAutomation(headless=self.headless)
        chat._shared_context = True
        chat._ctx = self._ctx
        chat.browser_channel = self.browser_channel
        chat._chat_opened_at = time.monotonic()
        chat.page = await self.new_background_page()
        chat.page.set_default_timeout(5000)
        chat.page.set_default_navigation_timeout(20000)
        chat.page.on("framenavigated", chat._record_security_redirect)
        chat.page.on("close", lambda: chat._record_chat_event("page_closed"))
        chat.page.on("response", chat._record_chat_response)
        chat.page.on("requestfailed", chat._record_chat_request_failure)
        self._chat_automation = chat
        chat._record_chat_event("page_opened")
        try:
            if not await chat.navigate_to_chat(filter_type="all"):
                chat._record_chat_event("startup_waiting")
        except Exception as exc:
            chat.last_page_error = f"沟通页暂未就绪（{type(exc).__name__}），标签页已保留"
            chat._record_chat_event("startup_failed", detail=type(exc).__name__)
        return chat

    def _record_chat_event(self, event, *, detail=""):
        from .chat_page import record_event
        record_event(event, url=self.page.url if self.page else "", detail=detail)

    def _record_chat_response(self, response):
        from .chat_page import record_event
        parsed = urlsplit(response.url)
        if self._is_boss_url(parsed) and response.status >= 400 and response.request.resource_type in {"document", "xhr", "fetch"}:
            record_event("http_error", url=response.url, detail=str(response.status))

    def _record_chat_request_failure(self, request):
        from .chat_page import record_event
        if self._is_boss_url(urlsplit(request.url)) and request.resource_type in {"document", "xhr", "fetch"}:
            failure = re.search(r"net::ERR_[A-Z_]+", request.failure or "")
            record_event("request_failed", url=request.url, detail=failure.group() if failure else "network_error")

    async def chat_page_status(self):
        from .chat_page import page_status
        return await page_status(self)

    async def _stop_security_loop(self):
        if self._shared_context:
            return  # 沟通页保留验证现场，不自动跳走。
        await super()._stop_security_loop()

    async def close(self):
        chat = self._chat_automation
        self._chat_automation = None
        if chat is not None:
            await chat.close()
        if self._shared_context:
            if self._security_loop_task is not None:
                self._security_loop_task.cancel()
                await asyncio.gather(self._security_loop_task, return_exceptions=True)
            if self.page is not None and not self.page.is_closed():
                await self.page.close()
            self.page = self._ctx = None
            return
        await super().close()

    # ══════════════════════════════════════
    #  底层交互 helpers
    # ══════════════════════════════════════

    async def _find_element(self, selector_list: List[str], timeout_ms: int = 5000) -> Optional[Locator]:
        """逐个尝试选择器，返回第一个可见匹配。"""
        deadline = time.time() + timeout_ms / 1000
        while time.time() < deadline:
            for sel in selector_list:
                try:
                    loc = self.page.locator(sel).first
                    if await loc.is_visible():
                        return loc
                except Exception:
                    continue
            await asyncio.sleep(0.3)
        return None

    async def _find_all_elements(self, selector_list: List[str]) -> List[Locator]:
        """返回所有匹配的可见元素。"""
        for sel in selector_list:
            try:
                locs = self.page.locator(sel)
                count = await locs.count()
                if count > 0:
                    return [locs.nth(i) for i in range(count)]
            except Exception:
                continue
        return []

    async def _human_type(self, locator: Locator, text: str):
        """逐字输入，模拟真人打字。"""
        try:
            await locator.click()
            await asyncio.sleep(random.uniform(0.1, 0.3))
        except Exception:
            pass
        for ch in text:
            await self.page.keyboard.type(ch, delay=random.randint(50, 150))
        await asyncio.sleep(random.uniform(0.3, 0.8))

    async def _safe_click(self, locator: Locator):
        """带随机延迟的点击。"""
        await asyncio.sleep(random.uniform(0.2, 0.6))
        try:
            await locator.hover()
            await asyncio.sleep(random.uniform(0.1, 0.3))
        except Exception:
            pass
        await locator.click()

    async def _dismiss_popups(self):
        """关闭 BOSS 页面常见的弹窗/遮罩。"""
        dismiss_selectors = [
            '.btn-close', '.close-btn', '[class*="close"]',
            'button:has-text("我知道了")', 'button:has-text("关闭")',
            'button:has-text("暂不")', 'button:has-text("取消")',
            '.dialog-close', '.modal-close',
            'span:has-text("×")', '[class*="icon-close"]',
        ]
        for sel in dismiss_selectors:
            try:
                btn = self.page.locator(sel).first
                if await btn.is_visible(timeout=500):
                    await btn.click()
                    await asyncio.sleep(0.3)
            except Exception:
                pass
        # 按 Escape 关闭可能的弹窗
        try:
            await self.page.keyboard.press("Escape")
            await asyncio.sleep(0.2)
        except Exception:
            pass

    async def _has_text(self, *texts: str) -> bool:
        """检查页面是否包含任意关键词。"""
        try:
            body = await self.page.inner_text("body")
            body_lower = body.lower()
            return any(t.lower() in body_lower for t in texts)
        except Exception:
            return False

    # ══════════════════════════════════════
    #  安全检查
    # ══════════════════════════════════════

    async def check_page_safety(self) -> bool:
        """所有自动化操作前检查页面安全状态。"""
        self.page_safety_error = ""

        def blocked(message):
            self.page_safety_error = message
            print(f"  [!] 安全检查: {message}")
            return False

        try:
            if self._shared_context:
                status = await self.chat_page_status()
                return True if status["state"] == "ready" else blocked(status["message"])
            self._ensure_security_check_clear()
            self._verify_boss_navigation()
            if await self._login_prompt_visible():
                return blocked("BOSS 登录已失效，请重新登录")
            signals = await self.page.evaluate("""() => {
                const visible = el => {
                    const rect = el.getBoundingClientRect();
                    if (!rect.width || !rect.height) return false;
                    for (let node = el; node; node = node.parentElement) {
                        const style = getComputedStyle(node);
                        if (style.display === 'none' || style.visibility === 'hidden' ||
                            style.opacity === '0' || node.getAttribute('aria-hidden') === 'true') return false;
                    }
                    return true;
                };
                const shown = selectors => [...document.querySelectorAll(selectors)].filter(visible);
                const panels = shown('[role="dialog"], [role="alert"], [class*="verify"], [class*="captcha"], [class*="dialog"], [class*="modal"], [class*="popup"], [class*="tip"], .toast')
                    .filter(el => !el.closest('.job-sec-text, .job-detail-section, .job-description, .message-item, [class*="message-item"]')
                        && !el.querySelector('.message-list'));
                const warning = panels.map(el => el.innerText || '').join(' ');
                const body = document.body?.innerText || '';
                const hasJob = shown('.job-sec-text, .job-detail-section, .job-description, .rec-job-list .job-name[href*="/job_detail/"]').length > 0 ||
                    shown('a, button, [role="button"]').some(el => /立即沟通|继续沟通|立即投递|投递简历/.test(el.innerText || ''));
                const verification = /安全验证|滑动验证|请完成验证|拖动滑块|验证码不正确|完成拼图|captcha|verify you are human|verification required/i;
                return {
                    verification: verification.test(warning) ||
                        (!hasJob && body.length < 200 && verification.test(body)) ||
                        shown('iframe[src*="/verify"], iframe[src*="captcha"]').length > 0,
                    restricted: /账号异常|违规|限制使用|冻结/.test(warning),
                    rateLimited: /操作太频繁|稍后再试|休息一下/.test(warning)
                };
            }""")
            if signals["verification"]:
                return blocked("BOSS 页面要求完成安全验证，请在后台画面中完成后重试")
            if signals["restricted"]:
                return blocked("BOSS 页面显示账号异常或使用限制，请检查后台画面")
            if signals["rateLimited"]:
                return blocked("BOSS 页面提示操作过于频繁，请稍后再试")
            return True
        except BrowserSessionError as exc:
            return blocked(str(exc))
        except Exception as exc:
            return blocked(f"BOSS 页面安全状态读取失败（{type(exc).__name__}），未继续操作")

    # ══════════════════════════════════════
    #  Session 保活 & 心跳
    # ══════════════════════════════════════

    async def check_logged_in(self) -> bool:
        """快速检查当前是否已登录；未知空白页不直接当作过期。"""
        try:
            return await self.is_logged_in_page()
        except Exception:
            return False

    async def heartbeat(self) -> bool:
        """心跳: 只检查当前页面登录状态，不主动跳转。"""
        try:
            return await self.check_logged_in()
        except Exception:
            return False

    async def keep_alive(self):
        """只读取当前页状态，不导航、刷新或模拟鼠标和滚动操作。"""
        try:
            if self._shared_context:
                return (await self.chat_page_status())["state"] == "ready"
            return await self.check_logged_in()
        except Exception:
            return False

    async def _save_state(self):
        """保存当前浏览器状态到文件。"""
        try:
            state = await self._ctx.storage_state()
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False)
        except Exception:
            pass

    # ══════════════════════════════════════
    #  自动投递
    # ══════════════════════════════════════

    async def apply_to_job(self, job_url: str, greeting: Optional[str] = None, job_data: dict = None, *, resume_checked=False) -> dict:
        """
        对单个岗位执行投递流程:
        1. 打开详情页
        2. 点击"立即沟通"
        3. 发送招呼语
        返回 {success, message, application_id}
        """
        # 缓存 DB 查询，避免同一 URL 多次查询
        _cached_app = None
        def _get_app():
            nonlocal _cached_app
            if _cached_app is None:
                _cached_app = find_application_by_job_key(job_url)
            return _cached_app

        if not job_url:
            return {"success": False, "message": "缺少岗位链接"}

        # 日限检查
        today_count = get_today_application_count()
        daily_limit = get_daily_apply_limit()
        if today_count >= min(daily_limit, MAX_APPLY_PER_DAY):
            return {"success": False, "message": f"已达今日上限({today_count}条)"}

        # 职位 ID 永久查重，包含带追踪参数和软删除的历史记录。
        blocked = delivery_block_reason(job_url)
        if blocked:
            return {"success": False, "message": blocked, "skipped": True}
        existing_app = _get_app()

        # 经验匹配和薪资匹配检查
        if job_data and not resume_checked:
            is_match, reason = check_job_match(job_data)
            if not is_match:
                print(f"  [>>] 跳过: {reason}")
                return {"success": False, "message": reason, "skipped": True}

        print(f"  [>] 投递: {job_url[:60]}...")

        try:
            await self.page.goto(job_url, wait_until="load", timeout=45000)
            await async_pause(1, 2)

            if not await self.check_page_safety():
                return {"success": False, "message": self.page_safety_error or "安全检查未通过"}

            if urlsplit(self.page.url).path.rstrip("/") != urlsplit(job_url).path.rstrip("/"):
                return {"success": False, "message": "职位详情页发生跳转，未继续投递"}

            # 检查是否已投递
            if await self._has_text("已沟通", "继续沟通"):
                existing = _get_app()
                confirm_delivery(job_url, existing["id"] if existing else None)
                return {"success": False, "message": "BOSS 显示已沟通，不重复投递", "skipped": True, "already_applied": True}

            # 关闭可能的弹窗
            await self._dismiss_popups()

            # 等待页面关键元素加载
            try:
                await self.page.wait_for_selector('button, a.btn, [class*="btn"]', timeout=8000)
            except Exception:
                pass

            # 关闭弹窗
            await self._dismiss_popups()

            # 查找投递按钮
            apply_btn = await self._find_element(SELECTORS["apply_button"], timeout_ms=8000)

            if not apply_btn:
                # 尝试多种文本匹配
                for btn_text in ["立即沟通", "立即投递", "投递简历", "发送简历"]:
                    try:
                        loc = self.page.locator(f'text="{btn_text}"').first
                        if await loc.is_visible(timeout=1000):
                            apply_btn = loc
                            break
                    except Exception:
                        continue

            if not apply_btn:
                # 尝试滚动页面后再找
                for scroll_y in [300, 600, 0]:
                    try:
                        await self.page.evaluate(f"window.scrollTo(0, {scroll_y})")
                        await asyncio.sleep(0.5)
                        await self._dismiss_popups()
                        apply_btn = await self._find_element(SELECTORS["apply_button"], timeout_ms=3000)
                        if apply_btn:
                            break
                    except Exception:
                        continue

            if not apply_btn:
                # 最后用 JavaScript 尝试查找
                try:
                    btn_info = await self.page.evaluate("""() => {
                        const btns = document.querySelectorAll('button, a, [role="button"]');
                        for (const b of btns) {
                            const text = (b.textContent || '').trim();
                            if (text.includes('立即沟通') || text.includes('立即投递') || text.includes('投递简历')) {
                                const rect = b.getBoundingClientRect();
                                if (rect.width > 0 && rect.height > 0) {
                                    return {found: true, text: text, x: rect.x + rect.width/2, y: rect.y + rect.height/2};
                                }
                            }
                        }
                        return {found: false};
                    }""")
                    if btn_info and btn_info.get("found"):
                        if not claim_delivery(job_url, existing_app["id"] if existing_app else None):
                            return {"success": False, "skipped": True, "message": "已投递或已有待核查记录，跳过"}
                        await self.page.mouse.click(btn_info["x"], btn_info["y"])
                        apply_btn = True  # 标记已点击
                        await async_pause(2, 3)
                except Exception:
                    pass

            if not apply_btn:
                return {"success": False, "message": "未找到投递按钮"}

            # 用 force=True 绕过可能的遮罩（如果 apply_btn 是 True，说明已通过 JS 点击）
            if apply_btn is not True:
                if not claim_delivery(job_url, existing_app["id"] if existing_app else None):
                    return {"success": False, "skipped": True, "message": "已投递或已有待核查记录，跳过"}
                # 单次点击结果不明时保留 pending，不能自动再点。
                await apply_btn.click(timeout=10000)
            await async_pause(2, 3)

            # 检查限制消息
            if await self._has_text("已达上限", "沟通人数已用完", "今日次数已用完", "今日沟通次数已用完"):
                return {"success": False, "message": "BOSS直聘今日沟通次数已用完"}

            # 等待聊天窗口加载
            chat_input = await self._find_element(SELECTORS["chat_input"], timeout_ms=5000)

            # 发送招呼语
            quick_greeting = await self._confirmed_quick_greeting()
            if quick_greeting:
                # BOSS 点击立即沟通后可能已代发默认问候，以可见成功回执为准。
                greeting_text = quick_greeting
            elif not greeting:
                # 使用智能打招呼生成
                from .replier import generate_smart_greeting
                resume_summary = _get_resume_summary()
                greeting_text = await asyncio.to_thread(generate_smart_greeting,
                    job_title=job_data.get("title", "") if job_data else "",
                    company=job_data.get("company", "") if job_data else "",
                    salary=job_data.get("salary", "") if job_data else "",
                    experience=job_data.get("experience", "") if job_data else "",
                    education=job_data.get("education", "") if job_data else "",
                    resume_summary=resume_summary,
                )
            else:
                greeting_text = greeting
            greeting_sent = bool(quick_greeting)
            if not greeting_sent and chat_input and greeting_text:
                greeting_sent = await self.send_message(greeting_text)
                if greeting_sent:
                    print(f"  [OK] 招呼语已发送")
                else:
                    print(f"  [!] 招呼语发送失败")

            # 未确认消息发送，不能当成投递成功继续计数。
            if not greeting_sent:
                return {"success": False, "message": "已尝试发起沟通，但招呼语未确认发送，请在 BOSS 会话中核查", "unconfirmed": True}

            # 记录到 SQLite
            existing = _get_app()
            if existing:
                if greeting_sent:
                    update_application_status(existing["id"], "applied", greeting_text)
                else:
                    update_application_status(existing["id"], "applied")
                app_id = existing["id"]
            else:
                # 从页面提取岗位标题和公司名
                page_title = ""
                page_company = ""
                try:
                    page_info = await self.page.evaluate("""() => {
                        const body = (document.body || {}).innerText || '';
                        const lines = body.split('\\n').map(l => l.trim()).filter(Boolean);
                        let title = '', company = '';
                        // 标题通常在前几行
                        for (let i = 0; i < Math.min(lines.length, 5); i++) {
                            const l = lines[i];
                            if (l.length > 2 && l.length < 40 && !/^\\d|经验|学历|应届/.test(l)) {
                                if (!title) title = l;
                                else if (!company && l.length < 30) { company = l; break; }
                            }
                        }
                        return {title, company};
                    }""")
                    page_title = (page_info.get("title") or "").strip()
                    page_company = (page_info.get("company") or "").strip()
                except Exception:
                    pass
                app_id = add_application({"title": page_title, "company": page_company, "url": job_url})
                if greeting_sent:
                    update_application_status(app_id, "applied", greeting_text)
                else:
                    update_application_status(app_id, "applied")

            # 从详情页提取 HR 真实姓名和岗位信息
            hr_name = ""
            hr_company = ""
            job_title = ""
            try:
                hr_info = await self.page.evaluate("""() => {
                    const body = (document.body || {}).innerText || '';
                    const lines = body.split('\\n').map(l => l.trim()).filter(Boolean);
                    let hrName = '', hrTitle = '';
                    for (let i = 0; i < lines.length; i++) {
                        const l = lines[i];
                        if (l.includes('HR') || l.includes('招聘者') || l.includes('招聘经理') ||
                            l.includes('人事') || l.includes('HRBP') || l.includes('猎头')) {
                            if (i > 0 && lines[i-1].length <= 6 && !/\\d|省|市|区|路|号|招聘|公司|BOSS/.test(lines[i-1])) {
                                hrName = lines[i-1];
                            }
                            hrTitle = l;
                            break;
                        }
                    }
                    return {hrName, hrTitle};
                }""")
                hr_name = (hr_info.get("hrName") or "").strip()
                if not hr_name:
                    hr_name = ""
            except Exception:
                pass

            app_record = _get_app() or {}
            hr_name = hr_name or app_record.get("hr_name", "")
            hr_company = app_record.get("company", "")
            job_title = app_record.get("job_title", "")

            # 只创建有 HR 名字的会话，避免"未知HR"垃圾数据
            if hr_name and len(hr_name) >= 2:
                get_or_create_conversation(app_id, hr_name, hr_company, job_title)
                # 将招呼语存入消息表，标记为 AI 生成，避免同步时被当作 HR 消息
                if greeting_sent and greeting_text:
                    try:
                        conv = find_conversation_by_hr_name(hr_name)
                        if conv:
                            add_message(conv["id"], "me", greeting_text, ai_generated=True)
                    except Exception:
                        pass

            increment_daily_stat("applications_sent")
            confirm_delivery(job_url, app_id)
            print(f"  [OK] 投递成功")
            return {"success": True, "message": "已发起沟通并发送招呼语", "greeting_sent": True, "attachment_sent": False, "application_id": app_id}

        except Exception as e:
            print(f"  [FAIL] 投递失败: {e}")
            return {"success": False, "message": str(e)}

    async def apply_batch(self, job_urls: List[str], greeting_template: Optional[str] = None) -> List[dict]:
        """批量投递，带间隔延迟。可通过设置 batch_delay_sec 控制间隔。"""
        results = []
        min_delay = int(get_setting("batch_delay_min_sec", "30"))
        max_delay = int(get_setting("batch_delay_max_sec", "90"))
        for i, url in enumerate(job_urls):
            if i > 0:
                delay = random.uniform(min_delay, max_delay)
                print(f"  [...] 等待 {delay:.0f}s 后投递下一条...")
                await asyncio.sleep(delay)

            # 获取岗位数据用于匹配检查
            job = get_application_by_url(url)
            job_data = None
            if job:
                job_data = {
                    "title": job.get("job_title", ""),
                    "company": job.get("company", ""),
                    "salary": job.get("salary", ""),
                    "experience": job.get("experience", ""),
                    "education": job.get("education", ""),
                }

            result = await self.apply_to_job(url, greeting_template, job_data)
            results.append(result)

            if not result["success"] and "上限" in result.get("message", ""):
                break
        return results

    # ══════════════════════════════════════
    #  聊天监控
    # ══════════════════════════════════════

    async def navigate_to_chat(self, filter_type: str = "unread") -> bool:
        """导航到 BOSS 聊天页。

        filter_type:
          - "unread": 切到「未读」标签（默认，用于监控）
          - "all": 切到「全部」标签（用于同步/爬取所有会话）
        """
        try:
            self._ensure_security_check_clear()
            current = urlsplit(self.page.url)
            if not self._is_boss_url(current) or current.path.rstrip("/") != "/web/geek/chat":
                try:
                    await self.page.goto("https://www.zhipin.com/web/geek/chat", wait_until="domcontentloaded", timeout=20000)
                except PlaywrightTimeoutError:
                    self.last_page_error = "沟通页加载超时，标签页已保留"
                    self._record_chat_event("navigation_timeout")
            if self._shared_context:
                # 首页加载成功不代表聊天列表已返回；由监控任务继续等待，不刷新、不关页。
                return (await self.chat_page_status())["state"] == "ready"
            await async_pause(2, 3)
            if urlsplit(self.page.url).path.rstrip('/') != '/web/geek/chat':
                return False
            if not await self.check_logged_in():
                return False
            # 根据 filter_type 点击对应标签
            tab_text = "全部" if filter_type == "all" else "未读"
            for sel in [
                f'span.label-name:has-text("{tab_text}")',
                f'li:has-text("{tab_text}")',
                f'.label-name:has-text("{tab_text}")',
            ]:
                try:
                    tab = self.page.locator(sel).first
                    if await tab.is_visible():
                        await tab.click()
                        await async_pause(1, 2)
                        break
                except Exception:
                    pass
            return await self.check_page_safety()
        except Exception:
            return False

    async def poll_conversation_list(self) -> List[dict]:
        """从 BOSS 聊天页 DOM 获取会话列表。DOM 失败用 body text 正则兜底。"""
        conversations = []

        # 方式1: DOM 选择器
        conv_els = await self._find_all_elements(SELECTORS["conversation_items"])
        if conv_els:
            for el in conv_els:
                try:
                    text = (await el.inner_text()).strip()
                    if not text or len(text) < 3:
                        continue
                    # 从 BOSS 真实结构提取 HR 名字: .name-text
                    try:
                        hr_name = (await el.locator(".name-text").first.inner_text()).strip()
                    except Exception:
                        hr_name = ""
                    if not hr_name:
                        # 兜底：从 body_text 行中提取
                        hr_name = (
                            await el.evaluate("""(el) => {
                            const lines = (el.innerText||'').split('\\n').map(l=>l.trim()).filter(Boolean);
                            for (const l of lines) {
                                if (/^\\d{1,2}:\\d{2}$/.test(l)) continue;
                                if (/^\\[.+\\]$/.test(l)) continue;
                                const ch = l.replace(/[^\\u4e00-\\u9fff]/g,'');
                                if (ch.length>=2 && ch.length<=5) return l.split(/[\\s|·]/)[0].trim();
                            }
                            return '';
                        }""")
                            or ""
                        )
                    metadata = await read_row_metadata(el)
                    metadata["hr_name"] = hr_name
                    conversations.append(
                        {
                            "text": text,
                            "element": el,
                            "hr_name": hr_name,
                            **metadata,
                        }
                    )
                except Exception:
                    continue

        # 方式2: body text 正则兜底
        if not conversations:
            try:
                body = await self.page.inner_text("body")
                pattern = r"(\d{1,2}:\d{2})\s+([一-鿿\w·]+?)\s+(\[\s*\S+\s*\])\s+(.+?)(?=\s*\d{1,2}:\d{2}\s+|没有更多了|\Z)"
                for m in re.findall(pattern, body):
                    time_str, name_block, status, msg = m
                    hr_name = re.sub(
                        r"[一-鿿]{2,}(?:有限|集团|科技|网络|信息|文化|教育|医疗|能源|贸易|实业|发展|控股|投资).*|经理.*|主管.*|专员.*|总监.*|[\[\]].*",
                        "",
                        name_block,
                    ).strip()
                    if not hr_name or len(hr_name) < 2:
                        m2 = re.match(r"^[一-鿿]{2,4}", name_block)
                        hr_name = m2.group(0) if m2 else name_block[:6]
                    hr_name = hr_name.strip()
                    if not hr_name or len(hr_name) < 2:
                        continue
                    conversations.append(
                        {
                            "text": f"{time_str}\n{name_block}\n{status}\n{msg}".strip(),
                            "has_unread": "未读" in status,
                            "element": None,
                            "hr_name": hr_name,
                        }
                    )
            except Exception:
                pass

        return conversations

    async def read_current_chat_info(self) -> dict:
        from .chat_metadata import read_current_metadata
        return await read_current_metadata(self.page)

    async def read_visible_messages(self) -> List[dict]:
        """读取当前右侧聊天窗口中的可见消息。

        基于老版本验证过的选择器 + 新版去重和系统消息过滤：
        - 消息容器：li.message-item, li[class*="message-item"], [class^="message-item_"]
        - 发送者：item-myself/myself/self 类名 + 位置判断兜底
        """
        # ── 安全验证检测 ──
        try:
            if self._shared_context:
                if not await self.check_page_safety():
                    return []
                verify_text = ""
            else:
                verify_text = await self.page.evaluate("""() => {
                const body = document.body ? document.body.innerText : '';
                if (body.includes('异常访问') || body.includes('安全验证') || body.includes('请完成验证')) {
                    return body.substring(0, 200);
                }
                return '';
            }""")
            if verify_text:
                raise RuntimeError(f"遇到安全验证页面: {verify_text}")
        except RuntimeError:
            raise
        except Exception:
            pass

        try:
            raw = await self.page.evaluate("""() => {
                const readLocation = """ + READ_LOCATION_JS + """;
                const result = [];
                const seen = new Set();
                const vw = window.innerWidth || 1200;

                const visible = el => {
                    const r = el.getBoundingClientRect();
                    const style = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
                };

                const clean = text => (text || '')
                    .replace(/^(已读|未读|送达|发送失败|发送中|已发送)\\s*/g, '')
                    .replace(/\\n?(已读|未读|送达|发送失败|发送中|已发送)$/g, '')
                    .trim();

                const pickStatus = text => {
                    const m = (text || '').match(/(^|\\n)\\s*(已读|未读|送达|发送失败|发送中|已发送)\\s*(\\n|$)/);
                    return m ? m[2] : '';
                };

                // 系统消息关键词
                const systemPatterns = [
                    /^\\d+条消息$/, /^你与该职位/, /^对方已同意/, /^您的附件简历/,
                    /^发简历.*换电话/, /^已发送简历/, /^系统消息/,
                    /^打招呼/, /^对方已查看/, /^该职位已/, /^投递成功/,
                    /^消息已发出/, /^您已/, /^对方已/, /^职位已/
                ];
                const isSystemMsg = text => {
                    if (/(请求|希望|想|申请|索要).*(简历|微信|电话|手机)/.test(text)) return false;
                    for (const p of systemPatterns) { if (p.test(text)) return true; }
                    return false;
                };

                // ── 按优先级逐个尝试选择器，只用第一个返回结果的 ──
                const selectorList = [
                    '.startchat-dialog .message-list li.message-item',
                    'li.message-item, li[class*="message-item"]',
                    '[class^="message-item_"]',
                    '[class*="chat-message"]',
                ];
                let items = [];
                for (const sel of selectorList) {
                    const found = document.querySelectorAll(sel);
                    if (found.length > 0) { items = found; break; }
                }
                if (items.length === 0) return result;

                // 父子去重：标记已处理元素的子树
                const processed = new Set();

                for (const el of items) {
                    // 跳过已被父元素包含的子元素
                    if (processed.has(el)) continue;
                    if (!visible(el)) continue;
                    const r = el.getBoundingClientRect();
                    const location = readLocation(el);

                    // 必须在聊天区域（右侧 60%），有合理尺寸
                    if (r.width < 80 || r.height < 12 || r.height > (location ? 1600 : 400)) continue;
                    if (r.left + r.width / 2 < vw * 0.35) continue;

                    // 跳过按钮/输入框/链接
                    if (['BUTTON', 'INPUT', 'A', 'NAV', 'HEADER', 'FOOTER'].includes(el.tagName)) continue;
                    if (el.children.length > 20) continue;

                    const fullText = el.innerText || '';
                    const cls = el.className || '';
                    const explicitlyMe = /(^|[ _-])(item-myself|myself|self)([ _-]|$)/.test(cls);
                    const explicitlyHr = /(^|[ _-])(item-friend|item-other|friend|other|receive|received)([ _-]|$)/.test(cls);
                    const textNode = el.querySelector('.text, .message-text, .text-content, .msg-text');
                    const content = location ? location.content : clean(textNode?.innerText || fullText);
                    // 附件发送回执位于居中的系统消息中，也代表本人已经发送。
                    const resumeReceipt = !explicitlyHr && /^您的附件简历[\\s\\S]*已发送(?:给\\s*Boss)?/i.test(content);
                    if (!content || content.length > 1000) continue;
                    if (/^(已读|未读|送达|发送失败|已发送)$/.test(content)) continue;
                    if (isSystemMsg(content) && !resumeReceipt && !(explicitlyMe && /简历|\\.(pdf|docx?)/i.test(content))) continue;

                    // ── 发送者识别：老版本方式 ──
                    const quickChat = !!el.closest('.startchat-dialog');
                    const bubbleRect = textNode?.getBoundingClientRect() || r;
                    const sender = quickChat || explicitlyMe || resumeReceipt ? 'me' : explicitlyHr ? 'hr' : bubbleRect.left > vw * 0.52 ? 'me' : 'hr';

                    // ── 提取时间戳 ──
                    let msgTime = '';
                    const timeEl = el.querySelector('[class*="time"], [class*="date"], time, [class*="Time"], [class*="Date"]');
                    if (timeEl) msgTime = (timeEl.innerText || '').trim();
                    if (!msgTime) {
                        const timeMatch = content.match(/(^|\\n)\\s*(\\d{1,2}:\\d{2}(?::\\d{2})?)\\s*(\\n|$)/);
                        if (timeMatch) msgTime = timeMatch[2];
                    }

                    // ── 提取状态（仅自己发的消息）──
                    const status = resumeReceipt ? '已发送' : sender === 'me' ? (quickChat ? (el.querySelector('.status')?.innerText || '').trim() : pickStatus(fullText)) : '';

                    // ── 去重：sender + content + time 三元组 ──
                    const dedupKey = sender + '|' + content + '|' + msgTime + (location ? '|' + location.requestKey : '');
                    if (seen.has(dedupKey)) continue;
                    seen.add(dedupKey);

                    // 标记所有子元素为已处理，防止嵌套重复
                    const descendants = el.querySelectorAll('*');
                    for (const d of descendants) processed.add(d);

                    result.push({ sender, content, status, time: msgTime,
                        ...(location ? {location_request_key: location.requestKey,
                            location_pending: sender === 'hr' && location.pending} : {}) });
                }

                return result;
            }""")
            return raw or []
        except RuntimeError:
            raise
        except Exception:
            return []

    async def accept_work_location(self, request_key: str) -> bool:
        from .chat_location import accept_work_location
        return await accept_work_location(self, request_key)

    async def open_conversation_by_name(self, hr_name: str, company: str = "") -> bool:
        """在聊天页中按 HR 名字定位并打开对应会话。

        流程：
        1. 确保在聊天页，等待会话列表加载
        2. 点击防抖：1 秒内不允许重复点击
        3. 使用动态类名匹配会话列表项
        4. 点击后等待 [class^="message-item_"] 元素出现
        5. 额外等待 1 秒确保所有消息完全渲染
        6. 检测安全验证页面
        """
        try:
            import time as _time

            # ── 点击防抖：1 秒内不允许重复点击 ──
            now = _time.time()
            if now - self._last_click_time < 1.0:
                print(f"  [!] 点击过于频繁，跳过 ({hr_name})")
                return False
            self._last_click_time = now

            # ── 提取纯 HR 名字（去掉公司和职位信息）──
            pure_name = hr_name.split('\n')[0].strip()
            if not pure_name:
                pure_name = hr_name

            # ── 第一步：确保在聊天页 ──
            current = urlsplit(self.page.url)
            if not self._is_boss_url(current) or current.path.rstrip("/") != "/web/geek/chat":
                if self._shared_context:
                    return False  # 监控中发生跳转时保留原页，等待本人处理。
                await self.page.goto(
                    "https://www.zhipin.com/web/geek/chat",
                    wait_until="domcontentloaded",
                    timeout=45000,
                )
                await async_pause(1, 2)

            # ── 安全验证检测 ──
            if not await self.check_page_safety():
                return False

            # 必须唯一匹配姓名和公司，防止同名招聘方串聊。
            candidates = self.page.locator(
                '[class^="user-list_"] li:visible, .user-list li:visible, '
                'li[role="listitem"]:visible, [class*="session-item"]:visible'
            ).filter(has_text=re.compile(re.escape(pure_name)))
            async def matching_rows():
                from ..models.conversation import _same_company
                matches = []
                for candidate in await candidates.all():
                    info = await read_row_metadata(candidate)
                    if info["hr_name"] == pure_name and (not company or _same_company(info["company"], company)):
                        matches.append(candidate)
                return matches

            matches = await matching_rows()
            # 已有目标行时直接打开，避免反复点「全部」让列表重新请求。
            # 只有当前筛选可能隐藏目标时才切换一次。
            if not matches:
                for sel in [
                    'span.label-name:has-text("全部")',
                    'li:has-text("全部")',
                    '.label-name:has-text("全部")',
                ]:
                    try:
                        tab = self.page.locator(sel).first
                        if await tab.is_visible():
                            await tab.click()
                            await async_pause(1, 2)
                            matches = await matching_rows()
                            break
                    except Exception:
                        pass
            # 筛选可能让列表为空，先按需切换，再等待列表显示。
            try:
                await self.page.wait_for_selector(
                    '[class^="user-list_"], .user-list, li[role="listitem"]',
                    timeout=10000,
                )
            except Exception:
                await async_pause(2, 3)
            matches = await matching_rows()
            clicked = False
            if len(matches) == 1:
                await matches[0].click(timeout=5000)
                clicked = True

            if not clicked:
                print(f"  [!] 未找到 HR 会话项: {pure_name} (原始: {hr_name})")
                return False

            # ── 第三步：等待右侧聊天窗口加载完成 ──
            # 等待 [class^="message-item_"] 元素出现
            try:
                await self.page.wait_for_selector(
                    'li.message-item, li[class*="message-item"], [class^="message-item_"]',
                    timeout=8000,
                )
            except Exception:
                await async_pause(2, 3)

            # 额外等待 1 秒确保所有消息完全渲染
            await async_pause(1.0, 1.5)

            # ── 安全验证检测（点击后）──
            if not await self.check_page_safety():
                return False

            print(f"  [OK] 已打开会话: {pure_name}")
            return True

        except Exception as e:
            print(f"  [!] 打开会话失败 ({pure_name}): {e}")
            return False

    async def _confirmed_quick_greeting(self) -> str:
        """只接受当前职位快捷窗口里明确标为已发送的消息。"""
        try:
            return await self.page.evaluate("""() => {
                const dialogs = [...document.querySelectorAll('.startchat-dialog')]
                    .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
                if (dialogs.length !== 1) return '';
                const sent = [...dialogs[0].querySelectorAll('li.message-item')].filter(el => {
                    const status = el.querySelector('.status');
                    return status && status.classList.contains('success') && status.textContent.trim() === '已发送';
                });
                return (sent.at(-1)?.querySelector('.text')?.textContent || '').trim();
            }""") or ""
        except Exception:
            return ""

    async def send_message(self, text: str, fast: bool = True) -> bool:
        """定位实际输入框，提交一次，并等候消息区域中的发送回执。"""
        try:
            if not text.strip():
                return False
            chat_input = await self._find_element(SELECTORS["chat_input"], timeout_ms=3000)
            if not chat_input:
                return False
            quick_chat = await chat_input.evaluate("el => !!el.closest('.startchat-dialog')")
            # 只接受这次提交后新增的本人消息；旧的同文消息不能充当本次回执。
            previous_count = 0
            if not quick_chat:
                previous = await self.read_visible_messages()
                previous_count = sum(m.get("sender") == "me" and m.get("content", "").strip() == text.strip()
                                     for m in previous)
            await chat_input.click()

            # 清除已有内容
            try:
                await self.page.keyboard.press("Control+a")
                await asyncio.sleep(0.05)
                await self.page.keyboard.press("Backspace")
                await asyncio.sleep(0.05)
            except Exception:
                pass

            # 逐字键入，模拟真人打字
            delay = 20 if fast else 40
            await self.page.keyboard.type(text, delay=delay)
            await async_pause(0.3, 0.6)

            if quick_chat:
                send_button = self.page.locator('.startchat-dialog .send-message:not(.disable)')
                if await send_button.count() != 1 or not await send_button.is_visible():
                    return False
                await send_button.click()
            else:
                await self.page.keyboard.press("Enter")
            for _ in range(12):
                await asyncio.sleep(0.5)
                if quick_chat:
                    if await self._confirmed_quick_greeting() == text.strip():
                        return True
                else:
                    messages = await self.read_visible_messages()
                    matching = [m for m in messages if m.get("sender") == "me"
                                and m.get("content", "").strip() == text.strip()]
                    if len(matching) > previous_count and matching[-1].get("status") in {"已发送", "送达", "已读", "未读"}:
                        return True  # 随后已收到招聘方回复时，也保留本次消息的成功回执。
            return False
        except Exception as e:
            print(f"  [!] send_message 失败: {e}")
            return False

    async def _exchange_contact(self, hr_name: str, exchange_type: int, selector_key: str, label: str) -> bool:
        """通过当前会话的官方按钮发起交换，只报告请求已提交。"""
        if not await self.check_page_safety():
            return False
        try:
            accepted = await self._accept_incoming_request(label)
            if accepted is not None:
                return accepted
            btn = await self._find_element(SELECTORS[selector_key], timeout_ms=5000)
            if not btn:
                return False
            await btn.click()
            dialog = self.page.locator(
                '[role="dialog"]:visible, .secure-exchange:visible, '
                '.sentence-popover:visible, .panel-contact:visible, '
                '.boss-popup__content:visible'
            ).filter(has_text=label)
            if await dialog.count() != 1:
                return False
            confirm = dialog.get_by_text(re.compile(r"^(确定|同意|交换|发送)$"), exact=True)
            if await confirm.count() != 1:
                return False
            await confirm.click()
            return True
        except Exception as exc:
            print(f"  [换{label}] 结果未确认: {type(exc).__name__}")
            return False

    async def send_wechat(self, hr_name: str = "") -> bool:
        """通过当前会话的官方按钮发起微信交换。"""
        return await self._exchange_contact(hr_name, 2, "wechat_share_btn", "微信")

    async def send_phone(self, hr_name: str = "") -> bool:
        """通过当前会话的官方按钮发起电话交换。"""
        return await self._exchange_contact(hr_name, 1, "phone_share_btn", "电话")

    async def send_resume(self) -> bool:
        """发送账号中已上传的附件简历；多份简历时必须指定文件名。"""
        self._resume_submission_attempted = False
        self._resume_step("started")
        if not await self.check_page_safety():
            self._resume_step("page_unavailable")
            return False
        try:
            # 弹窗已打开时继续当前选择流程，不再点击被遮挡的“同意/发简历”。
            if await self._resume_dialog_candidates().count():
                return await self._send_resume_dialog()
            accepted = await self._accept_incoming_request("简历")
            if accepted is not None:
                return accepted
            btn = await self._find_element(SELECTORS["resume_attach_btn"], timeout_ms=5000)
            if not btn:
                self._resume_step("attach_button_missing")
                return False
            await btn.click()
            return await self._send_resume_dialog()

        except Exception as exc:
            self._resume_step("error", f"at={self._resume_send_stage} type={type(exc).__name__}")
            print(f"  [发简历] 结果未确认: {type(exc).__name__}")
            return False

    def _resume_step(self, stage: str, detail: str = "") -> None:
        from .chat_page import record_event
        self._resume_send_stage = stage
        record_event("resume_send", url=getattr(self.page, "url", ""), state=stage, detail=detail)

    def _resume_dialog_candidates(self) -> Locator:
        candidates = self.page.locator(
            '.choose-resume-dialog:visible, [role="dialog"]:visible, '
            '.boss-popup__content:visible'
        ).filter(has_text="简历")
        # 当前页面的弹窗未必带 role；用截图中的标题定位包含发送按钮的最小容器。
        titled = self.page.get_by_text("请选择要发送的简历", exact=True).locator(
            'xpath=ancestor::*[.//*['
            'translate(normalize-space(.)," \u00a0\u3000","")="发送" or '
            'translate(normalize-space(.)," \u00a0\u3000","")="确定发送" or '
            'translate(normalize-space(.)," \u00a0\u3000","")="确认发送" or '
            'translate(normalize-space(.)," \u00a0\u3000","")="确定" or '
            'translate(normalize-space(.)," \u00a0\u3000","")="确认"]][1]'
        ).and_(self.page.locator(":visible"))
        return candidates.or_(titled)

    async def _send_resume_dialog(self) -> bool:
        self._resume_step("waiting_dialog")
        candidates = self._resume_dialog_candidates()
        try:
            await candidates.first.wait_for(state="visible", timeout=5000)
        except PlaywrightTimeoutError:
            self._resume_step("dialog_missing")
            return False
        # 同一个弹窗的外壳和内容可能都匹配，保留最内层；独立的多个弹窗不猜测。
        innermost = await candidates.evaluate_all("""nodes => nodes.map((node, index) =>
            nodes.some(other => other !== node && node.contains(other)) ? -1 : index
        ).filter(index => index >= 0)""")
        if len(innermost) != 1:
            self._resume_step("dialog_ambiguous", f"count={len(innermost)}")
            return False
        dialog = candidates.nth(innermost[0])
        selected_name = get_setting("boss_resume_name", "").strip()
        files = dialog.get_by_text(re.compile(r"\.(pdf|docx?)$", re.I)).and_(self.page.locator(":visible"))
        if selected_name:
            target = dialog.get_by_text(selected_name, exact=True).and_(self.page.locator(":visible"))
            try:
                await target.first.wait_for(state="visible", timeout=4000)
            except PlaywrightTimeoutError:
                self._resume_step("file_missing")
                return False
            if await target.count() != 1:
                self._resume_step("file_ambiguous")
                return False
            await target.click(timeout=4000)
        else:
            try:
                await files.first.wait_for(state="visible", timeout=4000)
            except PlaywrightTimeoutError:
                self._resume_step("file_missing")
                return False
            if await files.count() != 1:
                # 不默认发送账号里未知的简历版本。
                self._resume_step("filename_required", f"files={await files.count()}")
                return False
            await files.click(timeout=4000)
        self._resume_step("file_selected")
        # 页面按钮可能是 a 标签，文字可能为“发 送”，还可能保留隐藏的同名按钮。
        # 同时匹配实际控件与文字，排除隐藏元素，优先点击包住文字的真实按钮。
        send_text = re.compile(r"^\s*(?:发\s*送|确\s*定(?:\s*发\s*送)?|确\s*认(?:\s*发\s*送)?)\s*$")
        controls = dialog.locator('button, a, [role="button"], .btn-sure-v2, .btn-confirm').filter(has_text=send_text)
        matches = controls.or_(dialog.get_by_text(send_text)).and_(self.page.locator(":visible"))
        try:
            await matches.first.wait_for(state="visible", timeout=4000)
        except PlaywrightTimeoutError:
            self._resume_step("send_button_missing")
            return False
        outermost = await matches.evaluate_all("""nodes => nodes.map((node, index) =>
            nodes.some(other => other !== node && other.contains(node)) ? -1 : index
        ).filter(index => index >= 0)""")
        if len(outermost) != 1:
            self._resume_step("send_button_ambiguous", f"count={len(outermost)}")
            return False
        confirm = matches.nth(outermost[0])
        # 选中整行后按钮才启用；兼容原生 disabled 和页面自己的禁用样式。
        for _ in range(40):
            if await confirm.is_enabled() and not await confirm.evaluate(
                "el => !!el.closest('.disabled, .disable, .btn-disabled, [disabled], [aria-disabled=\"true\"]')"
            ):
                break
            await asyncio.sleep(0.1)
        else:
            self._resume_step("send_button_disabled")
            return False
        self._resume_step("send_button_ready", f"tag={await confirm.evaluate('el => el.tagName')}")
        receipts = self.page.locator(
            'li.message-item:visible, li[class*="message-item"]:visible, [class^="message-item_"]:visible'
        ).filter(has_text=re.compile(r"您的附件简历[\s\S]*已发送(?:给\s*Boss)?", re.I))
        previous_count = await receipts.count()
        self._resume_submission_attempted = True  # 从这里起结果不明时也不能自动再点一次。
        self._resume_step("submit_attempted")
        await confirm.click(timeout=4000)
        self._resume_step("waiting_receipt")
        for _ in range(12):
            await asyncio.sleep(0.5)
            if await receipts.count() > previous_count:
                self._resume_step("confirmed")
                return True
        self._resume_step("receipt_missing")
        return False  # 关闭弹窗、旧回执都不能证明本次附件已发送。

    async def _accept_incoming_request(self, label: str) -> Optional[bool]:
        """优先响应当前来信中的官方请求卡片，避免重新发起交换。"""
        cards = self.page.locator(
            'li.message-item:visible, [class^="message-item_"]:visible'
        ).filter(has_text=re.compile(r"(请求|希望|想|申请|索要).*" + label))
        for card in reversed(await cards.all()):
            if await card.evaluate("el => /myself|item-self/.test(el.className || '')"):
                continue
            accept = card.get_by_text(re.compile(r"^(同意|同意交换|同意发送|同意并发送|发送简历|发送附件简历|同意交换" + label + r")$"), exact=True)
            if await accept.count() == 1 and await accept.is_enabled() and not await accept.evaluate(
                "el => !!el.closest('.disabled, .disable, .btn-disabled, [aria-disabled=\"true\"]')"
            ):
                await accept.click()
                if label == "简历":
                    return await self._send_resume_dialog()
                dialog = self.page.locator('[role="dialog"]:visible, .boss-popup__content:visible, .choose-resume-dialog:visible').filter(has_text=label)
                if await dialog.count() == 1:
                    confirm = dialog.get_by_text(re.compile(r"^(确定|同意|发送|确认发送)$"), exact=True)
                    if await confirm.count() != 1:
                        return False
                    await confirm.click()
                return True
        return None

    # ══════════════════════════════════════
    #  页面扫描 & 一键投递
    # ══════════════════════════════════════

    async def scan_current_page(self) -> List[dict]:
        """扫描当前BOSS搜索结果页，提取所有可见岗位卡片。不跳转，只读当前页。"""
        print(f"  [扫描] 开始扫描当前页面...")
        await self._scroll_all()
        jobs = await self._extract_job_cards()
        if not jobs:
            body_text = await self.page.inner_text("body")
            lines = [l.strip() for l in body_text.split("\n") if l.strip()]
            sal_idx = [i for i, l in enumerate(lines) if re.search(r"\d+[-~]\d+K", decode_salary(l), re.I)]
            for n, si in enumerate(sal_idx):
                if n > 0 and si - sal_idx[n - 1] < 3:
                    continue
                if si == 0:
                    continue
                title = lines[si - 1]
                if not (2 < len(title) < 60):
                    continue
                salary = decode_salary(lines[si])
                company = exp = edu = city = ""
                end = sal_idx[n + 1] if n + 1 < len(sal_idx) else min(si + 10, len(lines))
                for j in range(si + 1, min(end, len(lines))):
                    ln = lines[j]
                    if "经验" in ln or "应届" in ln:
                        exp = ln
                    elif re.search(r"本科|硕士|博士|大专|学历不限", ln):
                        edu = ln
                    elif "·" in ln and len(ln) < 30:
                        city = ln
                    elif (
                        not company
                        and len(ln) > 2
                        and len(ln) < 40
                        and not re.search(r"年|学历|大专|本科|硕士|博士|不限|应届|·", ln)
                    ):
                        company = ln
                jobs.append(
                    {
                        "title": title,
                        "salary": salary,
                        "company": company,
                        "experience": exp,
                        "education": edu,
                        "city": city,
                        "url": "",
                        "description": "",
                        "hr_name": "",
                        "hr_title": "",
                    }
                )
            links = await self._extract_links()
            if links:
                lm = {l["title"][:12]: l["href"] for l in links if l["title"][:12]}
                for j in jobs:
                    if not j["url"] and j["title"][:12] in lm:
                        j["url"] = lm[j["title"][:12]]
        print(f"  [扫描] 从当前页面提取到 {len(jobs)} 个岗位")
        return jobs

    async def scan_and_apply_current_page(self, greeting_template: Optional[str] = None) -> dict:
        """扫描当前页面全部岗位 → 一键批量投递。"""
        jobs = await self.scan_current_page()
        if not jobs:
            return {"success": False, "message": "当前页面未找到任何岗位", "scanned": 0, "applied": 0}
        urls = [j["url"] for j in jobs if j.get("url")]
        if not urls:
            return {"success": False, "message": "扫描到的岗位没有有效URL", "scanned": len(jobs), "applied": 0}
        results = await self.apply_batch(urls, greeting_template)
        success_count = sum(1 for r in results if r.get("success"))
        return {
            "success": success_count > 0,
            "message": f"扫描 {len(jobs)} 个岗位，投递 {success_count}/{len(urls)}",
            "scanned": len(jobs),
            "applied": success_count,
            "results": results,
        }

    # ══════════════════════════════════════
    #  监控周期（供后台循环调用）
    # ══════════════════════════════════════

    async def run_chat_monitor_cycle(self) -> dict:
        from .chat_sync import run_cycle
        return await run_cycle(self)
