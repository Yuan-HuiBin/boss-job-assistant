"""读取当前会话顶部的岗位卡片，并回填本地会话；不导航或刷新页面。"""

from ..models.conversation import update_conversation_job, _same_company


_ROW_METADATA_JS = r"""el => {
    const text = item => (item?.getAttribute('title') || item?.innerText || item?.textContent || '').trim();
    const name = el.querySelector('.name-text, .boss-name');
    const company = el.querySelector('.company-text, .company-name, .company, [class*="company"], .base-info');
    // 当前版本的公司名是 .name-text 后面的无 class span，后面才是 HR 职务。
    const sibling = name?.nextElementSibling;
    const plainCompany = sibling?.tagName === 'SPAN' ? sibling : null;
    const active = node => /(^|[ _-])(active|selected|current)([ _-]|$)/i.test(node.className || '') ||
        node.getAttribute('aria-selected') === 'true';
    return {
        hr_name: text(name),
        company: text(company || plainCompany).split(/[|｜·\n]/)[0].trim(),
        job_title: text(el.querySelector('.job-name, .job-title, [class*="jobName"]')),
        is_active: active(el) || [...el.querySelectorAll('.friend-content, [class*="session-item"]')].some(active),
        has_unread: [...el.querySelectorAll('.red-dot, [class*="unread"], [class*="badge"]')].some(badge => {
            const style = getComputedStyle(badge);
            return badge.getClientRects().length && style.visibility !== 'hidden' && style.opacity !== '0';
        }) || Number(el.getAttribute('data-unread') || 0) > 0
    };
}"""


async def read_row_metadata(row):
    return await row.evaluate(_ROW_METADATA_JS)


async def read_current_metadata(page):
    return await page.evaluate(r"""() => {
        const readRow = """ + _ROW_METADATA_JS + r""";
        const visible = el => el && el.getClientRects().length &&
            getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).opacity !== '0';
        const text = el => (el?.getAttribute('title') || el?.innerText || '').trim();
        const pick = (root, selectors) => root && [...root.querySelectorAll(selectors)].find(visible);
        const outsideMessages = el => !el.closest('.user-list, [class^="user-list_"], .message-list, [class*="message-item"]');
        const header = [...document.querySelectorAll('.user-info .base-info, .chat-title, .chat-header, .chat-user-info, .chat-info, [class^="chat-title_"]')]
            .find(el => visible(el) && outsideMessages(el));
        const active = [...document.querySelectorAll('.user-list li, [class^="user-list_"] li, li[role="listitem"], [class*="session-item"]')]
            .find(el => visible(el) && readRow(el).is_active);
        const activeInfo = active ? readRow(active) : {};
        const hrName = text(pick(header, '.name-text, .name, .boss-name')) || activeInfo.hr_name || '';
        const base = header?.matches('.base-info') ? header : pick(header, '.base-info');
        const plainCompany = base && [...base.children].find(el => el.tagName === 'SPAN' &&
            !el.matches('.base-title, .name-text, .name, .boss-name') && !el.querySelector('.name-text, .boss-name'));
        const companyText = text(pick(header, '.company-name, .company-text, .company')) || text(plainCompany) ||
            (base && !base.querySelector('.name-text, .boss-name') ? text(base) : '') || activeInfo.company || '';
        const company = companyText.split(/[|｜·\n]/)[0].trim();
        const card = [...document.querySelectorAll('.chat-position-content, .chat-job-info, .job-info, .job-card, .job-box, [class*="jobInfo"], [class^="job-info_"]')]
            .find(el => visible(el) && outsideMessages(el) && !el.closest('.startchat-dialog'));
        if (!card) return {hr_name: hrName, company};
        const cardText = text(card);
        const salary = text(pick(card, '.salary, .job-salary, [class*="salary"]')) ||
            (cardText.match(/\d+(?:\.\d+)?\s*[-—~至]\s*\d+(?:\.\d+)?\s*[Kk万千](?:[·•]\d+薪)?|薪资面议/) || [''])[0];
        let jobTitle = text(pick(card, '.position-name, .job-name, .job-title, [class*="jobName"], .name'));
        if (!jobTitle && salary) jobTitle = cardText.split(salary)[0].trim();
        if (salary) jobTitle = jobTitle.split(salary)[0].trim();
        const link = [...card.querySelectorAll('a[href*="/job_detail/"]')].find(visible);
        return {
            hr_name: hrName, company, job_title: jobTitle,
            salary, city: text(pick(card, '.city, .job-city, .job-area, .location')),
            job_url: link?.href || ''
        };
    }""") or {}


async def sync_conversation_metadata(browser, conv):
    reader = getattr(browser, "read_current_chat_info", None)
    if reader is None:
        return conv, False
    try:
        info = await reader()
    except Exception:
        return conv, False  # 岗位卡片暂不可读时，继续同步聊天正文。
    if not isinstance(info, dict) or not info.get("hr_name", "").strip():
        return conv, False
    if info["hr_name"].strip() != conv["hr_name"].strip():
        return None, False
    company = info.get("company", "").strip()
    if company and conv.get("hr_company") and not _same_company(company, conv["hr_company"]):
        return None, False
    updated = update_conversation_job(conv["id"], hr_company=company,
                                      **{key: info.get(key, "") for key in ("job_title", "job_url", "salary", "city")})
    fields = ("application_id", "hr_company", "job_title", "job_url", "salary", "city")
    return updated, any(updated.get(key) != conv.get(key) for key in fields)
