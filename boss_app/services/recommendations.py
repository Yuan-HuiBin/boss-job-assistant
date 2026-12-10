"""读取 BOSS 账号的推荐列表，保持站内顺序。"""

from urllib.parse import parse_qs, urlsplit

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from .scraper import BrowserSessionError


RECOMMEND_URL = "https://www.zhipin.com/web/geek/job-recommend"

# 当前站点搜索和推荐共用 /web/geek/jobs，必须同时核对选中的入口和列表范围。
_DOM = r"""
    const visible = el => {
        if (!el || !el.getBoundingClientRect().width || !el.getBoundingClientRect().height) return false;
        for (let node = el; node; node = node.parentElement) {
            const style = getComputedStyle(node);
            if (style.display === 'none' || style.visibility === 'hidden' ||
                style.opacity === '0' || node.getAttribute('aria-hidden') === 'true') return false;
        }
        return true;
    };
    const tabs = [...document.querySelectorAll('[ka="jobs_recommend_tab_click"], a.recommend-job-btn')];
    const tab = tabs.find(visible) || [...document.querySelectorAll('a, button, [role="tab"]')]
        .find(el => visible(el) && /^(推荐|推荐职位)$/.test(el.innerText.trim()));
    const active = !!tab && (tab.classList.contains('active') || tab.getAttribute('aria-selected') === 'true');
    const list = [...document.querySelectorAll('.rec-job-list')].find(visible);
    const panel = [...document.querySelectorAll('.job-recommend-result')].find(visible);
    const links = list ? [...list.querySelectorAll('a[href*="/job_detail/"]')].filter(visible) : [];
    const loading = !!panel && [...panel.querySelectorAll('.job-loading, .loading-wait, [aria-busy="true"]')].some(visible);
    const empty = !!panel && [...panel.querySelectorAll('.job-empty, .job-empty-wrap, .data-tips')]
        .some(el => visible(el) && /暂无|没有|未找到|无合适|无符合/.test(el.innerText));
"""

_STATE_JS = "() => {" + _DOM + r"""
    return {tab: !!tab, active, loading, empty, count: links.length,
            signature: links.map(el => el.getAttribute('href')).join('|')};
}
"""
_READY_JS = "() => {" + _DOM + "return active && !loading && (links.length > 0 || empty); }"

_EXTRACT_JS = "() => {" + _DOM + r"""
    if (!active || loading || !list) return [];
    const seen = new Set();
    const jobs = [];
    for (const link of links) {
        const url = new URL(link.href, location.href);
        if (url.protocol !== 'https:' || !['www.zhipin.com', 'zhipin.com'].includes(url.hostname) ||
            !/^\/job_detail\/[^/]+\.html$/.test(url.pathname) || seen.has(url.pathname)) continue;
        const card = link.closest('.job-card-box, .job-card-wrapper, .job-card-wrap, .card-area') || link.closest('li');
        if (!card || !list.contains(card) || card.classList.contains('is-close')) continue;
        const text = selector => (card.querySelector(selector)?.innerText || '').trim();
        const title = text('.job-name') || link.innerText.trim();
        if (!title) continue;
        seen.add(url.pathname);
        const tags = [...card.querySelectorAll('.tag-list li')].map(el => el.innerText.trim());
        jobs.push({title, url: 'https://www.zhipin.com' + url.pathname,
            company: text('.company-name, .boss-name'), salary: text('.job-salary, .salary'),
            city: text('.job-area, .company-location, .job-location'),
            experience: tags.find(s => /经验|年|应届/.test(s)) || '',
            education: tags.find(s => /学历|本科|专科|硕士|博士|高中|中专/.test(s)) || '', description: ''});
    }
    return jobs;
}
"""


async def _check(browser, *, require_mode=True):
    browser._ensure_security_check_clear()
    browser._verify_boss_navigation()
    if not await browser.check_page_safety():
        raise BrowserSessionError(browser.page_safety_error or "BOSS 推荐页暂时不可用")
    parsed = urlsplit(browser.page.url)
    if parsed.path.rstrip('/') not in {'/web/geek/jobs', '/web/geek/job', '/web/geek/job-recommend'}:
        raise BrowserSessionError("未能打开 BOSS 推荐列表，请检查登录或页面状态")
    if require_mode:
        query = parse_qs(parsed.query)
        status = await browser.page.evaluate(_STATE_JS)
        if query.get('query', [''])[0].strip() or not status['active']:
            raise BrowserSessionError("BOSS 推荐入口未选中，已停止读取，请检查推荐页面")


async def read_jobs(browser, max_pages=3):
    """只读取推荐标签下的卡片，最多加载三批；不回退到关键词搜索。"""
    try:
        browser._ensure_security_check_clear()
        await browser.page.goto(RECOMMEND_URL, wait_until="domcontentloaded", timeout=20000)
        await _check(browser, require_mode=False)
        await browser.page.wait_for_function("() => {" + _DOM + "return !!tab; }", timeout=15000)
        await browser.page.evaluate("() => {" + _DOM + "if (tab && !active) tab.click(); }")
        await browser.page.wait_for_function(_READY_JS, timeout=15000)
        await _check(browser)
        if not await browser.is_logged_in_page():
            raise BrowserSessionError("BOSS 推荐页尚未登录，请先完成登录")
        jobs, seen = [], set()
        for batch in range(min(3, max(1, max_pages))):
            await _check(browser)
            snapshot = await browser.page.evaluate(_STATE_JS)
            items = await browser.page.evaluate(_EXTRACT_JS)
            if snapshot['count'] and not items:
                raise BrowserSessionError("BOSS 推荐岗位卡片未能读取，请检查页面后重试")
            for item in items:
                if item['url'] not in seen:
                    seen.add(item['url'])
                    jobs.append(item)
            if snapshot['empty'] or batch + 1 >= min(3, max(1, max_pages)):
                break
            scrolled = await browser.page.evaluate("() => {" + _DOM + r"""
                if (!list) return false;
                for (let node = list; node; node = node.parentElement) {
                    if (node.scrollHeight > node.clientHeight + 5 &&
                        /auto|scroll/.test(getComputedStyle(node).overflowY)) {
                        node.scrollTop = node.scrollHeight;
                        return true;
                    }
                }
                if (document.scrollingElement.scrollHeight > innerHeight + 5) {
                    window.scrollTo(0, document.scrollingElement.scrollHeight);
                    return true;
                }
                return false;
            }
            """)
            if not scrolled:
                break
            try:
                await browser.page.wait_for_function("previous => {" + _DOM +
                    "return !loading && links.map(el => el.getAttribute('href')).join('|') !== previous; }",
                    arg=snapshot['signature'], timeout=5000)
            except PlaywrightTimeoutError:
                await _check(browser)
                break
        return jobs
    except BrowserSessionError:
        raise
    except PlaywrightTimeoutError as exc:
        await _check(browser)
        raise BrowserSessionError("BOSS 推荐列表加载超时，请检查推荐页面后重试") from exc
