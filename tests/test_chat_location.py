"""Read work-location cards in a browser with all network access disabled."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright

from boss_app.models.conversation import get_or_create_conversation
from boss_app.models.message import get_messages, replace_conversation_messages
from boss_app.models.settings import set_setting
from boss_app.routes.conversations import _clean_messages_for_web
from boss_app.services.automation import BossAutomation


ADDRESS = "测试市示例区示例路88号互联网创业基地A10栋3层302室"
PROMPT = "您是否接受此工作地点？"


def location_card(address_html, *, classes="item-friend", tall=True):
    height = 460 if tall else 80
    return f'''<li class="message-item {classes}">
      <p class="text">{PROMPT}</p><div class="map-card">
      <div class="map-image" style="height:{height}px;background:#eee"></div>
      {address_html}</div>
      <button disabled onclick="window.clicks++">暂不考虑</button>
      <button disabled onclick="window.clicks++">可以接受</button></li>'''


@pytest.mark.parametrize("case", ["title", "ellipsis", "generic-title", "text-fallback", "different-rooms"])
def test_full_location_survives_browser_sync_and_api(test_db, request, case):
    if not request.config.getoption("--run-live"):
        pytest.skip("断网 Chrome 地点卡片验收，使用 --run-live")
    if case == "title":
        cards = location_card(f'<p class="location-address" title="{ADDRESS}">互联网创业基地A10栋…</p>')
    elif case == "ellipsis":
        cards = location_card(f'<div class="location-address" style="max-width:180px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{ADDRESS}</div>')
    elif case == "generic-title":
        cards = location_card(f'<p title="{ADDRESS}">互联网创业基地…</p>')
    elif case == "text-fallback":
        cards = location_card(f'<p>{ADDRESS}</p>')
    else:
        prefix = "测试市示例区示例路88号" + "很长的测试楼宇名称" * 9
        addresses = [prefix + "A栋301室", prefix + "B栋302室"]
        cards = ''.join(location_card(f'<p class="location-address">{address}</p>') for address in addresses)
    expected_addresses = addresses if case == "different-rooms" else [ADDRESS]
    cards += '<li class="message-item item-myself"><p class="text">工作地点我可以接受。</p><span>送达</span></li>'
    cards += '<li class="message-item item-friend"><p class="text">邮件地址是 hr@example.invalid</p></li>'
    # A hidden old card must not be imported into the selected conversation.
    cards += location_card('<p class="location-address">不应出现的旧地址</p>').replace('<li ', '<li style="display:none" ', 1)
    fixture = '''<html><meta charset="utf-8"><style>
      .chat{position:absolute;left:36%;top:20px;width:60%}
      .message-item{min-height:40px;width:100%;list-style:none}
      .text{display:block;min-width:160px}.map-card{width:420px}
      </style><body><div class="chat"><ul class="message-list">''' + cards + '''</ul></div>
      <script>window.clicks=0;</script></body></html>'''

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width": 1280, "height": 900}, offline=True)
                await context.route("**/*", lambda route: route.abort())
                page = await context.new_page()
                await page.set_content(fixture)
                browser = BossAutomation()
                browser.page = page
                browser._shared_context = True
                browser.check_page_safety = AsyncMock(return_value=True)
                messages = await browser.read_visible_messages()
                assert [msg["content"] for msg in messages] == [
                    *(PROMPT + "\n工作地址：" + address for address in expected_addresses),
                    "工作地点我可以接受。", "邮件地址是 hr@example.invalid",
                ]
                assert [msg["sender"] for msg in messages] == [*("hr" for _ in expected_addresses), "me", "hr"]
                assert await page.evaluate("window.clicks") == 0
                conv_id = get_or_create_conversation(None, "测试招聘方", "示例公司", "示例岗位")
                replace_conversation_messages(conv_id, messages)
                saved = _clean_messages_for_web(get_messages(conv_id))
                assert [msg["content"] for msg in saved] == [msg["content"] for msg in messages]
            finally:
                await chrome.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("case,expected_clicks,expected_status", [
    ("enabled", 1, "accepted"), ("nested", 1, "accepted"),
    ("off", 0, None), ("disabled", 0, None), ("ancestor-disabled", 0, None),
    ("already-accepted", 0, None), ("ambiguous", 0, None), ("wrong-chat", 0, None),
    ("same-address", 2, "accepted"), ("card-receipt", 1, "accepted"),
    ("no-receipt", 1, "unconfirmed"), ("old-receipt", 1, "unconfirmed"),
    ("failed-receipt", 1, "unconfirmed"),
])
def test_monitor_clicks_only_enabled_location_requests_once(test_db, request, case, expected_clicks, expected_status):
    if not request.config.getoption("--run-live"):
        pytest.skip("断网 Chrome 自动接受地点验收，使用 --run-live")
    if case == "off":
        set_setting("auto_accept_location_enabled", "false")
    accept = '<button class="accept" onclick="acceptLocation(this)">可以接受</button>'
    if case == "nested":
        accept = '<div class="accept-btn" onclick="acceptLocation(this)"><span>可以接受</span></div>'
    if case == "disabled":
        accept = accept.replace('<button ', '<button disabled ')
    if case == "ancestor-disabled":
        accept = '<div class="disabled">' + accept + '</div>'
    if case == "ambiguous":
        accept += accept
    marker = '<span>已接受</span>' if case == "already-accepted" else ''
    card = f'''<li class="message-item item-friend" data-id="location-1">
      <p class="text">{PROMPT}</p><div class="map-card" style="height:460px"></div>
      <p class="location-address" title="{ADDRESS}">互联网创业基地…</p>{marker}
      <button onclick="window.rejects++">暂不考虑</button>{accept}</li>'''
    if case == "same-address":
        card += card.replace('location-1', 'location-2')
    if case == "old-receipt":
        card = '<li class="message-item item-myself"><p class="text">工作地点我可以接受。</p><span>送达</span></li>' + card
    name = "另一位招聘方" if case == "wrong-chat" else "陈女士"
    fixture = '''<html><meta charset="utf-8"><style>
      .chat{position:absolute;left:36%;top:40px;width:60%}
      .message-item{min-height:40px;width:100%;list-style:none}
      .accept-btn{display:inline-block;min-width:80px;cursor:pointer}
      </style><body>''' + f'<div class="chat-title"><span class="name">{name}</span><span class="company-text">甲公司</span></div>' + '''
      <div class="chat"><ul class="message-list">''' + card + '''</ul></div><script>
      window.clicks=window.rejects=0;window.mode=MODE;
      function acceptLocation(node){
        window.clicks++;
        const card=node.closest('li');
        card.querySelectorAll('button,.accept-btn').forEach(el=>el.setAttribute('disabled',''));
        if(window.mode==='no-receipt'||window.mode==='old-receipt')return;
        if(window.mode==='card-receipt'){
          const marker=document.createElement('span');marker.textContent='已接受';card.append(marker);return;
        }
        setTimeout(()=>{
          const reply=document.createElement('li');reply.className='message-item item-myself';
          const status=window.mode==='failed-receipt'?'发送失败':'送达';
          reply.innerHTML='<p class="text">工作地点我可以接受。</p><span>'+status+'</span>';
          document.querySelector('.message-list').append(reply);
        },150);
      }
      </script></body></html>'''.replace('MODE', json.dumps(case))

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context(viewport={"width": 1280, "height": 900}, offline=True)
                await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=fixture))
                page = await context.new_page()
                await page.goto("https://www.zhipin.com/web/geek/chat")
                browser = BossAutomation()
                browser.page = page
                browser._shared_context = True
                browser.check_page_safety = AsyncMock(return_value=True)
                browser.open_conversation_by_name = AsyncMock(return_value=True)
                browser.poll_conversation_list = AsyncMock(return_value=[{
                    "hr_name": "陈女士", "company": "甲公司", "job_title": "AI开发", "has_unread": True,
                }])
                result = await browser.run_chat_monitor_cycle()
                assert [action["status"] for action in result["actions"]] == [expected_status] * expected_clicks
                assert await page.evaluate("[window.clicks,window.rejects]") == [expected_clicks, 0]
                assert not (await browser.run_chat_monitor_cycle())["actions"]
                assert await page.evaluate("window.clicks") == expected_clicks
            finally:
                await chrome.close()
    asyncio.run(scenario())
