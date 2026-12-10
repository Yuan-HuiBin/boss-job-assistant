"""在独立数据目录启动服务，验证控制台操作；不会打开 BOSS 网站。"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent


def main():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix='boss-ui-') as directory:
        env = {**os.environ, 'BOSS_DATA_DIR': directory, 'PYTHONUTF8': '1'}
        output = ROOT / 'test-results'
        output.mkdir(exist_ok=True)
        with open(output / 'ui-server.log', 'w', encoding='utf-8') as log:
            process = subprocess.Popen([sys.executable, 'launch.py', '--no-browser', '--port', str(port)], cwd=ROOT, env=env, stdout=log, stderr=log)
            try:
                base = f'http://127.0.0.1:{port}'
                for _ in range(100):
                    try:
                        with urlopen(base + '/api/health', timeout=1):
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError('服务未就绪')
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(channel='msedge', headless=True)
                    page = browser.new_page(viewport={'width': 1440, 'height': 1150})
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(base + '/#career', wait_until='domcontentloaded')
                    page.locator('#careerResumeStatus').get_by_text('尚未提供简历', exact=True).wait_for()
                    page.locator('#careerKeywords').fill('电商运营\n用户运营')
                    page.locator('#careerCity').select_option('杭州')
                    page.locator('#careerSave').click()
                    page.locator('#careerMessage').get_by_text('求职方案已保存', exact=False).wait_for()
                    assert page.locator('#searchKeyword').input_value() == '电商运营,用户运营'
                    page.reload(wait_until='domcontentloaded')
                    page.wait_for_function("document.querySelector('#careerKeywords').value.includes('电商运营')")
                    assert page.locator('#careerCity').input_value() == '杭州'
                    page.locator('#careerResumeText').fill('我有五年电商运营经验，负责商品上架、活动策划、用户增长和数据分析。熟练使用Excel和SQL，曾独立负责店铺运营及跨部门协作。希望继续从事电商或用户运营工作。')
                    fixture = {
                        'profile_summary': '具有电商与数据分析经验。',
                        'roles': [{'title':'电商运营','score':86,'keywords':['电商运营','用户运营'],'reason':'职责与经历匹配','evidence':['五年电商运营经验'],'gaps':['需确认平台类型']}],
                        'questions':['期望薪资？'], 'resume_hash':'mock-ui-only', 'resume_name':'手动简历.txt',
                    }
                    page.route('**/api/career/recommend', lambda route: route.fulfill(status=200, content_type='application/json', body=json.dumps(fixture, ensure_ascii=False)))
                    page.locator('#careerAnalyze').click()
                    page.locator('.career-evidence').wait_for()
                    assert page.locator('.career-evidence').inner_text() == '五年电商运营经验'
                    page.locator('#careerUse').click()
                    assert page.locator('#careerKeywords').input_value() == '电商运营\n用户运营'
                    page.locator('main').evaluate('(element) => element.scrollTop = 0')
                    page.screenshot(path=str(output / 'career-desktop.png'), full_page=True)
                    page.set_viewport_size({'width': 420, 'height': 950})
                    page.screenshot(path=str(output / 'career-mobile.png'), full_page=True)
                    assert not errors, errors
                    browser.close()
                    print('UI smoke passed: plan save/reload, resume save, recommendation rendering, keyword selection, desktop/mobile; no page errors.')
            finally:
                # Windows venv 启动器可能有解释器子进程，需要一起结束。
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True, check=False)
                else:
                    process.terminate()
                process.wait(timeout=15)


if __name__ == '__main__':
    main()
