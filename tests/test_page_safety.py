"""职位正文不能充当验证码；真实拦截需在点击前保留具体原因。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from boss_app.core.database import get_db
from boss_app.models.application import add_application, get_application
from boss_app.services.automation import BossAutomation


def test_login_failure_is_specific_and_success_clears_old_reason(test_db):
    browser = BossAutomation()
    browser.page = SimpleNamespace(url="https://www.zhipin.com/job_detail/fixture.html",
                                   evaluate=AsyncMock(return_value={"verification": False, "restricted": False,
                                                                    "rateLimited": False}))
    browser._login_prompt_visible = AsyncMock(return_value=True)
    assert not asyncio.run(browser.check_page_safety())
    assert "登录已失效" in browser.page_safety_error
    browser.page.evaluate.assert_not_awaited()
    browser._login_prompt_visible.return_value = False
    assert asyncio.run(browser.check_page_safety())
    assert browser.page_safety_error == ""


def test_unreadable_page_blocks_with_error_type_only(test_db):
    browser = BossAutomation()
    browser.page = SimpleNamespace(url="https://www.zhipin.com/job_detail/fixture.html",
                                   evaluate=AsyncMock(side_effect=TimeoutError("private page text")))
    browser._login_prompt_visible = AsyncMock(return_value=False)
    assert not asyncio.run(browser.check_page_safety())
    assert "TimeoutError" in browser.page_safety_error
    assert "private page text" not in browser.page_safety_error


def test_offline_job_verification_words_and_visible_warnings(test_db, monkeypatch, request):
    if not request.config.getoption("--run-live"):
        pytest.skip("本机 Chrome 离线验收，使用 --run-live")
    from playwright.async_api import async_playwright
    from boss_app.services import automation as module
    monkeypatch.setattr(module, "async_pause", AsyncMock())

    job = '<h1>AI智能体应用工程师</h1><div class="job-sec-text">将业务需求转化为智能体流程和验证标准。参与应用验证、滑块组件开发及 CAPTCHA / verify 接口测试。</div><button onclick="window.clicks++">立即沟通</button>'
    challenge = '<div role="dialog">请完成安全验证，拖动滑块完成拼图</div>'
    fixtures = {
        "job": job,
        "hidden": job + '<div class="dialog-wrap" style="display:none">安全验证 账号异常 操作太频繁</div>',
        "transparent": job + '<div style="opacity:0"><div role="dialog">账号异常 请完成验证</div></div>',
        "aria-hidden": job + '<div aria-hidden="true"><div role="alert">操作太频繁</div></div>',
        "job-terms": job.replace('</div>', '<p class="tip">负责账号异常、冻结及安全验证功能开发</p></div>'),
        "challenge": job + challenge,
        "restricted": job + '<div role="alert">账号异常，限制使用</div>',
        "rate-limit": job + '<div class="toast">操作太频繁，请稍后再试</div>',
        "full-page": '<main>请完成安全验证，拖动滑块</main>',
        "redirect": challenge,
        "iframe": job + '<iframe src="https://fixture.test/captcha"></iframe>',
    }

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context()
                await context.set_offline(True)

                async def offline(route):
                    name = route.request.url.rsplit("/", 1)[-1].split(".")[0]
                    content = fixtures.get(name, challenge)
                    await route.fulfill(content_type="text/html", body=f'<html><meta charset="utf-8"><body>{content}<script>window.clicks=0</script></body></html>')

                await context.route("**/*", offline)
                browser = BossAutomation()
                browser.page = await context.new_page()
                page_goto = browser.page.goto

                async def navigate(url, **kwargs):
                    # 模拟跳入验证页；不通过 HTTP 重定向产生未拦截的后续请求。
                    url = url.replace("/job_detail/redirect.html", "/web/passport/zp/verify.html")
                    return await page_goto(url, **kwargs)

                browser.page.goto = navigate
                browser._login_prompt_visible = AsyncMock(return_value=False)
                for name in ("job", "hidden", "transparent", "aria-hidden", "job-terms"):
                    await browser.page.goto(f"https://www.zhipin.com/job_detail/{name}.html")
                    assert await browser.check_page_safety(), (name, browser.page_safety_error)
                    assert browser.page_safety_error == ""
                for name, reason in (("challenge", "安全验证"), ("restricted", "账号异常"),
                                     ("rate-limit", "频繁"), ("full-page", "安全验证"),
                                     ("redirect", "安全验证"), ("iframe", "安全验证")):
                    url = f"https://www.zhipin.com/job_detail/{name}.html"
                    aid = add_application({"title": f"离线验证岗位 {name}", "url": url})
                    result = await browser.apply_to_job(url, resume_checked=True)
                    assert not result["success"] and reason in result["message"], (name, result)
                    assert result["message"] == browser.page_safety_error
                    assert await browser.page.evaluate("window.clicks") == 0
                    assert get_application(aid)["greeting_sent_at"] is None
                assert get_db().execute("SELECT COUNT(*) FROM job_delivery_attempts").fetchone()[0] == 0
            finally:
                await chrome.close()
    asyncio.run(scenario())
