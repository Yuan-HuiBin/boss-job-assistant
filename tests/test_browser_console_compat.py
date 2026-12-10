"""用本地页面检查控制台兼容、函数完整性和导航，不访问真实 BOSS。"""

import asyncio

import pytest
from playwright.async_api import async_playwright

from boss_app.services.scraper import BOSS_CONSOLE_COMPAT_SCRIPT


def test_console_compat_preserves_native_checks_and_navigation(request):
    if not request.config.getoption("--run-live"):
        pytest.skip("需要本机 Chrome；使用 --run-live 运行本地页面验收")

    async def scenario():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="chrome", headless=True, chromium_sandbox=True)
            try:
                context = await browser.new_context()
                await context.add_init_script(script=BOSS_CONSOLE_COMPAT_SCRIPT)
                await context.route("**/*", lambda route: route.fulfill(
                    content_type="text/html", body="<html><body>Console fixture</body></html>",
                ))
                page = await context.new_page()
                messages = []
                page.on("console", lambda message: messages.append((message.type, message.text)))
                await page.goto("https://fixture.zhipin.com/one")

                async def check(target):
                    result = await target.evaluate("""() => {
                        let reads = 0;
                        const value = {get id() { reads++; return 'id'; },
                            toString() { reads++; return 'object'; }};
                        console.log('primitive', 42, false, null, undefined);
                        console.log(value);
                        console.table(Array(50).fill(value));
                        console.warn('warning preserved');
                        console.error('error preserved');
                        const methods = [console.log, console.table, console.clear,
                            requestAnimationFrame, setTimeout, setInterval, clearTimeout,
                            clearInterval, performance.now, History.prototype.back,
                            console.warn, console.error, Function.prototype.toString];
                        return {reads, nativeChecks: methods.every(method =>
                            /\\[native code\\]/.test(method.toString()))};
                    }""")
                    assert result == {"reads": 0, "nativeChecks": True}

                await check(page)
                assert ("log", "primitive 42 false null undefined") in messages
                assert ("log", "[console object]") in messages
                assert ("table", "[console object]") in messages
                assert ("warning", "warning preserved") in messages
                assert ("error", "error preserved") in messages
                await page.evaluate("""() => {
                    const frame = document.createElement('iframe');
                    frame.srcdoc = '<p>same origin frame</p>';
                    document.body.appendChild(frame);
                }""")
                await page.frame_locator("iframe").locator("p").wait_for()
                await check(next(frame for frame in page.frames if frame != page.main_frame))
                await page.goto("https://fixture.zhipin.com/two")
                await page.go_back()
                assert page.url == "https://fixture.zhipin.com/one"
                await page.reload()
                await check(page)
                popup = await context.new_page()
                await popup.goto("https://fixture.zhipin.com/popup")
                await check(popup)
                await page.goto("https://zhipin.com.example.test/unrelated")
                assert await page.evaluate("""() => {
                    let reads = 0;
                    const value = {toString() { reads++; return 'value'; }};
                    console.log('%s', value);
                    return reads > 0;
                }""")
            finally:
                await browser.close()

    asyncio.run(scenario())
