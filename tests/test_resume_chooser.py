"""用断网浏览器复现同意 → 选中文件 → 启用发送 → 新回执的完整流程。"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright

from boss_app.core.database import get_db
from boss_app.models.conversation import get_conversation
from boss_app.models.settings import set_setting
from boss_app.services.automation import BossAutomation


RESUME_NAME = "示例求职者-AI应用开发工程师.docx"

HTML = """<html><meta charset="utf-8"><style>
.user-list {width:300px} .chat {position:absolute;left:36%;top:30px;width:60%}
.message-item {min-height:40px;list-style:none;width:100%}
.resume-window {position:fixed;left:40%;top:25%;padding:30px;background:white}
.resume-row {padding:10px}.selected {outline:1px solid teal}
</style><body>
<ul class="user-list"><li class="active"><span class="name-text">陈女士</span>
<span class="company-text">甲公司</span><i class="red-dot">1</i><p class="preview"></p></li></ul>
<div class="chat"><ul class="message-list">
<li class="message-item item-friend"><p>我想要一份您的附件简历，您是否同意</p>
<button onclick="window.accept++;setTimeout(()=>document.querySelector('.resume-window').hidden=false,120)">同意</button>
<button>拒绝</button></li></ul><button onclick="window.toolbar++">发简历</button></div>
<div class="boss-popup__content" hidden><div class="resume-window" hidden>
<h3>请选择要发送的简历</h3><p>已上传附件</p>
<div class="resume-row" onclick="choose(this)"><span>示例求职者-AI应用开发工程师.docx</span>
<span>更新于2026.09.07 16:55</span><a onclick="event.stopPropagation();window.preview++">预览</a></div>
<div class="resume-row" onclick="choose(this)"><span>示例求职者-Java开发工程师-1年.pdf</span><a>预览</a></div>
<button class="send disabled" disabled onclick="send()"><span>发送</span></button></div></div>
<script>
window.accept=window.submits=window.toolbar=window.preview=0;window.picked='';
window.receiptMode='new';window.enableSend=true;
document.querySelector('.boss-popup__content').hidden=false;
document.querySelector('.user-list li').onclick=()=>document.querySelector('.red-dot').style.display='none';
function choose(row) {
  document.querySelectorAll('.resume-row').forEach(el=>el.classList.remove('selected'));
  row.classList.add('selected');window.picked=row.querySelector('span').textContent;
  if(window.enableSend)setTimeout(()=>{
    const btn=document.querySelector('.send');btn.disabled=false;btn.classList.remove('disabled');
  },150);
}
function addReceipt(target) {
  const li=document.createElement('li');li.className='message-item item-system';
  li.textContent='您的附件简历 示例求职者-AI... 已发送给Boss 点击查看附件';target.append(li);
}
function send() {
  window.submits++;document.querySelector('.resume-window').hidden=true;
  if(window.receiptMode==='new')setTimeout(()=>addReceipt(document.querySelector('.message-list')),180);
  if(window.receiptMode==='sidebar')document.querySelector('.preview').textContent='您的附件简历 已发送给Boss';
}
</script></body></html>"""


@pytest.mark.parametrize("case,selected_name,submits,confirmed", [
    ("nested", RESUME_NAME, 1, True),
    ("roleless", RESUME_NAME, 1, True),
    ("unset", "", 0, False),
    ("wrong", "另一个版本.docx", 0, False),
    ("partial", "AI应用开发工程师.docx", 0, False),
    ("no-receipt", RESUME_NAME, 1, False),
    ("old-receipt", RESUME_NAME, 1, False),
    ("sidebar-receipt", RESUME_NAME, 1, False),
    ("disabled", RESUME_NAME, 0, False),
    ("ambiguous-buttons", RESUME_NAME, 0, False),
])
def test_resume_selection_requires_exact_file_and_new_receipt(test_db, monkeypatch, request, case, selected_name, submits, confirmed):
    if not request.config.getoption("--run-live"):
        pytest.skip("断网 Chrome 简历选择验收，使用 --run-live")
    monkeypatch.setattr("boss_app.services.automation.async_pause", AsyncMock())
    set_setting("boss_resume_name", selected_name)
    set_setting("auto_send_resume_enabled", "true")
    fixture = HTML.replace('boss-popup__content', 'popup-shell') if case == "roleless" else HTML
    if case == "ambiguous-buttons":
        fixture = fixture.replace('<button class="send disabled"', '<button onclick="window.submits++">发送</button><button class="send disabled"')

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width": 1280, "height": 800})
                await context.set_offline(True)
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=fixture))
                browser = BossAutomation()
                browser._shared_context = True
                browser.page = await context.new_page()
                await browser.page.goto("https://www.zhipin.com/web/geek/chat")
                if case == "roleless":
                    # 只保留标题和发送按钮，不依赖任何弹窗 class 或 role。
                    await browser.page.locator('.popup-shell').evaluate("el=>el.hidden=false")
                if case in {"no-receipt", "old-receipt"}:
                    await browser.page.evaluate("window.receiptMode='none'")
                if case == "old-receipt":
                    # 历史同文回执不算本次成功，也不参与本用例的监控请求判断。
                    await browser.page.evaluate("addReceipt(document.querySelector('.message-list'))")
                if case == "sidebar-receipt":
                    await browser.page.evaluate("window.receiptMode='sidebar'")
                if case == "disabled":
                    await browser.page.evaluate("window.enableSend=false")
                if case == "old-receipt":
                    success = await browser.send_resume()
                    assert success is confirmed
                else:
                    result = await browser.run_chat_monitor_cycle()
                    assert len(result["actions"]) == 1, result
                    action = result["actions"][0]
                    assert action["status"] == ("request_sent" if confirmed else "unconfirmed")
                    assert bool(get_conversation(action["conversation_id"])["resume_sent"]) is confirmed
                    assert not (await browser.run_chat_monitor_cycle())["actions"]
                    assert get_db().execute("SELECT count(*) FROM contact_actions").fetchone()[0] == 1
                assert await browser.page.evaluate('[window.accept,window.submits,window.toolbar,window.preview]') == [1, submits, 0, 0]
                assert browser._resume_submission_attempted is bool(submits)
                if case == "ambiguous-buttons":
                    assert browser._resume_send_stage == "send_button_ambiguous"
                if submits:
                    assert await browser.page.evaluate('window.picked') == RESUME_NAME
                if confirmed:
                    messages = await browser.read_visible_messages()
                    assert messages[-1]["sender"] == "me" and messages[-1]["status"] == "已发送"
            finally:
                await chrome.close()
    asyncio.run(scenario())


def test_centered_manual_resume_receipt_prevents_resending(test_db, monkeypatch, request):
    if not request.config.getoption("--run-live"):
        pytest.skip("断网 Chrome 手动简历回执验收，使用 --run-live")
    monkeypatch.setattr("boss_app.services.automation.async_pause", AsyncMock())
    set_setting("boss_resume_name", RESUME_NAME)
    set_setting("auto_send_resume_enabled", "true")

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width": 1280, "height": 800})
                await context.set_offline(True)
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=HTML))
                browser = BossAutomation()
                browser._shared_context = True
                browser.page = await context.new_page()
                await browser.page.goto("https://www.zhipin.com/web/geek/chat")
                await browser.page.evaluate("addReceipt(document.querySelector('.message-list'))")
                result = await browser.run_chat_monitor_cycle()
                assert not result["actions"]
                assert await browser.page.evaluate('[window.accept,window.submits,window.toolbar]') == [0, 0, 0]
                messages = await browser.read_visible_messages()
                assert messages[-1]["sender"] == "me" and messages[-1]["status"] == "已发送"
            finally:
                await chrome.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("variant", ["hidden-copy", "spaced", "anchor", "confirm", "split", "roleless-spaced", "already-open", "hidden-file"])
def test_send_button_variants_click_once_after_selecting_file(test_db, monkeypatch, request, variant):
    if not request.config.getoption("--run-live"):
        pytest.skip("断网 Chrome 发送按钮结构验收，使用 --run-live")
    monkeypatch.setattr("boss_app.services.automation.async_pause", AsyncMock())
    events = []
    monkeypatch.setattr("boss_app.services.chat_page.record_event", lambda *args, **kwargs: events.append((args, kwargs)))
    set_setting("boss_resume_name", RESUME_NAME)
    send = '<button class="send disabled" disabled onclick="send()"><span>发送</span></button>'
    variants = {
        "hidden-copy": send + '<button style="display:none">发送</button>',
        "spaced": send.replace("发送", "发 送"),
        "anchor": '<a class="send btn-sure-v2 btn-confirm disabled" onclick="send()"><span>发 送</span></a>',
        "confirm": send.replace("发送", "确定"),
        "split": send.replace('<span>发送</span>', '<span>发</span><span>送</span>'),
        "roleless-spaced": send.replace("发送", "发 送"),
        "already-open": send,
        "hidden-file": send,
    }
    fixture = HTML.replace(send, variants[variant])
    if variant == "roleless-spaced":
        fixture = fixture.replace('boss-popup__content', 'popup-shell')
    if variant == "hidden-file":
        fixture = fixture.replace('<p>已上传附件</p>', f'<p>已上传附件</p><span hidden>{RESUME_NAME}</span>')

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width": 1280, "height": 800})
                await context.set_offline(True)
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=fixture))
                browser = BossAutomation()
                browser._shared_context = True
                browser.page = await context.new_page()
                await browser.page.goto("https://www.zhipin.com/web/geek/chat")
                if variant == "already-open":
                    await browser.page.locator('.resume-window').evaluate("el=>el.hidden=false")
                assert await browser.send_resume()
                assert await browser.page.evaluate('[window.accept,window.submits,window.toolbar,window.preview]') == [0 if variant == "already-open" else 1, 1, 0, 0]
                assert await browser.page.evaluate('window.picked') == RESUME_NAME
                stages = [event[1]['state'] for event in events if event[0] == ('resume_send',)]
                assert stages[-5:] == ['file_selected', 'send_button_ready', 'submit_attempted', 'waiting_receipt', 'confirmed']
                assert RESUME_NAME not in str(events)
            finally:
                await chrome.close()
    asyncio.run(scenario())
