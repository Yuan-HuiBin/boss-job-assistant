"""Read work-location requests and accept an enabled request once."""

import asyncio
from urllib.parse import urlsplit


READ_LOCATION_JS = r"""el => {
    const fullText = el.innerText || '';
    const prompt = (fullText.match(/(?:您|你)?是否接受(?:此|该)?工作地点[?？]?/) || [''])[0];
    const card = el.querySelector('[class*="location-card"], [class*="map-card"], [class*="message-location"], [class*="location-message"]');
    if (!prompt && !card) return null;

    const visible = node => node.getClientRects().length &&
        getComputedStyle(node).visibility !== 'hidden';
    const cleanAddress = value => (value || '').replace(/\r/g, '').split('\n')
        .map(line => line.trim()).filter(line => line && line !== prompt &&
            !/^(?:(?:暂不考虑|可以接受|不接受|接受|已接受|已拒绝)\s*)+$/.test(line) &&
            !/^(?:暂不考虑|可以接受|不接受|接受|已接受|已拒绝|查看地图|点击查看地图|高德地图|百度地图|送达|已读|未读|已发送|\d{1,2}:\d{2}(?::\d{2})?)$/.test(line))
        .join('\n').replace(/^(?:工作地址|工作地点|详细地址|地址)[：:]\s*/, '').trim();
    const addressNodes = [...el.querySelectorAll(
        '[data-address], [class*="address"], [class*="location-name"], [class*="location-text"], [class*="location-title"], [class*="map-title"], address'
    )].filter(visible);
    const read = node => cleanAddress(node.getAttribute('data-address') || node.getAttribute('title') ||
        node.getAttribute('aria-label') || node.innerText);
    // A title/data attribute, or the DOM text behind CSS ellipsis, contains the full address.
    let candidates = addressNodes.map(read).filter(Boolean);
    if (!candidates.length && prompt) {
        candidates = [...el.querySelectorAll('[title]')].filter(node => visible(node) && node.tagName !== 'BUTTON')
            .map(node => cleanAddress(node.getAttribute('title')))
            .filter(value => /省|市|区|县|路|街|号|大厦|园|基地|栋|楼|座/.test(value));
    }
    let address = candidates.sort((a, b) => b.length - a.length)[0] || '';
    if (!address) address = cleanAddress(fullText.replace(prompt, ''));
    const heading = prompt || '工作地点';
    const acceptNodes = [...el.querySelectorAll('*')].filter(node => visible(node) &&
        (node.innerText || '').trim() === '可以接受' &&
        ![...node.children].some(child => (child.innerText || '').trim() === '可以接受'));
    const enabled = node => {
        for (let current = node; current; current = current.parentElement) {
            if (current.hasAttribute('disabled') || current.getAttribute('aria-disabled') === 'true' ||
                /(^|[ _-])(disabled|disable)([ _-]|$)/i.test(current.className || '') ||
                getComputedStyle(current).pointerEvents === 'none') return false;
            if (current === el) break;
        }
        return true;
    };
    const messageId = el.getAttribute('data-id') || el.getAttribute('data-mid') ||
        el.getAttribute('data-message-id') || el.id;
    const position = el.parentElement ? [...el.parentElement.children].indexOf(el) : 0;
    const requestKey = JSON.stringify([messageId || 'item:' + position, address || heading]);
    const accepted = /已接受|已同意/.test(fullText);
    return {address, requestKey, pending: !!prompt && !accepted && acceptNodes.length === 1 && enabled(acceptNodes[0]),
        accepted,
        content: address ? heading + '\n工作地址：' + address : heading};
}"""


async def accept_work_location(browser, request_key: str) -> bool:
    """Click only the specified card and require a new acceptance receipt."""
    page = browser.page
    url = urlsplit(page.url)
    if url.hostname not in {"www.zhipin.com", "zhipin.com"} or url.path.rstrip("/") != "/web/geek/chat":
        return False
    if not request_key or not await browser.check_page_safety():
        return False
    conv = getattr(browser, "_chat_current", None)
    if not conv:
        return False

    async def same_chat():
        from ..models.conversation import _same_company
        info = await browser.read_current_chat_info()
        return info.get("hr_name", "").strip() == conv["hr_name"].strip() and (
            not conv.get("hr_company") or not info.get("company") or _same_company(info["company"], conv["hr_company"]))

    if not await same_chat():
        return False
    cards = None
    for selector in (
        '.startchat-dialog .message-list li.message-item',
        'li.message-item, li[class*="message-item"]', '[class^="message-item_"]', '[class*="chat-message"]',
    ):
        candidate = page.locator(selector)
        if await candidate.count():
            cards = candidate
            break
    if cards is None:
        return False

    async def receipt_count():
        # The normal transcript collapses repeated identical text. Count DOM receipts
        # directly so two separate location requests can each confirm the same reply.
        return await cards.evaluate_all(r"""items => items.filter(el => {
            if (!el.getClientRects().length || getComputedStyle(el).visibility === 'hidden') return false;
            if (items.some(other => other !== el && el.contains(other))) return false;
            const cls = el.className || '';
            const bubble = el.querySelector('.text, .message-text, .text-content, .msg-text');
            const mine = /(^|[ _-])(item-myself|myself|self)([ _-]|$)/.test(cls);
            const other = /(^|[ _-])(item-friend|item-other|friend|other|receive|received)([ _-]|$)/.test(cls);
            const right = (bubble || el).getBoundingClientRect().left > window.innerWidth * 0.52;
            const text = (bubble?.innerText || el.innerText || '').trim();
            return (mine || (!other && right)) && /工作地点.*可以接受|可以接受.*工作地点/.test(text) &&
                !/(^|\n)\s*(发送失败|发送中)\s*(\n|$)/.test(el.innerText || '');
        }).length""")

    baseline = await receipt_count()
    for card in await cards.all():
        if not await card.is_visible():
            continue
        info = await card.evaluate(READ_LOCATION_JS)
        if not info or info["requestKey"] != request_key or not info["pending"]:
            continue
        if await card.evaluate("el => /(^|[ _-])(item-myself|myself|self)([ _-]|$)/.test(el.className || '')"):
            return False
        buttons = [button for button in await card.get_by_text("可以接受", exact=True).all() if await button.is_visible()]
        if len(buttons) != 1 or not await same_chat():
            return False
        current = await card.evaluate(READ_LOCATION_JS)
        if not current or current["requestKey"] != request_key or not current["pending"]:
            return False
        await buttons[0].click(timeout=2500)
        deadline = asyncio.get_running_loop().time() + 5
        while asyncio.get_running_loop().time() < deadline:
            if not await same_chat():
                return False
            current = await card.evaluate(READ_LOCATION_JS) if await card.count() else None
            if current and current["requestKey"] == request_key and current["accepted"]:
                return True
            if await receipt_count() > baseline:
                return True
            await asyncio.sleep(0.25)
        return False
    return False
