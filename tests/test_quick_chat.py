"""快捷沟通窗口的本机 Chrome 验收；页面全部拦截为离线样本。"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright

from boss_app.models.application import add_application, get_application, get_today_application_count
from boss_app.services.automation import BossAutomation

FIXTURE = """<html><meta charset="utf-8"><style>
.startchat-dialog {position:fixed; left:25%; top:20%; width:700px; height:400px; background:white}
.message-item {width:350px;min-height:40px} textarea {width:350px;height:80px}
</style><body><h1>Python 后端工程师</h1><div class="job-sec-text">参与智能体流程设计、验证标准制定与应用验证。</div><a id="apply" onclick="document.querySelector('.startchat-dialog').style.display='block'">立即沟通</a>
<div class="startchat-dialog" style="display:none"><h2>测试招聘方 · 测试公司</h2>
<ul class="message-list"><li class="message-item"><span class="status success">已发送</span><p class="text">Boss，您好！希望您能看看我的资料。</p></li></ul>
<textarea class="input-area" placeholder="请简短描述您的问题"></textarea><div class="send-message disable">发送</div></div>
<script>
window.submissions = 0;
const input = document.querySelector('textarea'); const send = document.querySelector('.send-message');
input.addEventListener('input', () => send.classList.toggle('disable', !input.value.trim()));
send.addEventListener('click', () => {
 if(send.classList.contains('disable')) return; window.submissions++;
 const li=document.createElement('li'); li.className='message-item';
 const status=document.createElement('span'); status.className='status sending'; status.textContent='发送中';
 const text=document.createElement('p'); text.className='text'; text.textContent=input.value;
 li.append(status,text); document.querySelector('.message-list').append(li); input.value=''; send.classList.add('disable');
 if (!window.failSend) setTimeout(() => { status.className='status success'; status.textContent='已发送'; },100);
});
</script></body></html>"""


def test_quick_chat_default_greeting_and_manual_send_are_confirmed_once(test_db, monkeypatch, request):
    if not request.config.getoption("--run-live"):
        pytest.skip("本机 Chrome 离线验收，使用 --run-live")
    from boss_app.services import automation as module
    monkeypatch.setattr(module, "async_pause", AsyncMock())

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width": 1280, "height": 800}, offline=True)
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=(
                    FIXTURE.replace("立即沟通", "继续沟通") if "previous.html" in route.request.url else FIXTURE)))
                page = await context.new_page()
                browser = BossAutomation()
                browser.page = page
                browser._ctx = context
                browser._dismiss_popups = AsyncMock()
                url = "https://www.zhipin.com/job_detail/offline.html"
                aid = add_application({"title": "Python 后端工程师", "company": "测试公司", "url": url + "?lid=old"})
                result = await browser.apply_to_job(url, job_data={"title": "Python 后端工程师"}, resume_checked=True)
                assert result["success"] and result["greeting_sent"], result
                assert get_application(aid)["status"] == "applied"
                assert get_today_application_count() == 1
                assert await page.evaluate("window.submissions") == 0  # 网站已代发，不再额外发送
                assert await browser.send_message("我有相关 Python 开发经验。")
                assert await page.evaluate("window.submissions") == 1
                messages = await browser.read_visible_messages()
                assert messages[-1]["sender"] == "me" and messages[-1]["status"] == "已发送"
                await page.evaluate("window.failSend = true")
                assert not await browser.send_message("这一条只显示发送中。")
                assert await page.evaluate("window.submissions") == 2  # 超时后不会重发
                # 站点已投过但本机没有记录时，也不得点击或发送。
                previous = await browser.apply_to_job("https://www.zhipin.com/job_detail/previous.html", resume_checked=True)
                assert previous.get("already_applied") and previous.get("skipped")
                assert await page.evaluate("window.submissions") == 0
            finally:
                await chrome.close()
    asyncio.run(scenario())
