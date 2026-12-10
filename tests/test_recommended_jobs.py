"""用断网 Chrome 验证推荐入口、卡片范围和滚动加载。"""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from boss_app.services.automation import BossAutomation
from boss_app.services.scraper import BrowserSessionError


def card(key, title="Python 开发", *, salary="15-20K", closed=False, href=None):
    href = href or f"/job_detail/{key}.html"
    return (f'<div class="card-area"><div class="job-card-wrap"><li class="job-card-box {"is-close" if closed else ""}">'
            f'<a class="job-name" href="{href}">{title}</a><span class="job-salary">{salary}</span>'
            '<ul class="tag-list"><li>1-3年</li><li>本科</li></ul>'
            '<span class="boss-name">样本科技</span><span class="company-location">上海</span></li></div></div>')


def require_browser(request):
    if not request.config.getoption("--run-live"):
        pytest.skip("断网 Chrome 推荐列表验收，使用 --run-live")


def test_offline_recommendation_tab_excludes_search_and_sidebar_and_loads_next_batch(test_db, request):
    require_browser(request)
    from playwright.async_api import async_playwright

    items = (card("a", "推荐算法工程师") + card("a", href="/job_detail/a.html?lid=duplicate") +
             card("b", "安全验证开发工程师", salary="") + card("closed", closed=True) +
             card("external", href="https://evil.test/job_detail/external.html"))
    content = f'''<style>.job-list-container {{height:210px;overflow-y:auto}} .job-card-box {{height:90px}}</style>
        <a class="synthesis" ka="jobs_recommend_tab_click" onclick="activate()">推荐</a>
        <a class="active" id="search-tab">搜索</a>
        <div class="job-recommend-result"><div class="job-list-container"><ul class="rec-job-list">{card("search-only")}</ul></div></div>
        <aside>{card("sidebar", "相似职位")}</aside>
        <script>
        history.replaceState(null,'','/web/geek/jobs?query=旧搜索词&city=101010100');
        window.clicks=0; window.loads=0;
        function activate() {{
            window.clicks++;
            document.querySelector('.synthesis').classList.add('active');
            document.querySelector('#search-tab').classList.remove('active');
            history.replaceState(null,'','/web/geek/jobs?city=101020100');
            document.querySelector('.rec-job-list').innerHTML={json.dumps(items)};
        }}
        document.querySelector('.job-list-container').addEventListener('scroll', () => {{
            window.loads++;
            setTimeout(() => document.querySelector('.rec-job-list').insertAdjacentHTML('beforeend', {json.dumps(card("c", "数据开发"))}), 20);
        }});
        </script>'''

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context()
                await context.set_offline(True)
                await context.route('**/*', lambda route: route.fulfill(content_type='text/html', body='<meta charset="utf-8">' + content))
                browser = BossAutomation()
                browser.page = await context.new_page()
                browser.is_logged_in_page = AsyncMock(return_value=True)
                browser._login_prompt_visible = AsyncMock(return_value=False)
                jobs = await browser.recommended_jobs(max_pages=2)
                assert [item['url'].split('/')[-1] for item in jobs] == ['a.html', 'b.html', 'c.html']
                assert jobs[0]['title'] == '推荐算法工程师' and jobs[1]['salary'] == ''
                assert jobs[0]['company'] == '样本科技' and jobs[0]['city'] == '上海'
                assert jobs[0]['experience'] == '1-3年' and jobs[0]['education'] == '本科'
                assert await browser.page.evaluate('window.clicks') == 1
                assert await browser.page.evaluate('window.loads') == 1
                assert browser.page.url.endswith('?city=101020100')
            finally:
                await chrome.close()
    asyncio.run(scenario())


def test_offline_empty_loading_wrong_source_and_security_states(test_db, request):
    require_browser(request)
    from playwright.async_api import async_playwright

    tab = '<a class="synthesis active" ka="jobs_recommend_tab_click">推荐</a>'
    panel = '<div class="job-recommend-result">{}</div>'
    cases = [
        ('empty', tab + panel.format('<div class="job-empty">暂无推荐岗位</div>'), None),
        ('loading', tab + panel.format('<div class="job-loading">加载中</div>'), '加载超时'),
        ('wrong-tab', tab.replace('synthesis active', 'synthesis') + panel.format('<ul class="rec-job-list">' + card('wrong') + '</ul>'), '入口未选中'),
        ('query', tab + panel.format('<ul class="rec-job-list">' + card('search') + '</ul>') +
         '<script>history.replaceState(null,"","/web/geek/jobs?query=Python")</script>', '入口未选中'),
        ('challenge', tab + panel.format('<ul class="rec-job-list">' + card('verify', '安全验证开发工程师') + '</ul>') +
         '<div role="dialog">请完成安全验证，拖动滑块</div>', '安全验证'),
        ('restricted', tab + '<div role="alert">账号异常，限制使用</div>', '账号异常'),
        ('login', tab + panel.format('<div class="job-empty">暂无岗位</div>'), '登录'),
        ('foreign', '<script>history.replaceState(null,"","/gongsi/other.html")</script>', '未能打开'),
    ]

    async def scenario():
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                context = await chrome.new_context()
                await context.set_offline(True)
                fixture = ['']
                await context.route('**/*', lambda route: route.fulfill(content_type='text/html', body='<meta charset="utf-8">' + fixture[0]))
                browser = BossAutomation()
                browser.page = await context.new_page()
                browser._login_prompt_visible = AsyncMock(return_value=False)
                original_wait = browser.page.wait_for_function

                async def short_wait(expression, **kwargs):
                    return await original_wait(expression, **{**kwargs, 'timeout': 250})

                browser.page.wait_for_function = short_wait
                for name, html, reason in cases:
                    fixture[0] = html
                    browser.is_logged_in_page = AsyncMock(return_value=name != 'login')
                    if reason:
                        with pytest.raises(BrowserSessionError, match=reason):
                            await browser.recommended_jobs()
                    else:
                        assert await browser.recommended_jobs() == []
            finally:
                await chrome.close()
    asyncio.run(scenario())
