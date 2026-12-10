"""使用拦截全部网络的本机浏览器验证独立标签页和官方请求卡片。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from playwright.async_api import async_playwright
from boss_app.services.automation import BossAutomation
from boss_app.models.settings import set_setting
from boss_app.models.message import get_messages, add_message
from boss_app.models.application import add_application
from boss_app.models.conversation import get_or_create_conversation, get_conversation

HTML = """<html><meta charset="utf-8"><style>
.user-list {width:300px} .chat {position:absolute;left:36%;top:40px;width:60%}
.message-item {min-height:40px;width:100%;list-style:none} .text {display:inline-block;min-width:160px}
[role=dialog] {background:white;position:fixed;left:45%;top:25%;padding:30px}
</style><body><span class="label-name">全部</span>
<ul class="user-list"><li class="active" role="listitem"><span class="name-text">陈女士</span>
<span class="company-text">甲公司</span><span class="red-dot">1</span></li></ul>
<div class="chat"><ul class="message-list">
<li class="message-item item-friend"><p class="text">请发一下简历</p></li>
<li class="message-item item-friend"><p>对方想与您交换微信</p><button onclick="window.wechat++;this.remove()">同意</button></li>
<li class="message-item item-friend"><p>对方想与您交换电话</p><button onclick="window.phone++;this.remove()">同意</button></li>
</ul><div class="toolbar-btn" onclick="document.querySelector('[role=dialog]').style.display='block'">发简历</div></div>
<div role="dialog" style="display:none">简历<button>示例简历.pdf</button><button onclick="window.sendResume(this.parentElement)">发送</button></div>
<script>window.wechat=window.phone=window.resume=0;
window.sendResume=dialog=>{
  window.resume++;dialog.style.display='none';
  const li=document.createElement('li');li.className='message-item item-system';
  li.textContent='您的附件简历 示例简历.pdf 已发送给Boss 点击查看附件';
  document.querySelector('.message-list').append(li);
};
document.querySelector('.user-list li').onclick=()=>document.querySelector('.red-dot').style.display='none';
</script></body></html>"""


@pytest.mark.parametrize("hidden,expected_filter_clicks", [(False, 0), (True, 1)])
def test_open_chat_only_changes_filter_when_target_is_missing(test_db, monkeypatch, request, hidden, expected_filter_clicks):
    if not request.config.getoption("--run-live"):
        pytest.skip("离线 Chrome 会话筛选验收，使用 --run-live")
    from boss_app.services import automation as module
    monkeypatch.setattr(module, "async_pause", AsyncMock())
    monkeypatch.setattr(BossAutomation, "check_page_safety", AsyncMock(return_value=True))
    fixture = '''<html><meta charset="utf-8"><body>
        <span class="label-name" onclick="window.filterClicks++;document.querySelector('.user-list li').style.display='block'">全部</span>
        <ul class="user-list" style="width:300px"><li style="DISPLAY_RULE" onclick="window.chatClicks++">
        <span class="name-text">陈女士</span><span class="company-text">甲公司</span></li></ul>
        <div style="position:absolute;left:40%;top:40px"><li class="message-item">请介绍一下你的项目</li></div>
        <script>window.filterClicks=window.chatClicks=0;</script></body></html>'''.replace("DISPLAY_RULE", "display:none" if hidden else "display:block")

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context()
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=fixture))
                browser = BossAutomation(headless=True)
                browser.page = await context.new_page()
                await browser.page.goto("https://www.zhipin.com/web/geek/chat")
                assert await browser.open_conversation_by_name("陈女士", "甲公司")
                assert await browser.page.evaluate("window.filterClicks") == expected_filter_clicks
                assert await browser.page.evaluate("window.chatClicks") == 1
            finally:
                await chrome.close()
    asyncio.run(scenario())


def test_real_dom_requests_and_current_chat_sync(test_db, monkeypatch, request):
    if not request.config.getoption("--run-live"):
        pytest.skip("离线 Chrome 页面验收，使用 --run-live")
    from boss_app.services import automation as module
    monkeypatch.setattr(module, "async_pause", AsyncMock())
    monkeypatch.setattr(BossAutomation, "check_logged_in", AsyncMock(return_value=True))
    monkeypatch.setattr(BossAutomation, "check_page_safety", AsyncMock(return_value=True))
    for flag in ("auto_send_resume_enabled", "auto_exchange_wechat_enabled", "auto_exchange_phone_enabled"):
        set_setting(flag, "true")
    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width": 1280, "height": 800})
                documents = []
                context.on("request", lambda req: documents.append(req.url) if req.resource_type == "document" else None)
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=HTML))
                parent = BossAutomation()
                parent._ctx = context
                parent.page = await context.new_page()
                await parent.page.goto("https://www.zhipin.com/web/geek/job")
                chat = await parent.get_chat_automation()
                assert len(context.pages) == 2 and "/job" in parent.page.url
                initial_documents = list(documents)
                assert len(initial_documents) == 2
                result = await chat.run_chat_monitor_cycle()
                assert result["new_messages"] == 1, result
                assert len(result["actions"]) == 3, result
                assert await chat.page.evaluate("[window.resume,window.wechat,window.phone]") == [1, 1, 1]
                await chat.page.evaluate("""() => {
                    const li=document.createElement('li'); li.className='message-item item-friend';
                    li.innerHTML='<p class="text">你做过哪些功能？</p>';
                    document.querySelector('.message-list').append(li);
                }""")
                result = await chat.run_chat_monitor_cycle()
                assert result["new_messages"] == 1 and not result["actions"], result
                assert get_messages(result["conversation_ids"][0])[-1]["content"] == "你做过哪些功能？"
                # 重复准备沟通页、状态检查和消息轮询都应保留当前 DOM。
                for _ in range(6):
                    assert await chat.navigate_to_chat("all")
                    assert await chat.keep_alive()
                    unchanged = await chat.run_chat_monitor_cycle()
                    assert unchanged["new_messages"] == 0 and not unchanged["actions"]
                assert documents == initial_documents
                assert await chat.page.locator('.message-list li').count() == 5  # 包含本次附件发送回执。
                assert await chat.page.evaluate("[window.resume,window.wechat,window.phone]") == [1, 1, 1]
                assert "/job" in parent.page.url
            finally:
                await chrome.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('selected_name,expected_sends', [('', 1), ('另一个版本.pdf', 0)])
@pytest.mark.parametrize('dialog_delay_ms', [0, 120])
def test_official_attachment_request_sends_only_resume_once(test_db, monkeypatch, request, selected_name, expected_sends, dialog_delay_ms):
    if not request.config.getoption('--run-live'):
        pytest.skip('断网 Chrome 附件简历卡片验收，使用 --run-live')
    from boss_app.services import automation as module
    from boss_app.core.database import get_db
    monkeypatch.setattr(module, 'async_pause', AsyncMock())
    for flag in ('auto_send_resume_enabled', 'auto_exchange_wechat_enabled', 'auto_exchange_phone_enabled'):
        set_setting(flag, 'true')
    set_setting('boss_resume_name', selected_name)
    request_card = '''<li class="message-item item-friend">
        <p>我想要一份您的附件简历，您是否同意</p>
        <button onclick="window.accept++;setTimeout(()=>document.querySelector('[role=dialog]').style.display='block',DIALOG_DELAY)">同意</button>
        <button>拒绝</button><p>或者发送</p>
        <button onclick="window.phone++">电话号码</button><button onclick="window.wechat++">微信号码</button></li>'''.replace('DIALOG_DELAY', str(dialog_delay_ms))
    fixture = HTML[:HTML.index('<li class="message-item')] + request_card + HTML[HTML.index('</ul><div class="toolbar-btn"'):]
    fixture = fixture.replace('window.wechat=window.phone=window.resume=0;', 'window.wechat=window.phone=window.resume=window.accept=0;')

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel='chrome', headless=True)
            try:
                context = await chrome.new_context(viewport={'width': 1280, 'height': 800})
                await context.set_offline(True)
                await context.route('**/*', lambda route: route.fulfill(content_type='text/html', body=fixture))
                browser = BossAutomation()
                browser._shared_context = True
                browser.page = await context.new_page()
                await browser.page.goto('https://www.zhipin.com/web/geek/chat')
                result = await browser.run_chat_monitor_cycle()
                assert [a['action'] for a in result['actions']] == ['resume'], result
                assert result['actions'][0]['status'] == ('request_sent' if expected_sends else 'unconfirmed')
                assert await browser.page.evaluate('[window.accept,window.resume,window.phone,window.wechat]') == [1, expected_sends, 0, 0]
                assert not (await browser.run_chat_monitor_cycle())['actions']
                # 后续来信不会重放已经处理或未确认的发送动作。
                await browser.page.evaluate("""() => {
                    const li=document.createElement('li');li.className='message-item item-friend';
                    li.innerHTML='<p class="text">收到后我会看一下</p>';document.querySelector('.message-list').append(li);
                }""")
                assert not (await browser.run_chat_monitor_cycle())['actions']
                assert await browser.page.evaluate('[window.accept,window.resume,window.phone,window.wechat]') == [1, expected_sends, 0, 0]
                assert get_db().execute("SELECT COUNT(*) FROM contact_actions").fetchone()[0] == 1
            finally:
                await chrome.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('manually_sent', [False, True])
def test_read_resume_request_is_checked_after_monitor_restart_without_repeating_manual_send(test_db, monkeypatch, request, manually_sent):
    if not request.config.getoption('--run-live'):
        pytest.skip('断网 Chrome 简历请求重启验收，使用 --run-live')
    from boss_app.services import automation as module
    monkeypatch.setattr(module, 'async_pause', AsyncMock())
    set_setting('auto_send_resume_enabled', 'false')
    fixture = HTML.replace('对方想与您交换微信', '您好').replace('对方想与您交换电话', '收到')

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel='chrome', headless=True)
            try:
                context = await chrome.new_context(viewport={'width': 1280, 'height': 800})
                await context.set_offline(True)
                await context.route('**/*', lambda route: route.fulfill(content_type='text/html', body=fixture))
                browser = BossAutomation()
                browser._shared_context = True
                browser.page = await context.new_page()
                await browser.page.goto('https://www.zhipin.com/web/geek/chat')
                first = await browser.run_chat_monitor_cycle()
                assert not first['actions']
                if manually_sent:
                    await browser.page.evaluate("""() => {
                        const li=document.createElement('li');li.className='message-item item-myself';
                        li.innerHTML='<p class="text">您的附件简历已发送</p>';document.querySelector('.message-list').append(li);
                    }""")
                set_setting('auto_send_resume_enabled', 'true')
                replacement = BossAutomation()
                replacement._shared_context = True
                replacement.page = browser.page
                assert replacement._chat_current is None
                results = [await replacement.run_chat_monitor_cycle() for _ in range(3)]
                expected = 0 if manually_sent else 1
                assert sum(len(result['actions']) for result in results) == expected
                assert await browser.page.evaluate('[window.resume,window.phone,window.wechat]') == [expected, 0, 0]
                if manually_sent:
                    messages = await browser.read_visible_messages()
                    assert messages[-1]['sender'] == 'me' and messages[-1]['content'].startswith('您的附件简历')
            finally:
                await chrome.close()
    asyncio.run(scenario())


def test_current_job_card_repairs_read_legacy_chat_without_navigation(test_db, monkeypatch, request):
    if not request.config.getoption("--run-live"):
        pytest.skip("离线 Chrome 岗位信息验收，使用 --run-live")
    from boss_app.services import automation as module
    monkeypatch.setattr(module, "async_pause", AsyncMock())
    app_id = add_application({"title": "智能办公助理", "company": "示例科技有限公司", "hr_name": "错误旧名称",
                              "url": "https://www.zhipin.com/job_detail/assistant.html?lid=old"})
    conv_id = get_or_create_conversation(None, "陈女士", "", "")
    add_message(conv_id, "hr", "请发一下简历")
    set_setting("auto_send_resume_enabled", "true")
    fixture = HTML.replace('<span class="company-text">甲公司</span>',
        '<span class="base-info" title="示例科技有限公司 | 人事总监">示例科技... | 人事总监</span>').replace(
        'class="red-dot"', 'class="red-dot" style="display:none"').replace('<div class="chat">', '''
        <div class="chat-title"><span class="name">陈女士</span>
          <span class="base-info" title="示例科技有限公司 | 人事总监">示例科技... | 人事总监</span></div>
        <div class="job-info"><span class="job-name">智能办公助理</span><span class="salary">5-10K</span>
          <span class="job-area">沈阳</span><a href="/job_detail/assistant.html?ka=chat">查看职位</a></div>
        <div class="chat">''')

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width":1280,"height":800})
                documents = []
                context.on("request", lambda req: documents.append(req.url) if req.resource_type == "document" else None)
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=fixture))
                browser = BossAutomation()
                browser._shared_context = True
                browser.page = await context.new_page()
                await browser.page.goto("https://www.zhipin.com/web/geek/chat")
                result = await browser.run_chat_monitor_cycle()
                conv = get_conversation(conv_id)
                assert conv["application_id"] == app_id and conv["job_title"] == "智能办公助理"
                assert conv["hr_company"] == "示例科技有限公司" and conv["salary"] == "5-10K" and conv["city"] == "沈阳"
                assert result["conversation_ids"] == [conv_id] and not result["actions"]
                assert await browser.page.evaluate('[window.resume,window.wechat,window.phone]') == [0,0,0]
                assert len(documents) == 1
            finally:
                await chrome.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("show_header", [True, False])
def test_current_boss_plain_company_and_nested_selection_backfill_job(test_db, monkeypatch, request, show_header):
    if not request.config.getoption("--run-live"):
        pytest.skip("断网 Chrome 当前沟通页结构验收，使用 --run-live")
    from boss_app.services import automation as module
    monkeypatch.setattr(module, "async_pause", AsyncMock())
    conv_id = get_or_create_conversation(None, "陈女士", "示例科技有限公司", "")
    add_message(conv_id, "hr", "请发一下简历")
    set_setting("auto_send_resume_enabled", "true")
    fixture = '''<html><meta charset="utf-8"><style>
      .user-list{width:300px}.chat-conversation{position:absolute;left:36%;top:40px;width:60%}
      .message-item{min-height:40px;width:100%;list-style:none}
      </style><body><ul class="user-list">
      <li role="listitem"><div class="friend-content selected" onclick="window.opened++">
        <span class="name-box"><span class="name-text">陈女士</span><span>示例科技...</span><i class="vline"></i><span>人事总监</span></span></div></li>
      <li role="listitem"><div class="friend-content" onclick="window.wrong++">
        <span class="name-box"><span class="name-text">陈女士</span><span>乙公司</span><i class="vline"></i><span>招聘者</span></span></div></li>
      <li role="listitem"><div class="friend-content" onclick="window.wrong++">
        <span class="name-box"><span class="name-text">小陈女士</span><span>示例科技...</span><i class="vline"></i><span>招聘者</span></span></div></li></ul>
      <div class="chat-conversation"><div class="top-info-content">
        <div class="user-info-wrap" style="HEADER_STYLE"><div class="user-info"><div class="base-info">
          <div class="name-content"><span class="name-text">陈女士</span></div>
          <span>示例科技...</span><i class="vline"></i><span class="base-title">人事总监</span>
        </div></div></div>
        <div class="chat-position-content" style="display:none"><span class="position-name">旧隐藏岗位</span></div>
        <div class="chat-position-content"><div class="position-main"><div class="position-content" ka="geek_chat_job_detail">
          <div class="left-content"><span class="position-name">数据测试</span><span class="salary">5-8K</span><span class="city">沈阳</span></div>
          <div class="right-content"><span>查看职位</span></div></div></div></div>
      </div><ul class="message-list"><li class="message-item item-friend"><p class="text">请发一下简历</p></li>
        <li class="message-item item-myself"><div class="job-info"><span class="job-name">历史消息岗位</span></div></li></ul>
      <button onclick="window.sent++">发简历</button></div>
      <script>window.opened=window.wrong=window.sent=0;</script></body></html>'''.replace("HEADER_STYLE", "" if show_header else "display:none")

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width":1280,"height":800})
                await context.set_offline(True)
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=fixture))
                browser = BossAutomation()
                browser._shared_context = True
                browser.page = await context.new_page()
                documents = []
                context.on("request", lambda req: documents.append(req.url) if req.resource_type == "document" else None)
                await browser.page.goto("https://www.zhipin.com/web/geek/chat")
                rows = await browser.poll_conversation_list()
                assert [(r["company"], r["is_active"]) for r in rows] == [("示例科技...", True), ("乙公司", False), ("示例科技...", False)]
                info = await browser.read_current_chat_info()
                assert info == {"hr_name":"陈女士", "company":"示例科技...", "job_title":"数据测试", "salary":"5-8K", "city":"沈阳", "job_url":""}
                result = await browser.run_chat_monitor_cycle()
                conv = get_conversation(conv_id)
                assert conv["hr_company"] == "示例科技有限公司" and conv["job_title"] == "数据测试"
                assert conv["salary"] == "5-8K" and conv["city"] == "沈阳"
                assert result["conversation_ids"] == [conv_id] and not result["actions"]
                assert await browser.page.evaluate('[window.opened,window.wrong,window.sent]') == [0,0,0]
                # 本机完整公司名与网页截断名可以唯一定位，同名和包含姓名的行都不误点。
                assert await browser.open_conversation_by_name("陈女士", "示例科技有限公司")
                assert await browser.page.evaluate('[window.opened,window.wrong,window.sent]') == [1,0,0]
                assert len(documents) == 1
            finally:
                await chrome.close()
    asyncio.run(scenario())


def test_hidden_dialog_and_notice_badge_sync_through_monitor_api(test_db, monkeypatch, request):
    if not request.config.getoption("--run-live"):
        pytest.skip("离线 Chrome 页面验收，使用 --run-live")
    set_setting("auto_send_resume_enabled", "false")
    import httpx
    from boss_app.main import app, API_TOKEN
    from boss_app.routes import system
    from boss_app.core import monitor as monitor_module
    from boss_app.services import automation as automation_module
    from boss_app.core.monitor import ChatMonitor

    fixture = HTML.replace('class="red-dot"', 'class="notice-badge"').replace(
        "document.querySelector('.red-dot')", "document.querySelector('.notice-badge')"
    ).replace('</body>', '<div class="dialog-wrap" style="display:none">账号异常 违规 冻结 稍后再试</div></body>')
    monkeypatch.setattr(automation_module, "async_pause", AsyncMock())
    monitor = ChatMonitor()
    monkeypatch.setattr(system, "chat_monitor", monitor)
    monkeypatch.setattr(system, "_browser_lifecycle_lock", asyncio.Lock())
    monkeypatch.setattr(system.state, "chat_sync_lock", asyncio.Lock())
    monkeypatch.setattr(system, "ws_manager", SimpleNamespace(broadcast=AsyncMock()))

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width":1280,"height":800})
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=fixture))
                parent = BossAutomation()
                parent._ctx = context
                parent.page = await context.new_page()
                monkeypatch.setattr(system.state, "automation", parent)
                child = await parent.get_chat_automation()
                assert await child.check_page_safety(), "隐藏弹窗不能被当作账号异常"
                rows = await child.poll_conversation_list()
                assert len(rows) == 1 and rows[0]["has_unread"], rows
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                             headers={"Authorization": f"Bearer {API_TOKEN}"}) as client:
                    response = await client.post('/api/monitor/start')
                    assert response.status_code == 200, response.text
                    for _ in range(35):
                        await asyncio.sleep(0.3)
                        if get_messages(1):
                            break
                        assert monitor.running, monitor.task.exception() if monitor.task else monitor.message
                    assert get_messages(1), "监控没有读取未读会话"
                    status = (await client.get('/api/status')).json()
                    assert status["monitor_running"], status
                    assert (await client.post('/api/monitor/stop')).status_code == 200
                    assert not monitor.running
                    assert await child.page.evaluate('[window.resume,window.wechat,window.phone]') == [0,0,0]
            finally:
                await monitor.stop_and_wait()
                await chrome.close()
    asyncio.run(scenario())


def test_loading_and_verification_preserve_page_then_recover(test_db, request):
    if not request.config.getoption("--run-live"):
        pytest.skip("离线 Chrome 页面验收，使用 --run-live")
    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context()
                skeleton = '<html><body>消息 全部 未读<div class="skeleton" style="width:100px;height:50px"></div></body></html>'
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=skeleton))
                parent = BossAutomation()
                parent._ctx = context
                parent.page = await context.new_page()
                chat = await parent.get_chat_automation()
                assert (await chat.chat_page_status())["state"] == "loading"
                assert not chat.page.is_closed() and await parent.get_chat_automation() is chat
                await chat.page.set_content('<html><body><div role="dialog">安全验证 请完成验证</div></body></html>')
                assert (await chat.chat_page_status())["state"] == "verification_required"
                assert not chat.page.is_closed()
                await chat.page.set_content(HTML)
                assert (await chat.chat_page_status())["state"] == "ready"
                assert len(context.pages) == 2
            finally:
                await chrome.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("target", ["main", "chat"])
def test_background_browser_login_preview_and_inputs(test_db, monkeypatch, tmp_path, request, target):
    if not request.config.getoption("--run-live"):
        pytest.skip("离线 Chrome 后台登录验收，使用 --run-live")
    import httpx
    from boss_app.main import app, API_TOKEN
    from boss_app.routes import system
    from boss_app.services import scraper
    import sys
    import ctypes
    import time

    foreground = None
    if sys.platform == "win32":
        from ctypes import wintypes
        foreground = ctypes.windll.user32.GetForegroundWindow
        foreground.restype = wintypes.HWND
        foreground_pid = ctypes.windll.user32.GetWindowThreadProcessId
        foreground_pid.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

    monkeypatch.setenv("BOSS_BROWSER", "chrome")
    monkeypatch.setattr(scraper, "PROFILE_DIR", tmp_path / "profile")
    monkeypatch.setattr(system.state, "browser_sync_lock", asyncio.Lock())
    monkeypatch.setattr(system.state, "chat_sync_lock", asyncio.Lock())
    fixture = '''<html><meta charset="utf-8"><body>
        <input id="phone" style="position:absolute;left:40px;top:40px;width:240px;height:40px">
        <div id="slider" style="position:absolute;left:40px;top:120px;width:240px;height:40px">手动拖动区域</div>
        <script>
        window.entered=false; window.dragged=false;
        document.querySelector('input').onkeydown=e=>{if(e.key==='Enter')window.entered=true};
        document.querySelector('#slider').onmousedown=()=>window.started=true;
        document.onmouseup=()=>{if(window.started)window.dragged=true};
        </script></body></html>'''

    async def scenario():
        browser = BossAutomation()
        monkeypatch.setattr(system.state, "automation", browser)
        samples = []
        phase = "launch"
        process = None

        async def sample_focus():
            while True:
                process_id = wintypes.DWORD()
                hwnd = foreground()
                foreground_pid(hwnd, ctypes.byref(process_id))
                samples.append((phase, hwnd, process_id.value))
                await asyncio.sleep(0.01)

        sampler = asyncio.create_task(sample_focus()) if foreground else None
        await asyncio.sleep(0)
        try:
            await browser.start(open_home=False)
            process = browser._browser_process
            phase = "cookies"
            await browser._ctx.add_cookies([{
                "name": "offline_session", "value": "retained", "domain": "www.zhipin.com",
                "path": "/", "expires": time.time() + 3600,
            }])
            await browser._ctx.route("**/*", lambda route: route.fulfill(content_type="text/html", body=fixture))
            page = browser.page
            if target == "chat":
                phase = "new_chat_tab"
                chat = BossAutomation()
                chat._shared_context = True
                chat._ctx = browser._ctx
                chat.browser_channel = browser.browser_channel
                chat.page = page = await browser.new_background_page()
                browser._chat_automation = chat
                await system.state.browser_sync_lock.acquire()
            phase = "navigate"
            await page.goto("https://www.zhipin.com/web/user/")
            phase = "version"
            cdp = await browser._ctx.new_cdp_session(page)
            version = await cdp.send("Browser.getVersion")
            assert "HeadlessChrome" not in version["userAgent"]
            window = await cdp.send("Browser.getWindowForTarget")
            assert window["bounds"]["windowState"] == "normal"
            await cdp.detach()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                         headers={"Authorization": f"Bearer {API_TOKEN}"}) as client:
                phase = "preview"
                preview = await client.get(f"/api/system/browser-preview?target={target}")
                assert preview.status_code == 200
                assert preview.headers["cache-control"] == "no-store"
                assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")
                assert int.from_bytes(preview.content[16:20], "big") == 1280
                assert int.from_bytes(preview.content[20:24], "big") == 800
                for payload in (
                    {"action": "click", "x": 80, "y": 60},
                    {"action": "text", "text": "后台输入7"},
                    {"action": "key", "key": "Backspace"},
                    {"action": "key", "key": "Enter"},
                    {"action": "drag", "x": 80, "y": 140, "end_x": 220, "end_y": 140},
                ):
                    phase = payload["action"]
                    response = await client.post("/api/system/browser-input", json={**payload, "target": target})
                    assert response.status_code == 200, response.text
                assert await page.locator("input").input_value() == "后台输入"
                assert await page.evaluate("window.entered && window.dragged")
                assert len(browser._ctx.pages) == (2 if target == "chat" else 1)
                if target == "chat":
                    phase = "session_status"
                    status = (await client.get("/api/system/session?target=chat")).json()
                    assert status["state"] == "login_required"
                    assert browser.page.url == "about:blank"
                if foreground:
                    assert samples and all(pid != browser._browser_process.pid for _, _, pid in samples), (
                        f"后台浏览器抢到前台：browser={browser._browser_process.pid}, foreground={sorted(set(samples))}"
                    )
        finally:
            if sampler:
                sampler.cancel()
                await asyncio.gather(sampler, return_exceptions=True)
            if target == "chat" and system.state.browser_sync_lock.locked():
                system.state.browser_sync_lock.release()
            await browser.close()
            if process is not None:
                assert process.returncode is not None
        if target == "main":
            restored = BossAutomation()
            try:
                await restored.start(open_home=False)
                cookies = await restored._ctx.cookies("https://www.zhipin.com/")
                assert any(cookie["name"] == "offline_session" and cookie["value"] == "retained" for cookie in cookies)
            finally:
                await restored.close()
    asyncio.run(scenario())
