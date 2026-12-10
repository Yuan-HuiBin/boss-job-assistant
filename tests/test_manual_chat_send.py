"""手动回复的发送回执与等待时间；使用隔离会话和离线页面。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from boss_app.models.conversation import get_or_create_conversation
from boss_app.models.message import get_messages
from boss_app.routes import conversations
from boss_app.services.automation import BossAutomation


@pytest.mark.parametrize("confirmed", [False, True])
def test_manual_send_waits_for_typing_and_only_saves_confirmed_message(test_db, monkeypatch, confirmed):
    conv_id = get_or_create_conversation(None, "示例招聘方", "示例公司", "示例岗位")
    text = "较长的回复内容。" * 80
    chat = SimpleNamespace(open_conversation_by_name=AsyncMock(return_value=True),
                           send_message=AsyncMock(return_value=confirmed))
    monkeypatch.setattr(conversations.state, "automation", SimpleNamespace(get_chat_automation=AsyncMock(return_value=chat)))
    monkeypatch.setattr(conversations.state, "chat_sync_lock", asyncio.Lock())
    monkeypatch.setattr(conversations.ws_manager, "broadcast", AsyncMock())
    timeouts = []

    async def wait_for(awaitable, *, timeout):
        timeouts.append(timeout)
        return await awaitable

    monkeypatch.setattr(conversations.asyncio, "wait_for", wait_for)
    request = conversations.SendMessageRequest(content=text)
    if confirmed:
        result = asyncio.run(conversations.send_manual_message(conv_id, request))
        assert result["browser_sent"]
        messages = get_messages(conv_id)
        assert len(messages) == 1 and messages[0]["content"] == text
        assert messages[0]["delivery_status"] == "已发送"
    else:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(conversations.send_manual_message(conv_id, request))
        assert "未确认消息送达" in exc.value.detail
        assert get_messages(conv_id) == []
    assert timeouts[-1] > len(text) * 0.04 + 6
    chat.send_message.assert_awaited_once_with(text, False)


CHAT = """<html><meta charset="utf-8"><style>
.chat {position:absolute;left:38%;top:30px;width:60%}
.message-item {width:500px;min-height:50px} .status,.time {display:block}
textarea {width:450px;height:60px}
</style><body><ul class="user-list"><li><span class="name-text">示例招聘方</span></li></ul>
<div class="chat"><ul class="message-list">
<li class="message-item item-myself"><span class="time">10:00</span><p class="text">同样的回复</p><span class="status">已读</span></li>
</ul><textarea id="chat-input"></textarea></div>
<script>
window.mode='reply';window.submissions=0;
const input=document.querySelector('textarea');
const messages=document.querySelector('.message-list');
input.addEventListener('keydown',event=>{
 if(event.key!=='Enter')return;event.preventDefault();window.submissions++;
 if(window.mode==='drop')return;
 const item=document.createElement('li');item.className='message-item item-myself';
 const time=document.createElement('span');time.className='time';time.textContent='10:0'+window.submissions;
 const text=document.createElement('p');text.className='text';text.textContent=input.value;
 const status=document.createElement('span');status.className='status';status.textContent='发送中';
 item.append(time,text,status);messages.append(item);input.value='';
 if(window.mode!=='pending'){
  status.textContent='送达';
  const reply=document.createElement('li');reply.className='message-item item-friend';
  reply.innerHTML='<p class="text">好的，已收到</p>';messages.append(reply);
 }
});
</script></body></html>"""


def test_main_chat_confirms_new_outbound_even_after_hr_reply(test_db, monkeypatch, request):
    if not request.config.getoption("--run-live"):
        pytest.skip("本机 Chrome 离线发送回执验收，使用 --run-live")
    from playwright.async_api import async_playwright
    from boss_app.services import automation as module
    monkeypatch.setattr(module, "async_pause", AsyncMock())

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(offline=True, viewport={"width":1280,"height":800})
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=CHAT))
                browser = BossAutomation()
                browser._shared_context = True
                browser.page = await context.new_page()
                await browser.page.goto("https://www.zhipin.com/web/geek/chat")
                assert await browser.send_message("我有相关经验")
                visible = await browser.read_visible_messages()
                assert visible[-1]["sender"] == "hr" and visible[-2]["status"] == "送达"
                await browser.page.evaluate("window.mode='pending'")
                assert not await browser.send_message("仍在发送中的消息")
                assert (await browser.read_visible_messages())[-1]["status"] == "发送中"
                await browser.page.evaluate("window.mode='drop'")
                assert not await browser.send_message("同样的回复"), "旧消息不能充当本次发送的成功回执"
                await browser.page.evaluate("window.mode='reply'")
                assert await browser.send_message("同样的回复")
                assert await browser.page.evaluate("window.submissions") == 4
            finally:
                await chrome.close()
    asyncio.run(scenario())
