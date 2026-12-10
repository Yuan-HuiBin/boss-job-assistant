"""
BOSS直聘 AI Agent 岗位采集工具 — 服务层 (Service Layer)

从 boss_firefox.py 提取的 BossScraper 类及其依赖项。
"""

import argparse
import asyncio
import csv
import io
import json
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict, deque
from datetime import date
from pathlib import Path
from urllib.parse import SplitResult, parse_qs, quote_plus, urlsplit

from playwright.async_api import TimeoutError as PlaywrightTimeoutError, async_playwright

from ..config import CITY_MAP as CITIES

# Windows 编码修复（仅在 stdout 未被包装时）
if hasattr(sys.stdout, 'buffer') and not isinstance(sys.stdout, io.TextIOWrapper):
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    except Exception:
        pass

# ── 配置 ──
TODAY = date.today().isoformat()
DATE_STR = date.today().strftime("%Y-%m-%d")

KEYWORDS = [
    "AI Agent",
    "AI产品经理",
    "电商",
    "机械",
    "化工",
    "外贸",
]

OUTPUT_DIR = Path.home() / "AI" / "岗位日报"
# 相对于项目根目录（从 boss_app/services/ 向上两级）
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
from ..config import DATA_DIR

STATE_FILE = DATA_DIR / "browser_state.json"
PROFILE_DIR = DATA_DIR / "browser_user_data"

ANTI_DETECT = """
// ── 核心：隐藏 webdriver 标记 ──
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
try { delete Object.getPrototypeOf(navigator).webdriver; } catch(e) {}

// ── 语言 ──
Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en']});

// ── 硬件（桌面端典型值）──
Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});
Object.defineProperty(navigator, 'deviceMemory', {get: () => 8});
Object.defineProperty(navigator, 'maxTouchPoints', {get: () => 0});

// ── screen 与 viewport 保持一致 ──
const fixScreen = () => {
    const w = window.innerWidth || 1280;
    const h = window.innerHeight || 800;
    Object.defineProperty(screen, 'width',  {get: () => w});
    Object.defineProperty(screen, 'height', {get: () => h});
    Object.defineProperty(screen, 'availWidth',  {get: () => w});
    Object.defineProperty(screen, 'availHeight', {get: () => h});
    Object.defineProperty(screen, 'colorDepth', {get: () => 24});
    Object.defineProperty(screen, 'pixelDepth', {get: () => 24});
};
fixScreen();
window.addEventListener('resize', fixScreen);

// ── 时区 ──
if (Intl && Intl.DateTimeFormat) {
    const origResolved = Intl.DateTimeFormat.prototype.resolvedOptions;
    Intl.DateTimeFormat.prototype.resolvedOptions = function() {
        const r = origResolved.call(this);
        r.timeZone = 'Asia/Shanghai';
        return r;
    };
}

// ── canvas 指纹干扰：轻微噪声扰动 ──
try {
    const origToDataURL = HTMLCanvasElement.prototype.toDataURL;
    HTMLCanvasElement.prototype.toDataURL = function() {
        const ctx = this.getContext('2d');
        if (ctx && this.width > 10 && this.height > 10) {
            const imgData = ctx.getImageData(0, 0, this.width, this.height);
            for (let i = 0; i < imgData.data.length; i += 4) {
                imgData.data[i] ^= 1;  // R channel ±1 bit
            }
            ctx.putImageData(imgData, 0, 0);
        }
        return origToDataURL.apply(this, arguments);
    };
} catch(e) {}

// ── WebGL 指纹一致性 ──
try {
    const getParam = WebGLRenderingContext.prototype.getParameter;
    WebGLRenderingContext.prototype.getParameter = function(p) {
        // UNMASKED_VENDOR / UNMASKED_RENDERER
        if (p === 37445) return 'Google Inc. (Intel)';
        if (p === 37446) return 'ANGLE (Intel, Intel(R) UHD Graphics 620 Direct3D11 vs_5_0 ps_5_0)';
        return getParam.call(this, p);
    };
} catch(e) {}

// ── 权限通知 ──
if (window.Permissions) {
    const orig = window.Permissions.prototype.query;
    window.Permissions.prototype.query = function(d) {
        if (d.name === 'notifications') return Promise.resolve({state: 'prompt'});
        return orig.call(this, d);
    };
}

// ── navigator.connection ──
try {
    Object.defineProperty(navigator, 'connection', {
        get: () => ({effectiveType: '4g', rtt: 50, downlink: 10, saveData: false})
    });
} catch(e) {}
"""

# ── 技能词库（仅分析用）──
SKILL_MAP = {
    "编程语言": {
        "Python",
        "Java",
        "Go",
        "Golang",
        "Rust",
        "C++",
        "C#",
        "C",
        "PHP",
        "Ruby",
        "Swift",
        "Kotlin",
        "Scala",
        "TypeScript",
        "JavaScript",
        "Node.js",
    },
    "前端": {"React", "Vue", "Angular", "Next.js", "HTML", "CSS", "Tailwind"},
    "AI/ML框架": {
        "PyTorch",
        "TensorFlow",
        "Transformers",
        "vLLM",
        "ONNX",
        "HuggingFace",
        "GGUF",
        "Stable Diffusion",
        "Diffusion",
        "Vision",
        "Multimodal",
    },
    "AI框架/工具": {
        "LangChain",
        "LangGraph",
        "LlamaIndex",
        "AutoGen",
        "CrewAI",
        "Dify",
        "Coze",
        "MCP",
    },
    "大模型技术": {
        "RAG",
        "Fine-tuning",
        "Finetune",
        "微调",
        "SFT",
        "RLHF",
        "LoRA",
        "QLoRA",
        "Prompt",
        "Function Calling",
        "Tool Calling",
        "Agent",
        "Multi-Agent",
        "Embedding",
        "LLM",
        "AI Agent",
        "AIGC",
    },
    "数据库/中间件": {
        "MySQL",
        "PostgreSQL",
        "Redis",
        "MongoDB",
        "Elasticsearch",
        "Milvus",
        "FAISS",
        "Chroma",
        "Qdrant",
        "Pinecone",
        "Weaviate",
        "Kafka",
        "RabbitMQ",
    },
    "部署/架构": {
        "Docker",
        "Kubernetes",
        "K8s",
        "FastAPI",
        "Flask",
        "Django",
        "Spring",
        "Nginx",
        "gRPC",
        "GraphQL",
        "WebSocket",
        "REST",
        "RESTful",
        "CI/CD",
        "GitHub Actions",
        "Linux",
        "GPU",
        "CUDA",
    },
    "云平台": {"AWS", "GCP", "Azure", "阿里云", "腾讯云"},
    "其他": {
        "数据结构",
        "算法",
        "系统设计",
        "架构",
        "微服务",
        "高并发",
        "分布式",
        "设计模式",
        "OOP",
        "TDD",
        "单元测试",
        "测试",
    },
}
ALL_SKILLS = {s for v in SKILL_MAP.values() for s in v}
MY_SKILLS = {
    s.lower()
    for v in {
        "编程语言": {"Python", "TypeScript", "JavaScript"},
        "AI框架/工具": {"LangChain", "LangGraph", "AutoGen", "CrewAI", "Dify", "Coze"},
        "大模型技术": {
            "LLM",
            "AI Agent",
            "RAG",
            "微调",
            "MCP",
            "Prompt Engineering",
            "Function Calling",
            "Tool Calling",
            "Embedding",
        },
        "数据库/向量库": {"MySQL", "Milvus", "FAISS", "Chroma", "Qdrant"},
        "部署/运维": {"Docker", "FastAPI", "Kubernetes"},
        "AI平台/模型": {"Claude", "OpenAI", "GPT"},
    }.values()
    for s in v
}


def decode_salary(text):
    """解码BOSS直聘的薪资私有编码（U+E030..U+E039 -> 0..9, U+E03A -> 0）"""
    result = []
    for c in text:
        code = ord(c)
        if 0xE030 <= code <= 0xE039:
            result.append(str(code - 0xE030))
        elif code == 0xE03A:
            result.append('0')  # 边界情况
        else:
            result.append(c)
    return "".join(result)


def salary_ok(text):
    if not text:
        return False
    nums = re.findall(
        r"(\d+)",
        re.sub(r"[^\d-]", "", text.replace("~", "-").replace("K", "").replace("k", "")),
    )
    if len(nums) < 2:
        return False
    l, h = int(nums[0]), int(nums[1])
    if l < 5 and h < 20:
        l *= 10
        h *= 10
    return 15 <= l and h <= 35


async def async_pause(a=1.0, b=3.0):
    await asyncio.sleep(random.uniform(a, b))


def pause(a=1.0, b=3.0):
    """Sync pause kept for scraper.py standalone usage only."""
    time.sleep(random.uniform(a, b))


def parse_skills(text):
    tl = text.lower()
    r = defaultdict(list)
    for cat, skills in SKILL_MAP.items():
        for s in skills:
            if s.lower() in tl:
                r[cat].append(s)
    return dict(r)


# ══════════════════════════════════════
#  浏览器
# ══════════════════════════════════════


BOSS_SECURITY_PATH = "/web/passport/zp/security.html"
LOGIN_REDIRECT_TIMEOUT_MS = 6000
MANUAL_BOSS_MESSAGE = "请用「打开 BOSS 官网」在普通浏览器手动操作。"
# 只处理传给控制台的复杂值，避免调试连接展开对象导致页面退出。
# 使用原生方法的调用代理；不修改 Function.prototype.toString、计时器或导航。
# 登录 SDK 会读取同源 srcdoc 的 console，因此也覆盖继承站点的空白子页面。
BOSS_CONSOLE_COMPAT_SCRIPT = """
(() => {
    let host = location.hostname;
    try {
        let owner = window;
        while (!host && owner !== owner.parent) {
            owner = owner.parent;
            host = owner.location.hostname;
        }
    } catch (_) {
        return;
    }
    if (host !== 'zhipin.com' && !host.endsWith('.zhipin.com')) return;
    const simple = value => value !== null
        && (typeof value === 'object' || typeof value === 'function')
        ? '[console object]' : value;
    for (const name of ['log', 'table']) {
        console[name] = new Proxy(console[name], {
            apply(target, receiver, args) {
                return Reflect.apply(target, receiver, args.map(simple));
            }
        });
    }
})();
"""
SECURITY_SETTLE_SECONDS = 5
SECURITY_LOOP_WINDOW = 25
SECURITY_CHECK_MESSAGES = {
    "security_check": "BOSS 正在检查登录环境，请等待验证完成和职位页面加载。",
    "verification_required": "请在助手内的后台画面中完成 BOSS 安全验证。",
    "verification_loop": "BOSS 搜索页反复进行安全检查，助手已停止搜索。请先用普通浏览器或 BOSS App 搜索，处理验证后再重启助手。",
}


class BrowserSessionError(RuntimeError):
    """BOSS 页面未就绪，不能把其它页面的岗位当成搜索结果。"""


class BossScraper:
    def __init__(self, headless=False):
        self.headless = headless
        self._pw = self._br = self._ctx = None
        self._browser_process = None
        self._viewport_sessions = {}
        self.page = None
        self.browser_channel = ""
        self.last_page_error = ""
        self._login_saved = False
        self._security_redirects = deque(maxlen=3)
        self._security_loop_blocked = False
        self._security_loop_task = None

    async def start(self, *, open_home=True):
        self._pw = await async_playwright().start()
        selected_browser = os.environ.get("BOSS_BROWSER", "").strip().lower()
        if not selected_browser:
            program_roots = [Path(os.environ.get(name, "C:/Program Files")) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)")]
            if any((root / "Google/Chrome/Application/chrome.exe").is_file() for root in program_roots):
                selected_browser = "chrome"
            elif any((root / "Microsoft/Edge/Application/msedge.exe").exists() for root in program_roots):
                selected_browser = "msedge"
            else:
                selected_browser = "chromium"
        if selected_browser not in {"msedge", "chrome", "chromium", "firefox"}:
            raise ValueError("BOSS_BROWSER 请选择 msedge、chrome、chromium 或 firefox")
        if selected_browser == "firefox" and not self.headless:
            raise BrowserSessionError("后台有界面模式请使用 Chrome、Edge 或 Chromium；请清除或修改 BOSS_BROWSER=firefox")
        self.browser_channel = selected_browser
        profile = PROFILE_DIR / selected_browser
        profile.mkdir(parents=True, exist_ok=True)
        if not self.headless:
            self._ctx = await self._launch_background_context(profile, selected_browser)
        else:
            kw = {
                "headless": True,
                "viewport": {"width": 1280, "height": 800},
                "locale": "zh-CN",
            }
            engine = self._pw.firefox if selected_browser == "firefox" else self._pw.chromium
            if selected_browser != "firefox":
                kw["args"] = ["--disable-blink-features=AutomationControlled"]
            if sys.platform == "win32" and selected_browser != "firefox":
                kw["chromium_sandbox"] = True
            if selected_browser in {"msedge", "chrome"}:
                kw["channel"] = selected_browser
            self._ctx = await engine.launch_persistent_context(str(profile), **kw)

        if selected_browser != "firefox":
            await self._ctx.add_init_script(script=BOSS_CONSOLE_COMPAT_SCRIPT)

        # persistent context 自动管理 cookies 和登录态，无需手动加载

        self.page = self._ctx.pages[0] if self._ctx.pages else await self.new_background_page(new_window=True)
        await self._configure_background_viewport(self.page)
        self.page.set_default_timeout(15000)
        self.page.set_default_navigation_timeout(15000)
        self.page.on("framenavigated", self._record_security_redirect)
        if not open_home:
            return
        # 有界面浏览器保持在后台，页面操作不激活窗口。
        try:
            await self.page.goto("https://www.zhipin.com/", wait_until="domcontentloaded", timeout=20000)
            self._verify_boss_navigation()
        except Exception as exc:
            self.last_page_error = str(exc) if isinstance(exc, BrowserSessionError) else f"BOSS 页面暂未加载完成：{type(exc).__name__}"

    async def _launch_background_context(self, profile, channel):
        """正常浏览器进程先不建窗口，通过协议创建不激活的窗口。"""
        executable = Path(self._pw.chromium.executable_path)
        if channel in {"chrome", "msedge"}:
            relative = "Google/Chrome/Application/chrome.exe" if channel == "chrome" else "Microsoft/Edge/Application/msedge.exe"
            candidates = [Path(os.environ.get(name, "C:/Program Files")) / relative
                          for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
            executable = next((path for path in candidates if path.is_file()), None)
            if executable is None:
                raise BrowserSessionError(f"未找到 {channel} 浏览器，请安装或修改 BOSS_BROWSER")
        port_file = profile / "DevToolsActivePort"
        port_file.unlink(missing_ok=True)
        self._browser_process = await asyncio.create_subprocess_exec(
            str(executable), f"--user-data-dir={profile.resolve()}",
            "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
            "--no-startup-window", "--no-first-run", "--no-default-browser-check",
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows", "--disable-features=CalculateNativeWinOcclusion", "--lang=zh-CN",
            "--disable-blink-features=AutomationControlled",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            **({"creationflags": 0x08000000} if sys.platform == "win32" else {}),
        )
        deadline = asyncio.get_running_loop().time() + 20
        while asyncio.get_running_loop().time() < deadline:
            if self._browser_process.returncode is not None:
                raise BrowserSessionError("浏览器启动失败，登录资料目录可能正在被其他进程使用")
            try:
                lines = port_file.read_text(encoding="utf-8").splitlines()
                if len(lines) >= 2 and lines[0].isdigit() and lines[1].startswith("/devtools/browser/"):
                    endpoint = f"ws://127.0.0.1:{int(lines[0])}{lines[1]}"
                    self._br = await self._pw.chromium.connect_over_cdp(endpoint, timeout=10000)
                    return self._br.contexts[0]
            except (OSError, UnicodeError):
                pass
            await asyncio.sleep(0.05)
        raise BrowserSessionError("浏览器启动超时，请检查浏览器是否正常安装")

    async def new_background_page(self, *, new_window=False):
        """创建后台标签页，保持浏览器窗口和当前活动标签页不变。"""
        if self.headless or self.browser_channel not in {"chrome", "msedge", "chromium"}:
            return await self._ctx.new_page()
        session = await self._br.new_browser_cdp_session() if new_window else await self._ctx.new_cdp_session(self.page)
        try:
            async with self._ctx.expect_page() as opened:
                params = {"url": "about:blank", "background": True}
                if new_window:
                    params.update(newWindow=True)
                await session.send("Target.createTarget", params)
            page = await opened.value
            await self._configure_background_viewport(page)
            return page
        finally:
            await session.detach()

    async def _configure_background_viewport(self, page):
        if self.headless or self.browser_channel not in {"chrome", "msedge", "chromium"}:
            return
        if page in self._viewport_sessions:
            return
        # 只调整页面渲染尺寸；Page.set_viewport_size 会修改原生窗口尺寸。
        session = await self._ctx.new_cdp_session(page)
        try:
            await session.send("Emulation.setDeviceMetricsOverride", {
                "width": 1280, "height": 800, "deviceScaleFactor": 1, "mobile": False,
                "screenWidth": 1280, "screenHeight": 800,
            })
        except BaseException:
            await session.detach()
            raise
        # Emulation 的设置属于 CDP 会话，提前 detach 会撤销页面尺寸。
        self._viewport_sessions[page] = session
        page.on("close", lambda: self._viewport_sessions.pop(page, None))

    @staticmethod
    def _is_boss_url(parsed: SplitResult) -> bool:
        host = parsed.hostname or ""
        return parsed.scheme in {"http", "https"} and (host == "zhipin.com" or host.endswith(".zhipin.com"))

    @classmethod
    def _is_login_url(cls, url: str) -> bool:
        parsed = urlsplit(url)
        path = parsed.path.lower().rstrip("/") + "/"
        return cls._is_boss_url(parsed) and path.startswith(("/web/user/", "/login/"))

    def _verify_boss_navigation(self):
        if not self._is_boss_url(urlsplit(self.page.url)):
            self.last_page_error = "BOSS 页面已退出，助手浏览器停在空白页或其他站点。可在普通浏览器打开 BOSS 官网。"
            raise BrowserSessionError(self.last_page_error)

    def browser_running(self):
        try:
            return self.page is not None and not self.page.is_closed()
        except Exception:
            return False

    @classmethod
    def _security_url_state(cls, url):
        parsed = urlsplit(url)
        if not cls._is_boss_url(parsed):
            return None
        if parsed.path.startswith("/web/passport/zp/verify"):
            return "verification_required"
        if parsed.path == BOSS_SECURITY_PATH or "_security_check" in parse_qs(parsed.query, keep_blank_values=True):
            return "security_check"
        return None

    def _record_security_redirect(self, frame):
        # 职位页自身及验证回跳都可能带 _security_check；一次验证只能计数一次。
        if (self.page is not None and frame is self.page.main_frame
                and self._is_boss_url(urlsplit(frame.url))
                and urlsplit(frame.url).path == BOSS_SECURITY_PATH):
            self._security_redirects.append(time.monotonic())
            if (self._security_navigation_state(frame.url) == "verification_loop"
                    and not self._security_loop_blocked):
                self._security_loop_blocked = True
                self.last_page_error = SECURITY_CHECK_MESSAGES["verification_loop"]
                self._security_loop_task = asyncio.create_task(self._stop_security_loop())

    async def _stop_security_loop(self):
        """退出网站自行重复的环境检查；不打断需要本人操作的验证页面。"""
        page = self.page
        if page is None or page.is_closed():
            return
        parsed = urlsplit(page.url)
        if not self._is_boss_url(parsed) or self._security_url_state(page.url) == "verification_required":
            return
        if parsed.path not in {BOSS_SECURITY_PATH, "/web/geek/jobs", "/web/geek/job"} and not parsed.path.startswith("/job_detail/"):
            return
        try:
            await page.goto("https://www.zhipin.com/", wait_until="domcontentloaded", timeout=20000)
        except Exception:
            # 浏览器关闭或本人切页时，不再发起第二次导航。
            pass

    def _security_navigation_state(self, url):
        url_state = self._security_url_state(url)
        if url_state == "verification_required":
            return url_state
        if self._security_loop_blocked:
            return "verification_loop"
        if self._security_redirects:
            now = time.monotonic()
            oldest, latest = self._security_redirects[0], self._security_redirects[-1]
            if len(self._security_redirects) == self._security_redirects.maxlen and now - oldest < SECURITY_LOOP_WINDOW:
                return "verification_loop"
            if now - latest < SECURITY_SETTLE_SECONDS:
                return "security_check"
        if urlsplit(url).path == BOSS_SECURITY_PATH:
            return url_state
        return None

    async def open_login_page(self):
        if not self.browser_running():
            raise BrowserSessionError("助手浏览器已关闭，请重新启动浏览器")
        if self._is_boss_url(urlsplit(self.page.url)):
            status = await self.session_status()
            if status["state"] == "ready" or status["state"] in SECURITY_CHECK_MESSAGES:
                return status["state"]
        self._login_saved = False
        self.last_page_error = ""
        await self.page.goto("https://www.zhipin.com/web/user/?ka=header-login",
                             wait_until="domcontentloaded", timeout=20000)
        # The login document can load successfully before a client-side redirect.
        def left_login_page(url):
            return not self._is_login_url(url)

        if not left_login_page(self.page.url):
            try:
                await self.page.wait_for_url(
                    left_login_page, wait_until="domcontentloaded", timeout=LOGIN_REDIRECT_TIMEOUT_MS,
                )
            except PlaywrightTimeoutError:
                pass

        status = await self.session_status()
        if status["state"] == "ready" or status["state"] in SECURITY_CHECK_MESSAGES:
            return status["state"]
        if self._is_boss_url(urlsplit(self.page.url)) and (
            not left_login_page(self.page.url) or await self._login_prompt_visible()
        ):
            return "login_required"
        if self.page.url == "about:blank":
            self.last_page_error = f"BOSS 登录页已退回空白页。{MANUAL_BOSS_MESSAGE}"
        else:
            self.last_page_error = f"BOSS 登录页已跳转离开。{MANUAL_BOSS_MESSAGE}"
        raise BrowserSessionError(self.last_page_error)

    async def session_status(self):
        """检查当前页面并保存新登录态，不导航、不抢占扫码页面。"""
        result = {"browser_running": self.browser_running(), "browser": self.browser_channel,
                  "logged_in": False, "state": "closed", "message": "浏览器未启动", "url": ""}
        if not result["browser_running"]:
            return result
        url = self.page.url
        parsed = urlsplit(url)
        if not self._is_boss_url(parsed):
            if url == "about:blank":
                result["url"] = url
                message = "助手浏览器停在空白页，可在普通浏览器打开 BOSS 官网。"
            elif parsed.scheme == "chrome-error":
                message = "BOSS 页面加载失败，请检查网络"
            else:
                message = "助手浏览器已离开 BOSS 官网"
            result.update(state="page_error", message=self.last_page_error or message)
            return result
        result["url"] = parsed._replace(netloc=parsed.hostname, query="", fragment="").geturl()
        security_state = self._security_navigation_state(url)
        if security_state:
            result.update(state=security_state, message=SECURITY_CHECK_MESSAGES[security_state])
            return result
        body = await self._body_text(2500)
        if self.page.url != url:
            result.update(state="loading", message="BOSS 页面正在跳转")
        elif self._verification_prompt_visible(body):
            result.update(state="verification_required", message=SECURITY_CHECK_MESSAGES["verification_required"])
        elif self._is_login_url(url):
            result.update(state="login_required", message="请在助手浏览器中扫码或使用手机号登录")
        elif await self.is_logged_in_page() and self.page.url == url:
            self.last_page_error = ""
            result.update(logged_in=True, state="ready", message="BOSS 账号已登录")
            if not self._login_saved and self._ctx:
                try:
                    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
                    await self._ctx.storage_state(path=str(STATE_FILE))
                    self._login_saved = True
                except Exception:
                    result["message"] = "BOSS 账号已登录；登录状态保存失败，关闭后可能需要重新扫码"
        elif self.page.url != url:
            result.update(state="loading", message="BOSS 页面正在跳转")
        elif self._security_url_state(url) == "security_check":
            result.update(state="security_check", message=SECURITY_CHECK_MESSAGES["security_check"])
        elif await self._login_prompt_visible():
            result.update(state="login_required", message="请在助手浏览器中扫码或使用手机号登录")
        elif self.last_page_error:
            result.update(state="page_error", message=self.last_page_error)
        elif not body.strip() or len(body.strip()) < 30 or "加载中，请稍候" in body:
            result.update(state="loading", message="BOSS 页面加载中")
        else:
            result.update(state="login_required", message="尚未识别登录账号，请点击重新登录")
        return result

    async def close(self):
        if self._security_loop_task is not None and not self._security_loop_task.done():
            self._security_loop_task.cancel()
            await asyncio.gather(self._security_loop_task, return_exceptions=True)
        self._security_loop_task = None
        if self._browser_process is not None:
            if self._br is not None:
                try:
                    session = await self._br.new_browser_cdp_session()
                    await session.send("Browser.close")
                except Exception:
                    pass
            try:
                await asyncio.wait_for(self._browser_process.wait(), timeout=5)
            except asyncio.TimeoutError:
                self._browser_process.terminate()
                await self._browser_process.wait()
            self._browser_process = None
        if self._ctx:
            try:
                await self._ctx.close()
            except Exception:
                pass
        elif self._br:
            try:
                await self._br.close()
            except Exception:
                pass
        if self._pw:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self.page = self._ctx = self._br = self._pw = None
        self._viewport_sessions.clear()

    async def _body_text(self, limit=1500):
        try:
            text = await self.page.inner_text("body")
            return text[:limit]
        except Exception:
            return ""

    @staticmethod
    def _verification_prompt_visible(body):
        return any(text in body for text in ("安全验证", "滑动验证", "完成验证", "验证码不正确", "拖动滑块"))

    async def _login_prompt_visible(self):
        """判断当前页面是否真的落在登录/扫码态，避免误判普通详情页。"""
        if self.page is None:
            return False
        url = self.page.url
        if self._is_login_url(url):
            return True
        if not self._is_boss_url(urlsplit(url)):
            return False

        body = await self._body_text(4000)

        strong_prompts = (
            "请登录",
            "扫码登录",
            "密码登录",
            "验证码登录",
            "登录BOSS直聘",
        )
        if not any(text in body for text in strong_prompts):
            return False

        try:
            return await self.page.evaluate("""() => {
                const visible = el => {
                    if (!el) return false;
                    const style = getComputedStyle(el);
                    const rect = el.getBoundingClientRect();
                    const ariaHidden = el.getAttribute('aria-hidden');
                    return style
                        && style.display !== 'none'
                        && style.visibility !== 'hidden'
                        && style.opacity !== '0'
                        && ariaHidden !== 'true'
                        && rect.width > 0
                        && rect.height > 0;
                };

                const selectors = [
                    'input[placeholder*="手机号"]',
                    'input[placeholder*="验证码"]',
                    'input[type="password"]',
                    '[class*="login-panel"]',
                    '[class*="login-modal"]',
                    '[class*="sign-form"]',
                    '[class*="user-sign"]',
                ];

                return selectors.some(sel =>
                    Array.from(document.querySelectorAll(sel)).some(visible)
                );
            }""")
        except Exception:
            return False

    async def is_logged_in_page(self):
        """当前页面是否能作为已登录态使用。"""
        try:
            url = self.page.url
        except Exception:
            return False
        if not self._is_boss_url(urlsplit(url)) or self._is_login_url(url):
            return False
        if self._security_navigation_state(url):
            return False
        # 检查页面标题是否包含登录相关关键词
        try:
            title = await self.page.title()
            if any(kw in title for kw in ["登录", "注册", "login", "sign"]):
                return False
        except Exception:
            pass
        # 检查body是否为空（页面未加载）
        try:
            body = await self._body_text(1000)
            if not body or len(body) < 50 or self._verification_prompt_visible(body):
                return False
        except Exception:
            pass
        if await self._login_prompt_visible():
            return False
        # 公开详情页也有“消息/立即沟通”，只接受账号入口或实际工作界面。
        try:
            if self._security_url_state(url) == "security_check" and not await self.page.evaluate("""() => {
                const links = Array.from(document.querySelectorAll('a[href*="/job_detail/"]'));
                return links.some(link => link.getClientRects().length && link.textContent.trim())
                    || /暂无相关职位|没有找到相关职位|未找到相关职位|没有符合条件的职位/.test(document.body.innerText);
            }"""):
                return False
            return bool(await self.page.evaluate("""() => {
                const visible = el => {
                    const rect = el.getBoundingClientRect();
                    const style = getComputedStyle(el);
                    return rect.width > 0 && rect.height > 0
                        && style.display !== 'none' && style.visibility !== 'hidden';
                };
                const account = Array.from(document.querySelectorAll(
                    'a[href*="/web/geek/recommend"]'
                )).some(el => visible(el) && (el.innerText || '').trim()
                    && !/登录|注册/.test(el.innerText));
                const workspace = Array.from(document.querySelectorAll(
                    '.friend-content, #chat-input, .resume-container'
                )).some(visible);
                return account || workspace;
            }""")) and self.page.url == url and not self._security_navigation_state(url)
        except Exception:
            return False

    async def login(self):
        login_state = await self.open_login_page()
        if login_state in SECURITY_CHECK_MESSAGES:
            print(SECURITY_CHECK_MESSAGES[login_state])
        elif login_state != "ready":
            print("\n[UNLOCK] 浏览器已打开，请扫码登录")
        for i in range(600):
            status = await self.session_status()
            if status["logged_in"]:
                print(status["message"])
                return
            if status["state"] in {"verification_loop", "page_error", "closed"}:
                raise BrowserSessionError(status["message"])
            if i > 0 and i % 30 == 0:
                print("  [WAIT] %ds" % i)
            await asyncio.sleep(1)
        raise TimeoutError("扫码登录超时或未确认进入已登录页面")

    # ── 搜索列表页 ──

    async def _extract_current_page_jobs(self):
        """从当前页面提取岗位列表（单页，不翻页）。"""
        # 检查页面是否需要登录
        try:
            login_check = await self.page.evaluate("""() => {
                const body = document.body.innerText || '';
                return {
                    hasLogin: body.includes('登录') || body.includes('请先登录'),
                    hasJobList: document.querySelectorAll('a[href*="/job_detail/"]').length,
                    pageTitle: document.title,
                    bodyLength: body.length,
                    firstLines: body.split('\\n').slice(0, 10).join(' | ')
                };
            }""")
            print(f"  [检查] 页面状态: {login_check}")
            if login_check.get('hasLogin') and login_check.get('hasJobList', 0) == 0:
                print(f"  [警告] 页面需要登录，请先在浏览器中登录BOSS直聘")
                return []
        except Exception as e:
            print(f"  [检查] 页面检查失败: {e}")

        # 直接从链接提取岗位
        links = await self._extract_links()
        print(f"  [提取] 找到 {len(links or [])} 个链接")
        if not links:
            return []

        jobs = []
        for link in links:
            url = link.get("href", "")
            title = (link.get("title") or "").strip()
            if not url or not title or len(title) < 2 or len(title) > 60:
                continue
            # 排除非岗位标题
            if re.search(r'公司|工商|安全|竞争力|评论|相似|推荐|首页|消息|简历|APP|海外|校招', title):
                continue
            jobs.append({
                "title": title,
                "salary": "",
                "company": "",
                "experience": "",
                "education": "",
                "city": "",
                "url": url,
                "description": "",
                "hr_name": "",
                "hr_title": "",
            })
        print(f"  [提取] 过滤后 {len(jobs)} 个岗位")
        return jobs

    def _ensure_security_check_clear(self):
        security_state = self._security_navigation_state(self.page.url)
        if security_state:
            raise BrowserSessionError(SECURITY_CHECK_MESSAGES[security_state])

    async def recommended_jobs(self, max_pages=3):
        from .recommendations import read_jobs
        return await read_jobs(self, max_pages=max_pages)

    async def search(self, keyword, city_code="100010000", max_pages=3):
        """搜索关键词，支持无限滚动分页加载。

        Args:
            keyword: 搜索关键词
            city_code: 城市代码
            max_pages: 最大加载页数（默认3页，避免翻到死岗位）

        Returns:
            去重后的岗位列表
        """
        url = "https://www.zhipin.com/web/geek/jobs?query=%s&city=%s" % (
            quote_plus(keyword, encoding='utf-8'),
            city_code,
        )
        for attempt in range(3):
            try:
                self._ensure_security_check_clear()
                await self.page.goto(url, wait_until="domcontentloaded", timeout=20000)
                await async_pause(3, 5)
                self._ensure_security_check_clear()

                if urlsplit(self.page.url).path.rstrip('/') not in {'/web/geek/jobs', '/web/geek/job'}:
                    raise BrowserSessionError("搜索页未能保持打开，已停止采集。请在 Chrome 中检查登录或验证提示。")
                actual_query = parse_qs(urlsplit(self.page.url).query)
                if actual_query.get("city", [""])[0] != str(city_code) or actual_query.get("query", [""])[0] != keyword:
                    raise BrowserSessionError("BOSS 搜索地区或岗位方向未同步，已停止处理，避免投递到错误地区。")
                if not await self.is_logged_in_page():
                    raise BrowserSessionError("搜索页尚未登录或加载未完成，请先在 Chrome 中处理。")

                # 调试：检查搜索页面状态
                try:
                    page_info = await self.page.evaluate("""() => {
                        return {
                            url: location.href,
                            title: document.title,
                            bodyLen: (document.body.innerText || '').length,
                            firstLines: (document.body.innerText || '').split('\\n').filter(s=>s.trim()).slice(0, 8).join(' | '),
                            linkCount: document.querySelectorAll('a[href*="/job_detail/"]').length,
                            hasLogin: (document.body.innerText || '').includes('登录'),
                            hasSearch: document.querySelectorAll('.job-search-form, .search-job-box, [class*="search-box"]').length,
                        };
                    }""")
                    print(f"  [搜索页面] URL: {page_info.get('url','?')}")
                    print(f"  [搜索页面] 标题: {page_info.get('title','?')}")
                    print(f"  [搜索页面] 链接数: {page_info.get('linkCount',0)}, 需登录: {page_info.get('hasLogin',False)}")
                    print(f"  [搜索页面] 内容: {page_info.get('firstLines','')[:300]}")
                except Exception as e:
                    print(f"  [搜索页面] 调试失败: {e}")

                # 尝试从 BOSS直聘 API 获取结构化数据（包含真实薪资）
                api_jobs = await self._extract_jobs_from_api(keyword, city_code, max_pages=max_pages)
                if api_jobs:
                    print(f"  [API] 获取到 {len(api_jobs)} 个岗位（含薪资）")
                    return api_jobs

                # 降级：从 DOM 提取
                all_jobs = []
                seen_urls = set()
                no_new_count = 0
                low_quality_count = 0  # 连续低质量页计数

                for page in range(max_pages):
                    # 提取当前页面岗位
                    if page == 0:
                        await self._scroll_all()
                    else:
                        # 滚动到底部触发加载
                        old_job_count = await self.page.evaluate("""
                            () => document.querySelectorAll('a[href*="/job_detail/"]').length
                        """)
                        scrolled = await self._scroll_to_bottom()
                        if scrolled <= 0:
                            print(f"  [分页] 第{page+1}页: 无法继续滚动，停止")
                            break
                        # 等待新内容加载
                        loaded = await self._wait_for_new_jobs(old_job_count)
                        if not loaded:
                            print(f"  [分页] 第{page+1}页: 无新内容加载，停止")
                            no_new_count += 1
                            if no_new_count >= 2:
                                break
                            continue
                        # 滚动加载后重新扫描全部内容
                        await self._scroll_all()

                    jobs = await self._extract_job_cards()

                    # 去重：只保留新岗位
                    new_jobs = []
                    for j in jobs:
                        if j["url"] and j["url"] not in seen_urls:
                            seen_urls.add(j["url"])
                            new_jobs.append(j)
                        elif not j["url"]:
                            key = j["title"] + "|" + j["salary"] + "|" + j.get("company", "")
                            if key not in seen_urls:
                                seen_urls.add(key)
                                new_jobs.append(j)

                    if new_jobs:
                        all_jobs.extend(new_jobs)
                        no_new_count = 0
                        # 检查新岗位质量：如果新增太少，可能是到了死岗位区域
                        if len(new_jobs) <= 3:
                            low_quality_count += 1
                        else:
                            low_quality_count = 0
                        print(f"  [分页] 第{page+1}页: 新增 {len(new_jobs)} 条（累计 {len(all_jobs)} 条）")
                    else:
                        no_new_count += 1
                        low_quality_count += 1
                        print(f"  [分页] 第{page+1}页: 无新岗位")
                        if no_new_count >= 2:
                            break

                    # 智能停止：连续50页低质量（<=3条新岗位），停止翻页
                    if low_quality_count >= 50:
                        print(f"  [分页] 连续低质量页，停止翻页")
                        break

                    # 已获取足够岗位（30+），停止
                    if len(all_jobs) >= 30:
                        print(f"  [分页] 已获取 {len(all_jobs)} 条，足够使用")
                        break

                    # 页间延迟
                    if page < max_pages - 1:
                        await async_pause(2, 3)

                print(f"  [搜索] {keyword}@{city_code}: 共获取 {len(all_jobs)} 条（{min(page+1, max_pages)} 页）")
                return all_jobs

            except BrowserSessionError:
                raise
            except Exception as e:
                if attempt < 2:
                    print(f"  [WARN] 搜索重试 ({attempt+1}/3): {e}")
                    await async_pause(2, 4)
                else:
                    print(f"  [FAIL] 搜索失败: {keyword}@{city_code}: {e}")
                    return []

    def _filter_by_welfare(self, jobs, welfare_keywords):
        """福利筛选：AND逻辑，所有关键词都必须匹配。纯 Python，无需 async。"""
        if not welfare_keywords:
            return jobs
        filtered = []
        for j in jobs:
            tags = " ".join(j.get("welfareList", []) or [])
            if not tags:
                tags = j.get("description", "") or ""
            if all(kw in tags for kw in welfare_keywords):
                filtered.append(j)
        return filtered

    async def _extract_jobs_from_api(self, keyword, city_code, max_pages=3):
        """通过 BOSS直聘 API 获取结构化岗位数据（包含真实薪资）。"""
        import json
        all_jobs = []
        seen_urls = set()

        for page in range(1, max_pages + 1):
            try:
                api_url = f"https://www.zhipin.com/wapi/zpgeek/search/joblist.json?query={quote_plus(keyword, encoding='utf-8')}&city={city_code}&page={page}&pageSize=30"
                data = await self.page.evaluate("""async (url) => {
                    try {
                        const res = await fetch(url, {credentials: 'include'});
                        return await res.json();
                    } catch(e) {
                        return {error: e.message};
                    }
                }""", api_url)

                if not data or data.get("error"):
                    print(f"  [API] 第{page}页请求失败: {data.get('error', 'unknown')}")
                    break

                job_list = data.get("zpData", {}).get("jobList", [])
                if not job_list:
                    print(f"  [API] 第{page}页无岗位数据")
                    break

                for job in job_list:
                    url = "/job_detail/" + job.get("encryptJobId", "") + ".html"
                    if url in seen_urls:
                        continue
                    seen_urls.add(url)

                    # 薪资格式化：API 返回 salaryDesc 或 salary
                    salary = job.get("salaryDesc", "") or job.get("salary", "")
                    if not salary:
                        # 从 lowSalary/highSalary 构建
                        low = job.get("lowSalary", 0)
                        high = job.get("highSalary", 0)
                        if low and high:
                            salary = f"{int(low)}-{int(high)}K"

                    title = job.get("jobName", "")
                    company = job.get("brandName", "")
                    city = job.get("cityName", "") + (job.get("areaDistrict", "") or "")
                    experience = job.get("jobExperience", "")
                    education = job.get("jobDegree", "")

                    all_jobs.append({
                        "title": title,
                        "salary": salary,
                        "company": company,
                        "experience": experience,
                        "education": education,
                        "city": city,
                        "url": url,
                        "description": "",
                        "hr_name": job.get("bossName", ""),
                        "hr_title": job.get("bossTitle", ""),
                    })

                print(f"  [API] 第{page}页: 获取 {len(job_list)} 个岗位（累计 {len(all_jobs)}）")

                # 翻页间隔
                if page < max_pages:
                    await async_pause(2, 3)

            except Exception as e:
                print(f"  [API] 第{page}页异常: {e}")
                break

        return all_jobs

    async def _extract_job_cards(self):
        """优先从岗位卡片 DOM 提取，避免正文行号变化导致链接和岗位错配。"""
        try:
            # 先等待岗位列表加载
            try:
                await self.page.wait_for_selector('a[href*="/job_detail/"]', timeout=5000)
            except Exception:
                pass

            rows = await self.page.evaluate("""() => {
                const cards = [];
                const seen = new Set();
                const skipReasons = {dup:0, noSalary:0, noTitle:0, badTitle:0, ok:0};
                // 遍历所有岗位链接
                const allLinks = document.querySelectorAll('a[href*="/job_detail/"]');
                const debugInfo = {totalLinks: allLinks.length, hrefs: [], sampleTexts: []};
                allLinks.forEach(a => {
                    const rawHref = a.getAttribute('href') || '';
                    debugInfo.hrefs.push(rawHref);
                    if (!rawHref || seen.has(rawHref)) { skipReasons.dup++; return; }
                    seen.add(rawHref);
                    const href = a.href || rawHref;

                    // 向上找最近的卡片容器（最多8层）
                    let card = a;
                    for (let i = 0; i < 8; i++) {
                        card = card.parentElement;
                        if (!card) break;
                        const cls = card.className || '';
                        if (cls.includes('job-card') || cls.includes('job-primary') ||
                            cls.includes('search-job') || cls.includes('job-list') ||
                            cls.includes('job-info') || cls.includes('job-detail') ||
                            card.tagName === 'LI') break;
                    }
                    if (!card) card = a;

                    const text = (card.innerText || '').trim();
                    const lines = text.split('\\n').map(s => s.trim()).filter(Boolean);

                    // 保存前3个链接的文本和薪资HTML用于调试
                    if (debugInfo.sampleTexts.length < 3) {
                        const salaryArea = card.querySelector('.salary, .job-salary, [class*="salary"], [class*="Salary"], .red, .text-red, .job-info, .info-primary');
                        // 尝试从 data 属性获取薪资
                        const dataAttrs = {};
                        for (const attr of (salaryArea || card).attributes) {
                            if (attr.name.startsWith('data-')) dataAttrs[attr.name] = attr.value;
                        }
                        debugInfo.sampleTexts.push({
                            text: lines.slice(0, 8).join(' | '),
                            salaryHTML: salaryArea ? salaryArea.innerHTML.substring(0, 300) : 'NOT_FOUND',
                            salaryClass: salaryArea ? salaryArea.className : 'NONE',
                            dataAttrs: JSON.stringify(dataAttrs),
                            cardOuterHTML: card.outerHTML.substring(0, 500),
                        });
                    }

                    // 薪资：先尝试从专门的薪资元素提取，再从文本行匹配
                    let salary = '';
                    let salIdx = -1;

                    // 方法1: 从薪资专用元素提取（BOSS直聘用特殊字体渲染数字，innerText可能丢失）
                    const salaryEl = card.querySelector('.salary, .job-salary, [class*="salary"], [class*=" Salary"], .red, .text-red');
                    if (salaryEl) {
                        const salText = (salaryEl.textContent || salaryEl.innerText || '').trim();
                        if (salText && /\\d/.test(salText)) {
                            salary = salText;
                        }
                    }

                    // 方法2: 从文本行匹配
                    if (!salary) {
                        for (let i = 0; i < lines.length; i++) {
                            if (/\\d+[-~]\\d+[Kk元]/.test(lines[i]) && lines[i].length < 30) {
                                salary = lines[i];
                                salIdx = i;
                                break;
                            }
                        }
                    }
                    if (!salary) { skipReasons.noSalary++; return; }

                    // 岗位名称：薪资前一行，或链接文字第一行
                    let title = '';
                    if (salIdx > 0) {
                        title = lines[salIdx - 1];
                    }
                    if (!title) {
                        title = (a.innerText || '').trim().split('\\n')[0];
                    }
                    if (!title || title.length < 2 || title.length > 60) return;
                    if (/公司|工商|安全|竞争力|评论|相似|推荐/.test(title)) return;

                    // 公司名称：尝试多种方法
                    let company = '';

                    // 方法1: 从BOSS卡片DOM中找 .company-name 或 .boss-name 或 .name
                    const companyEl = card.querySelector('.company-name, .boss-name, [class*="company-name"], [class*="boss-name"]');
                    if (companyEl) {
                        company = (companyEl.innerText || '').trim();
                    }

                    // 方法2: 尝试从链接/卡片的title属性提取（BOSS常把公司名放在title里）
                    if (!company) {
                        const titleAttr = card.getAttribute('title') || a.getAttribute('title') || '';
                        // title格式可能为"岗位名 - 公司名 - 城市"或类似
                        const titleParts = titleAttr.split(/[-|·]/).map(s => s.trim()).filter(Boolean);
                        for (const part of titleParts) {
                            if (part !== title && part.length >= 2 && part.length <= 30 && !/\\d/.test(part)) {
                                company = part;
                                break;
                            }
                        }
                    }

                    // 方法3: 文本行解析（更宽松的skip规则）
                    if (!company) {
                        const skipPat = /\\d+[-~]\\d|经验|应届|在校|本科|硕士|博士|大专|中专|中技|高中|学历|五险|社保/i;
                        for (let i = (salIdx >= 0 ? salIdx + 1 : 1); i < Math.min(lines.length, (salIdx >= 0 ? salIdx + 6 : 6)); i++) {
                            const l = lines[i];
                            // 2-30字，含中文字符，不以数字开头，不含skip关键词
                            if (l.length >= 2 && l.length <= 30 && /[一-鿿]/.test(l) && !/^\\d/.test(l) && !skipPat.test(l)) {
                                company = l;
                                break;
                            }
                        }
                    }

                    // 城市：尝试多种方法
                    let city = '';

                    // 方法1: 找带·的行
                    for (const l of lines) {
                        if (l.includes('·') && l.length < 30) {
                            city = l.split('·')[0].trim();
                            if (city.length >= 2 && city.length <= 10) break;
                            city = '';
                        }
                    }

                    // 方法2: 找 .job-area 或 .area-name
                    if (!city) {
                        const areaEl = card.querySelector('.job-area, .area-name, [class*="area"], [class*="city"]');
                        if (areaEl) {
                            const areaText = (areaEl.innerText || '').trim();
                            const cityMatch = areaText.match(/^([^-·]+)/);
                            if (cityMatch) city = cityMatch[1].trim();
                        }
                    }

                    // 经验 & 学历
                    let experience = lines.find(x => /^\\d+[-~]\\d+年|^\\d+年|^经验不限$|^应届$|^在校$/.test(x) && x.length < 20) || '';
                    let education = lines.find(x => /^(本科|硕士|博士|大专|中专|中技|高中|学历不限|不限)$/.test(x)) || '';

                    skipReasons.ok++;
                    cards.push({title, salary, company, city, experience, education, url: href, _debug: lines.slice(0, 5).join(' | ')});
                });
                debugInfo.skipReasons = skipReasons;
                return {cards, debug: debugInfo};
            }""")
        except Exception as e:
            print(f"  [提取] JavaScript执行异常: {e}")
            return []

        # 始终打印调试信息（无论是否有卡片）
        debug_info = (rows or {}).get("debug", {})
        skip = debug_info.get("skipReasons", {})
        print(f"  [调试] 找到 {len((rows or {}).get('cards', []))} 个岗位卡片, 总链接数: {debug_info.get('totalLinks', 0)}")
        print(f"  [调试] 跳过原因: 重复={skip.get('dup',0)}, 无薪资={skip.get('noSalary',0)}, 无标题={skip.get('noTitle',0)}, 标题不合规={skip.get('badTitle',0)}, 保留={skip.get('ok',0)}")
        for i, s in enumerate(debug_info.get("sampleTexts", [])):
            if isinstance(s, dict):
                print(f"  [调试] 样本{i+1}: {s.get('text','')[:200]}")
                print(f"  [调试]   薪资class={s.get('salaryClass','')}, data={s.get('dataAttrs','')}")
                print(f"  [调试]   卡片HTML: {s.get('cardOuterHTML','')[:400]}")
            else:
                print(f"  [调试] 样本{i+1}: {s[:300]}")

        if not rows or not rows.get("cards"):
            return []

        result = []
        seen = set()
        for row in rows["cards"]:
            url = (row.get("url") or "").strip()
            title = (row.get("title") or "").strip()
            if not url or not title or url in seen:
                continue
            seen.add(url)
            salary = decode_salary((row.get("salary") or "").strip())
            company = (row.get("company") or "").strip()
            city = (row.get("city") or "").strip()
            experience = (row.get("experience") or "").strip()
            education = (row.get("education") or "").strip()

            result.append({
                "title": title,
                "salary": salary,
                "company": company,
                "experience": experience,
                "education": education,
                "city": city,
                "url": url,
                "description": "",
                "hr_name": "",
                "hr_title": "",
            })
        return result

    async def _scroll_all(self):
        """滚动加载所有岗位（单页内）。"""
        try:
            h = await self.page.evaluate("document.body.scrollHeight")
            for p in range(0, int(h) + 400, 400):
                await self.page.evaluate("window.scrollTo(0,%d)" % p)
                await asyncio.sleep(random.uniform(0.3, 0.6))
        except Exception:
            pass

    async def _scroll_to_bottom(self):
        """滚动到页面底部，触发无限加载。返回新增内容高度。"""
        try:
            old_height = await self.page.evaluate("document.body.scrollHeight")
            await self.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(random.uniform(1.5, 2.5))
            new_height = await self.page.evaluate("document.body.scrollHeight")
            return new_height - old_height
        except Exception:
            return 0

    async def _wait_for_new_jobs(self, old_count, timeout=8):
        """等待新岗位加载完成。"""
        start = time.time()
        while time.time() - start < timeout:
            current = await self.page.evaluate("""
                () => document.querySelectorAll('a[href*="/job_detail/"]').length
            """)
            if current > old_count:
                return True
            await asyncio.sleep(0.5)
        return False

    @staticmethod
    def is_hr_inactive(activity_text: str) -> bool:
        """判断 HR 是否不活跃（超过7天未活跃）。

        活跃度映射：
        - 刚刚活跃/今日活跃/日内活跃/本周活跃 → 活跃（7天内）
        - 本月活跃/半年前活跃/近半年活跃 → 不活跃（超过7天）
        - 空值 → 视为不活跃（无法确认）
        """
        if not activity_text:
            return True  # 无活跃信息，视为不活跃
        # 7天内活跃的关键词（与 score_hr_activity 保持一致）
        active_patterns = ['刚刚活跃', '今日活跃', '日内活跃', '本周活跃']
        for pat in active_patterns:
            if pat in activity_text:
                return False
        # 本月及更早视为不活跃
        return True

    async def _extract_links(self):
        try:
            result = await self.page.evaluate("""()=>{
                const r=[];const s=new Set();
                const all = document.querySelectorAll('a[href*="/job_detail/"]');
                const debugHrefs = [];
                all.forEach(a=>{
                    const raw = a.getAttribute('href') || '';
                    const full = a.href || raw;
                    const t=(a.innerText||'').trim();
                    debugHrefs.push({raw: raw.substring(0, 80), full: full.substring(0, 80), title: t.substring(0, 30)});
                    // 用 raw href 去重（相对路径），但存储 full href
                    if(raw && t && !s.has(raw) && t.length<60){s.add(raw);r.push({href:full,title:t.substring(0,60)});}
                });
                return {links: r, total: all.length, url: location.href, sample: debugHrefs.slice(0, 5)};
            }""")
            print(f"  [链接] 页面URL: {result.get('url','?')}")
            print(f"  [链接] 总链接: {result.get('total',0)}, 有效: {len(result.get('links',[]))}")
            print(f"  [链接] 样本: {result.get('sample',[])}")
            return result.get("links", [])
        except Exception as e:
            print(f"  [链接] 提取失败: {e}")
            return []

    # ── 详情页 ──

    async def fetch_detail(self, url):
        """访问详情页，提取岗位描述 + HR/招聘者信息 + HR活跃度（含重试）"""
        result = {"description": "", "hr_name": "", "hr_title": "", "hr_activity": ""}
        print(f"  [详情] 开始抓取: {url}")
        try:
            # 外层超时调整为 70s，确保内层重试能完整执行（20s × 3 次 + 缓冲时间）
            return await asyncio.wait_for(self._fetch_detail_inner(url, result), timeout=70)
        except asyncio.TimeoutError:
            print(f"  [FAIL] 详情抓取全局超时(70s): {url}")
            return result

    async def _fetch_detail_inner(self, url, result):
        """fetch_detail 的内部实现。"""
        target_path = urlsplit(url).path.rstrip("/")
        for attempt in range(3):
            try:
                self._ensure_security_check_clear()
                # 先关闭可能的弹窗/对话框
                try:
                    await self.page.keyboard.press("Escape")
                    await asyncio.sleep(0.2)
                except Exception:
                    pass
                # 用 asyncio.wait_for 包裹导航，确保超时生效
                try:
                    await asyncio.wait_for(
                        self.page.goto(url, wait_until="commit", timeout=15000),
                        timeout=20
                    )
                except asyncio.TimeoutError:
                    print(f"  [WARN] 页面导航超时(20s) ({attempt+1}/3): {url}")
                    if attempt == 2:
                        return result
                    await asyncio.sleep(1)
                    continue
                # 等待页面内容加载
                try:
                    await self.page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass
                self._ensure_security_check_clear()
                current = urlsplit(self.page.url)
                if not self._is_boss_url(current) or current.path.rstrip("/") != target_path:
                    print("  [WARN] 已离开目标职位页，停止提取详情")
                    return result
                print(f"  [详情] 页面加载完成: {current.path}")
                break
            except BrowserSessionError as exc:
                print(f"  [WARN] 停止提取详情：{exc}")
                return result
            except Exception as e:
                print(f"  [WARN] 详情页异常 ({attempt+1}/3): {e}")
                if attempt == 2:
                    print(f"  [FAIL] 详情页失败: {url}")
                    return result
                await async_pause(1, 2)
        try:
            await async_pause(0.5, 1)
            print(f"  [详情] 开始提取数据")

            # 先关闭可能的弹窗
            try:
                await self.page.keyboard.press("Escape")
                await asyncio.sleep(0.3)
            except Exception:
                pass

            # ── 提取招聘者信息（带超时）──
            try:
                hr_info = await asyncio.wait_for(self.page.evaluate("""() => {
                    const body = document.body.innerText || '';
                    const lines = body.split('\\n').map(l => l.trim()).filter(Boolean);
                    let hrName = '', hrTitle = '';
                    for (let i = 0; i < lines.length; i++) {
                        const l = lines[i];
                        if (l.includes('HR') || l.includes('招聘者') || l.includes('招聘经理') ||
                            l.includes('人事') || l.includes('HRBP') || l.includes('猎头')) {
                            if (i > 0 && lines[i-1].length <= 6 && !/\\d|省|市|区|路|号|招聘|公司|BOSS/.test(lines[i-1])) {
                                hrName = lines[i-1];
                            }
                            hrTitle = l;
                            break;
                        }
                    }
                    const bossSelectors = [
                        '.boss-info-attr', '.boss-info', '.recruiter-info',
                        '.boss-name', '.recruiter-name', '[class*="boss"]',
                    ];
                    for (const sel of bossSelectors) {
                        const el = document.querySelector(sel);
                        if (el && el.innerText.trim()) {
                            const t = el.innerText.trim();
                            if (t.length <= 15) {
                                if (!hrName) hrName = t;
                                break;
                            }
                        }
                    }
                    // HR活跃度提取
                    const activityPatterns = ['刚刚活跃', '今日活跃', '日内活跃', '本周活跃', '本月活跃', '半年前活跃', '近半年活跃'];
                    let activity = '';
                    for (const line of lines) {
                        for (const pat of activityPatterns) {
                            if (line.includes(pat)) { activity = pat; break; }
                        }
                        if (activity) break;
                    }
                    if (!activity) {
                        const actEls = document.querySelectorAll('[class*="active-time"], [class*="activity"], .boss-info-time');
                        for (const el of actEls) {
                            const t = (el.innerText || '').trim();
                            for (const pat of activityPatterns) {
                                if (t.includes(pat)) { activity = pat; break; }
                            }
                            if (activity) break;
                        }
                    }
                    return {hrName, hrTitle, activity};
                }"""), timeout=10)
                result["hr_name"] = (hr_info.get("hrName") or "").strip()
                result["hr_title"] = (hr_info.get("hrTitle") or "").strip()
                result["hr_activity"] = (hr_info.get("activity") or "").strip()
                print(f"  [详情] HR信息提取完成: {result['hr_name']} | {result['hr_activity']}")
            except asyncio.TimeoutError:
                print(f"  [WARN] HR信息提取超时(10s)")
            except Exception as e:
                print(f"  [WARN] HR信息提取异常: {e}")

            # ── 提取岗位描述（带超时）──
            desc_text = ""
            try:
                desc_selectors = [
                    '.job-detail-section .job-sec-text',
                    '.job-sec-text',
                    '.job-detail',
                    '[class*="job-detail"]',
                    '.text-job',
                ]
                for sel in desc_selectors:
                    try:
                        el = await asyncio.wait_for(self.page.query_selector(sel), timeout=5)
                    except asyncio.TimeoutError:
                        print(f"  [WARN] 选择器 {sel} 超时")
                        continue
                    if el:
                        try:
                            desc_text = (await asyncio.wait_for(el.inner_text(), timeout=5)).strip()
                        except asyncio.TimeoutError:
                            print(f"  [WARN] 元素文本提取超时")
                            continue
                        if desc_text and len(desc_text) > 20:
                            print(f"  [详情] CSS描述提取成功: {len(desc_text)}字 (选择器: {sel})")
                            break
                        desc_text = ""
            except Exception as e:
                print(f"  [WARN] CSS描述提取异常: {e}")

            print(f"  [详情] 开始提取页面文本...")
            # 再次关闭弹窗
            try:
                await self.page.keyboard.press("Escape")
                await asyncio.sleep(0.2)
            except Exception:
                pass
            body = None
            # 使用 JavaScript 直接提取，比 inner_text 更可靠
            try:
                body = await asyncio.wait_for(
                    self.page.evaluate("() => document.body ? document.body.innerText : ''"),
                    timeout=8
                )
            except asyncio.TimeoutError:
                print(f"  [WARN] JavaScript文本提取超时(8s)")
            except Exception as e:
                print(f"  [WARN] JavaScript文本提取异常: {e}")
            if not body:
                # 最后尝试 inner_text
                try:
                    body = await asyncio.wait_for(self.page.inner_text("body"), timeout=5)
                except Exception:
                    pass
            if not body:
                print(f"  [WARN] 页面文本提取失败，跳过")
                return result
            lines = [l.strip() for l in body.split("\n") if l.strip()]

            skill_lines = []
            capture = False
            for l in lines:
                if "职位描述" in l or "岗位职责" in l:
                    capture = True
                    continue
                if capture:
                    # 停止词：遇到这些标记说明描述部分结束
                    if any(
                        stop in l
                        for stop in [
                            "公司介绍",
                            "工商信息",
                            "BOSS 安全提示",
                            "竞争力分析",
                            "相似职位",
                            "推荐公司",
                            "该公司的其他职位",
                        ]
                    ):
                        break
                    # 跳过HR信息行（名字、活跃状态、公司名后缀）
                    if re.match(r'^(刚刚活跃|今日活跃|\d+日内活跃|日内活跃|本周活跃|本月活跃|半年前活跃|近半年活跃)$', l):
                        continue
                    if l in ("招聘者", "招聘经理", "HR", "HRBP", "人事", "猎头"):
                        continue
                    # 跳过公司名后的装饰行
                    if l in ("·", "招聘者", "BOSS"):
                        continue
                    skill_lines.append(l)
            # 清理尾部可能混入的HR信息
            while skill_lines and skill_lines[-1] in ("·", "招聘者", "招聘经理", "HR", "HRBP", "人事", "猎头", "BOSS"):
                skill_lines.pop()
            # 移除尾部的活跃状态和公司信息
            cleaned = []
            for l in skill_lines:
                if re.match(r'^(刚刚活跃|今日活跃|\d+日内活跃|日内活跃|本周活跃|本月活跃|半年前活跃|近半年活跃)$', l):
                    continue
                cleaned.append(l)

            # 清理CSS选择器提取的描述中的HR信息和无关内容
            if desc_text:
                desc_lines = [l.strip() for l in desc_text.split("\n") if l.strip()]
                filtered_desc = []
                for dl in desc_lines:
                    # 跳过HR活跃状态
                    if re.match(r'^(刚刚活跃|今日活跃|\d+日内活跃|日内活跃|本周活跃|本月活跃|半年前活跃|近半年活跃)$', dl):
                        continue
                    # 跳过HR相关标记
                    if dl in ("·", "招聘者", "招聘经理", "HR", "HRBP", "人事", "猎头", "BOSS"):
                        continue
                    # 跳过停止词后的内容
                    if any(stop in dl for stop in ["公司介绍", "工商信息", "BOSS 安全提示", "竞争力分析",
                                                    "相似职位", "推荐公司", "该公司的其他职位", "看过该职位的人还看了"]):
                        break
                    filtered_desc.append(dl)
                desc_text = "\n".join(filtered_desc)

            # 优先使用CSS选择器提取的描述，如果更完整的话
            text_desc = "\n".join(cleaned) if cleaned else ""
            if desc_text and len(desc_text) > len(text_desc):
                result["description"] = desc_text
            else:
                result["description"] = text_desc

            # 如果 JS 没抓到招聘者信息，从文本中尝试解析
            if not result["hr_name"]:
                for i, l in enumerate(lines):
                    if l in ("HR", "招聘者", "招聘经理", "HRBP", "人事", "猎头"):
                        if i > 0 and len(lines[i - 1]) <= 6:
                            result["hr_name"] = lines[i - 1]
                            result["hr_title"] = l
                            break

            print(f"  [详情] 提取完成: desc={len(result['description'])}字 HR={result['hr_name']} 活跃={result['hr_activity']}")

        except Exception as e:
            print(f"  [WARN] 数据提取异常: {e}")
        return result


# ══════════════════════════════════════
#  分析
# ══════════════════════════════════════


def skill_gap(jobs):
    c = Counter()
    for j in jobs:
        text = (j.get("description") or "") + " " + (j.get("title") or "")
        seen = set()
        for cat, skills in parse_skills(text).items():
            for s in skills:
                if s.lower() not in seen:
                    seen.add(s.lower())
                    c[s] += 1
    have, miss = [], []
    for s, n in c.most_common():
        (have if s.lower() in MY_SKILLS else miss).append({"skill": s, "count": n})
    return {"have": have, "missing": miss, "total": len(jobs)}


# ══════════════════════════════════════
#  输出
# ══════════════════════════════════════


def output_report(jobs):
    lines = ["# 招聘日报 · %s\n" % DATE_STR]
    lines.append("> 来源：**BOSS直聘** · 无薪资限制 · 共 %d 条\n---\n" % len(jobs))

    for i, j in enumerate(jobs, 1):
        lines.append("### %d. %s %s" % (i, j["title"], j["salary"]))
        lines.append("- 公司: %s" % (j.get("company") or "未显示"))
        if j.get("city"):
            lines.append("- 城市: %s" % j["city"])
        if j.get("experience"):
            lines.append("- 经验: %s" % j["experience"])
        if j.get("education"):
            lines.append("- 学历: %s" % j["education"])
        if j.get("hr_name"):
            lines.append("- 👤 招聘者: %s (%s)" % (j["hr_name"], j.get("hr_title") or ""))
        if j.get("url"):
            lines.append("- 链接: %s" % j["url"])
        desc = j.get("description", "")
        if desc:
            lines.append("- 岗位技能：%s" % desc[:600])
        lines.append("---\n")
    lines.append("\n*数据采集于 %s，BOSS直聘*\n" % DATE_STR)
    return "\n".join(lines)


def skill_report(gap):
    lines = ["# AI Agent 技能差距分析报告 · %s\n" % DATE_STR]
    lines.append("> 基于 BOSS 直聘 %d 个岗位\n---\n" % gap["total"])
    lines.append("## 一、[OK] 你已拥有的技能\n")
    for item in gap["have"]:
        lines.append("- **%s**: %d个岗位" % (item["skill"], item["count"]))
    lines.append("\n## 二、🔍 需要查漏补缺\n")
    for item in gap["missing"][:30]:
        p = "🔴" if item["count"] >= 10 else "🟡" if item["count"] >= 5 else "🟢"
        lines.append("- %s **%s**: %d个岗位" % (p, item["skill"], item["count"]))
    return "\n".join(lines)


# ══════════════════════════════════════
#  主流程（独立运行时使用）
# ══════════════════════════════════════


async def _async_main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--login", action="store_true")
    ap.add_argument("--headless", action="store_true", help="显式使用无头模式；默认使用后台有界面浏览器")
    ap.add_argument("--keywords")
    ap.add_argument("--output", default=str(OUTPUT_DIR))
    ap.add_argument("--max-jobs", type=int, default=64)
    args = ap.parse_args()

    if args.login:
        print("请运行 start.bat，在助手的后台登录画面中扫码或手动验证；命令行采集复用已保存的登录态。")
        return

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    keywords = [k.strip() for k in args.keywords.split(",")] if args.keywords else KEYWORDS

    if not STATE_FILE.exists():
        print("[WARN] 请先运行 start.bat，在助手的后台登录画面中完成登录。")
        sys.exit(1)

    sc = BossScraper(headless=args.headless)
    await sc.start()
    try:
        # Phase 1: 搜索列表（关键词 × 城市）
        all_jobs = []
        seen = set()
        for city_name, city_code in CITIES.items():
            for kw in keywords:
                if len(all_jobs) >= args.max_jobs:
                    break
                print("\n📌 搜索: 「%s」@ %s" % (kw, city_name))
                try:
                    jobs = await sc.search(kw, city_code)
                except Exception as e:
                    print("  [WARN] 失败: %s" % e)
                    continue
                ok = []
                for j in jobs:
                    key = j["title"] + j["salary"] + j.get("company", "")
                    if key not in seen:
                        seen.add(key)
                        j["city"] = city_name
                        ok.append(j)
                print("  %d条, 去重后%d条(累计%d)" % (len(jobs), len(ok), len(all_jobs)))
                all_jobs.extend(ok)
                if len(all_jobs) >= args.max_jobs:
                    print("  [STATS] 已达上限%d条" % args.max_jobs)
                    break
                await async_pause(2, 4)
            if len(all_jobs) >= args.max_jobs:
                break

        print("\n[STATS] 共%d条" % len(all_jobs))
        if not all_jobs:
            return

        # Phase 2: 逐个访问详情页
        print("\n🔍 开始采集岗位详情（共%d条）..." % len(all_jobs))
        success = 0
        for i, j in enumerate(all_jobs):
            if not j.get("url"):
                continue
            print(
                "  [%d/%d] %s" % (i + 1, len(all_jobs), j["title"][:25]),
                end=" ",
                flush=True,
            )
            detail = await sc.fetch_detail(j["url"])
            if detail["description"]:
                j["description"] = detail["description"]
                success += 1
            j["hr_name"] = detail.get("hr_name", "")
            j["hr_title"] = detail.get("hr_title", "")
            if detail["description"]:
                print("[OK] %d字 | HR: %s" % (len(detail["description"]), j["hr_name"] or "未识别"))
            else:
                print("[WARN] 无描述 | HR: %s" % (j["hr_name"] or "未识别"))
            await asyncio.sleep(random.uniform(1.5, 3.0))

        print("[STATS] 详情采集: %d/%d条成功" % (success, len(all_jobs)))

        gap = skill_gap(all_jobs)
        print("\n" + "=" * 60)
        print("[STATS] 技能差距分析")
        print("=" * 60)
        for item in gap["have"][:10]:
            print("  [OK] %s: %d个岗位" % (item["skill"], item["count"]))
        for item in gap["missing"][:15]:
            p = "🔴" if item["count"] >= 10 else "🟡" if item["count"] >= 5 else "🟢"
            print("  %s %s: %d个岗位" % (p, item["skill"], item["count"]))

        with open(out_dir / ("招聘日报_%s.md" % DATE_STR), "w", encoding="utf-8") as f:
            f.write(output_report(all_jobs))
        print("📄 日报: %s/招聘日报_%s.md" % (out_dir, DATE_STR))

        csv_path = out_dir / ("招聘数据_%s.csv" % DATE_STR)
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "title",
                    "company",
                    "salary",
                    "city",
                    "experience",
                    "education",
                    "hr_name",
                    "hr_title",
                    "url",
                    "description",
                ],
            )
            writer.writeheader()
            for j in all_jobs:
                writer.writerow({k: j.get(k, "") for k in writer.fieldnames})
        print("[STATS] 数据: %s/招聘数据_%s.csv" % (out_dir, DATE_STR))
        print("\n[OK] 完成！")

    finally:
        await sc.close()


def main():
    asyncio.run(_async_main())


if __name__ == "__main__":
    main()
