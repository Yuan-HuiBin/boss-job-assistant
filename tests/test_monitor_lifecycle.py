"""事件驱动的监控生命周期回归测试，不启动浏览器、不等待真实轮询间隔。"""

import asyncio
import sys
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from boss_app.core import monitor as module

AUTO_FLAGS = (
    "auto_reply_enabled",
    "auto_send_resume_enabled",
    "auto_exchange_wechat_enabled",
    "auto_exchange_phone_enabled",
)


@dataclass
class SleepRequest:
    delay: int
    release: asyncio.Event


class EventClock:
    def __init__(self):
        self.requests = asyncio.Queue()

    async def sleep(self, delay):
        request = SleepRequest(delay, asyncio.Event())
        self.requests.put_nowait(request)
        await request.release.wait()

    async def next_sleep(self):
        # 超时只作为测试失败的保险；正常推进完全由事件决定。
        return await asyncio.wait_for(self.requests.get(), timeout=1)


class OwnedLock(asyncio.Lock):
    """同时检查浏览器调用是否由当前持锁任务发起。"""

    owner = None

    async def acquire(self):
        await super().acquire()
        self.owner = asyncio.current_task()
        return True

    def release(self):
        self.owner = None
        super().release()


class Browser:
    def __init__(self, lock):
        self.lock = lock
        self.calls = []
        self.logged_in = True
        self.keep_alive_ok = True
        self.safety_ok = True
        self.result = {}
        self.heartbeat_hook = None
        self.keep_alive_hook = None
        self.cycle_hook = None

    def record(self, operation):
        assert self.lock.locked()
        assert self.lock.owner is asyncio.current_task()
        self.calls.append(operation)

    async def heartbeat(self):
        self.record("heartbeat")
        if self.heartbeat_hook:
            await self.heartbeat_hook()
        return self.logged_in

    async def keep_alive(self):
        self.record("keep_alive")
        if self.keep_alive_hook:
            await self.keep_alive_hook()
        return self.keep_alive_ok

    async def run_chat_monitor_cycle(self):
        self.record("scan")
        if self.cycle_hook:
            await self.cycle_hook()
        return self.result

    async def check_page_safety(self):
        self.record("safety")
        return self.safety_ok


class MonitorHarness:
    def __init__(self, monkeypatch):
        self.settings = {key: "false" for key in AUTO_FLAGS}
        self.settings.update(
            auto_reply_enabled="true", chat_monitor_poll_sec="17"
        )
        self.clock = EventClock()
        self.lock = OwnedLock()
        self.browser = Browser(self.lock)
        self.monitor = module.ChatMonitor()
        self.ws = SimpleNamespace(broadcast=AsyncMock())
        self.pending = None
        self.task = None
        monkeypatch.setattr(module, "get_setting", lambda key, default="": self.settings.get(key, default))
        monkeypatch.setattr(module.state, "chat_sync_lock", self.lock)
        # 使用模块局部替身，避免修改其它模块共用的 asyncio.sleep。
        monkeypatch.setattr(
            module,
            "asyncio",
            SimpleNamespace(
                sleep=self.clock.sleep, create_task=asyncio.create_task,
                CancelledError=asyncio.CancelledError, Task=asyncio.Task,
            ),
        )
        monkeypatch.setitem(
            sys.modules,
            "llm_client",
            SimpleNamespace(_load_ai_config=lambda: {"api_key": "", "model": "test"}),
        )

    @property
    def events(self):
        return [call.args[0]["type"] for call in self.ws.broadcast.await_args_list]

    def suspend(self, control):
        if control == "pause":
            self.monitor.pause()
        else:
            self.settings.update({key: "false" for key in AUTO_FLAGS})

    def resume(self):
        self.monitor.resume()
        self.settings["auto_reply_enabled"] = "true"

    async def __aenter__(self):
        self.monitor.start(self.browser, self.ws)
        self.task = self.monitor.task
        self.pending = await self.clock.next_sleep()
        assert self.pending.delay == 3
        assert self.browser.calls == []
        await self.tick()
        # 启动等待结束后仍不允许绕过正常轮询直接保活/扫描。
        assert self.pending.delay == 17
        assert self.browser.calls == []
        return self

    async def __aexit__(self, *exc):
        self.monitor.stop()
        await asyncio.wait_for(self.task, timeout=1)
        assert not self.monitor.running
        assert not self.lock.locked()

    async def tick(self):
        self.pending.release.set()
        self.pending = await self.clock.next_sleep()

    async def round(self):
        await self.tick()
        if self.pending.delay == 5:
            assert not self.lock.locked(), "心跳重试等待不得占用浏览器锁"
            await self.tick()
        assert self.pending.delay == 17


@pytest.fixture
def harness(monkeypatch):
    return MonitorHarness(monkeypatch)


@pytest.mark.parametrize("control", ["pause"])
def test_start_and_periodic_rounds_respect_controls(harness, control):
    async def scenario():
        harness.suspend(control)
        async with harness:
            for _ in range(6):
                await harness.round()
            assert harness.browser.calls == []
            assert harness.events == []
            assert harness.monitor.running
            harness.resume()
            await harness.round()
            assert harness.browser.calls == ["heartbeat", "scan", "safety"]
        assert harness.events == ["monitor_stopped"]

    asyncio.run(scenario())


@pytest.mark.parametrize("enabled_flag", AUTO_FLAGS)
def test_each_independent_auto_feature_allows_monitoring(harness, enabled_flag):
    async def scenario():
        harness.settings.update({key: "false" for key in AUTO_FLAGS})
        harness.settings[enabled_flag] = "true"
        async with harness:
            await harness.round()
            assert harness.browser.calls == ["heartbeat", "scan", "safety"]

    asyncio.run(scenario())


def test_all_actions_disabled_still_syncs_and_delivery_lock_is_independent(harness):
    async def scenario():
        harness.settings.update({key: "false" for key in AUTO_FLAGS})
        async with harness:
            async with module.state.browser_sync_lock:
                await harness.round()
            assert harness.browser.calls == ["heartbeat", "scan", "safety"]
    asyncio.run(scenario())


def test_slow_chat_waits_then_recovers_without_scanning_or_false_expiration(harness):
    async def scenario():
        harness.browser.chat_page_status = AsyncMock(return_value={"state": "loading", "message": "等待聊天列表加载"})
        async with harness:
            for _ in range(3):
                await harness.round()
            assert harness.monitor.running and not harness.browser.calls
            assert harness.monitor.message == "等待聊天列表加载"
            assert not harness.events
            harness.browser.chat_page_status.return_value = {"state": "ready", "message": "正在检查招聘方新消息"}
            await harness.round()
            assert harness.browser.calls == ["scan", "safety"]
    asyncio.run(scenario())


def test_waits_for_first_manual_login_without_false_expiration(harness):
    async def scenario():
        harness.browser.logged_in = False
        async with harness:
            for _ in range(6):
                await harness.round()
            assert harness.browser.calls == ["heartbeat"] * 12
            assert harness.events == []
            assert harness.monitor.running
            harness.browser.logged_in = True
            await harness.round()
            assert harness.browser.calls[-3:] == ["heartbeat", "scan", "safety"]
            assert harness.events == []

    asyncio.run(scenario())


def test_browser_lock_prevents_all_reads_and_writes(harness):
    async def scenario():
        async with harness:
            async with harness.lock:
                for _ in range(6):
                    await harness.round()
                assert harness.browser.calls == []
            await harness.round()
            assert harness.browser.calls == ["heartbeat", "scan", "safety"]

    asyncio.run(scenario())


def test_periodic_keep_alive_and_broadcasts_use_guarded_cycles(harness):
    async def scenario():
        result = {"new_messages": 1, "replies_sent": 1, "wechat_exchanged": True}
        harness.browser.result = result
        async with harness:
            for _ in range(5):
                await harness.round()
            assert harness.browser.calls == ["heartbeat", "scan", "safety"] * 4 + [
                "heartbeat", "keep_alive", "scan", "safety"
            ]
            assert harness.events == ["new_messages", "auto_reply_sent", "wechat_exchanged"] * 5
            assert harness.ws.broadcast.await_args_list[0].args[0]["summary"] == result
            harness.suspend("pause")
            before = harness.browser.calls.copy()
            for _ in range(6):
                await harness.round()
            assert harness.browser.calls == before

    asyncio.run(scenario())


@pytest.mark.parametrize("control", ["pause"])
@pytest.mark.parametrize("operation", ["heartbeat", "keep_alive"])
def test_control_changes_during_browser_await_block_next_action(harness, control, operation):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def block():
            entered.set()
            await release.wait()

        async with harness:
            for _ in range(4):
                await harness.round()
            harness.browser.calls.clear()
            setattr(harness.browser, operation + "_hook", block)
            harness.pending.release.set()
            await asyncio.wait_for(entered.wait(), timeout=1)
            assert harness.lock.owner is harness.task
            harness.suspend(control)
            release.set()
            harness.pending = await harness.clock.next_sleep()
            expected = ["heartbeat"] if operation == "heartbeat" else ["heartbeat", "keep_alive"]
            assert harness.browser.calls == expected
            assert harness.events == []
            setattr(harness.browser, operation + "_hook", None)
            harness.resume()
            await harness.round()
            assert harness.browser.calls[-2:] == ["scan", "safety"]

    asyncio.run(scenario())


@pytest.mark.parametrize("control", ["pause"])
def test_control_changes_during_heartbeat_retry_prevent_browser_reads(harness, control):
    async def scenario():
        harness.browser.logged_in = False
        async with harness:
            await harness.tick()
            assert harness.pending.delay == 5
            assert not harness.lock.locked()
            harness.suspend(control)
            await harness.tick()
            assert harness.pending.delay == 17
            assert harness.browser.calls == ["heartbeat"]
            assert harness.events == []
            harness.browser.logged_in = True
            harness.resume()
            await harness.round()
            assert harness.browser.calls[-3:] == ["heartbeat", "scan", "safety"]

    asyncio.run(scenario())


def test_lost_login_never_scans_and_expiration_is_once_per_session(harness):
    async def scenario():
        async with harness:
            await harness.round()
            harness.browser.logged_in = False
            before = harness.browser.calls.copy()
            await harness.round()
            assert harness.events == []
            await harness.round()
            assert harness.events == ["session_expired"]
            for _ in range(3):
                await harness.round()
            assert harness.events == ["session_expired"]
            assert harness.browser.calls[len(before):] == ["heartbeat"] * 10
            assert harness.monitor.running
            harness.browser.logged_in = True
            await harness.round()
            assert harness.browser.calls[-3:] == ["heartbeat", "scan", "safety"]
            harness.browser.logged_in = False
            await harness.round()
            await harness.round()
            assert harness.events == ["session_expired", "session_expired"]

    asyncio.run(scenario())


def test_successful_heartbeat_retry_and_recovery_reset_misses(harness):
    async def scenario():
        async with harness:
            await harness.round()
            harness.browser.logged_in = False
            await harness.round()
            await harness.tick()
            assert harness.pending.delay == 5
            harness.browser.logged_in = True
            await harness.tick()
            assert harness.browser.calls[-3:] == ["heartbeat", "scan", "safety"]
            harness.browser.logged_in = False
            await harness.round()
            assert harness.events == []
            await harness.round()
            assert harness.events == ["session_expired"]

    asyncio.run(scenario())


def test_failed_keep_alive_does_not_scan(harness):
    async def scenario():
        async with harness:
            for _ in range(4):
                await harness.round()
            harness.browser.calls.clear()
            harness.browser.keep_alive_ok = False
            await harness.round()
            assert harness.browser.calls == ["heartbeat", "keep_alive"]
            assert harness.events == []

    asyncio.run(scenario())


def test_scan_error_releases_lock_and_loop_recovers(harness):
    async def scenario():
        async def fail():
            raise RuntimeError("scan failed")

        async with harness:
            harness.browser.cycle_hook = fail
            await harness.tick()
            assert harness.pending.delay == 5
            assert not harness.lock.locked()
            assert harness.events == ["error"]
            harness.browser.cycle_hook = None
            await harness.tick()
            await harness.round()
            assert harness.browser.calls[-3:] == ["heartbeat", "scan", "safety"]

    asyncio.run(scenario())


def test_unsafe_page_waits_without_scanning_until_recovery(harness):
    async def scenario():
        async with harness:
            harness.browser.safety_ok = False
            await harness.round()
            assert harness.events == ["safety_warning"]
            assert harness.monitor.running
            assert harness.monitor.state == "waiting"
            harness.browser.chat_page_status = AsyncMock(return_value={"state": "verification_required", "message": "等待本人验证"})
            before = harness.browser.calls.copy()
            await harness.round()
            assert harness.browser.calls == before and harness.monitor.running
            harness.browser.chat_page_status.return_value = {"state": "ready", "message": "正在检查招聘方新消息"}
            harness.browser.safety_ok = True
            await harness.round()
            assert harness.browser.calls[-2:] == ["scan", "safety"]

    asyncio.run(scenario())


def test_unexpected_exit_retains_error_reason(harness, monkeypatch):
    async def scenario():
        async def broken(*args):
            raise RuntimeError("background task failed")
        monkeypatch.setattr(harness.monitor, "_loop", broken)
        harness.monitor.start(harness.browser, harness.ws)
        task = harness.monitor.task
        with pytest.raises(RuntimeError):
            await task
        assert not harness.monitor.running
        assert harness.monitor.state == "error"
        assert "RuntimeError" in harness.monitor.message
    asyncio.run(scenario())


@pytest.mark.parametrize("stage", ["startup", "retry", "scan"])
def test_stop_cancels_waits_and_releases_browser_lock(harness, stage):
    async def scenario():
        if stage == "startup":
            harness.monitor.start(harness.browser, harness.ws)
            harness.task = harness.monitor.task
            await harness.clock.next_sleep()
            await harness.__aexit__()
        else:
            async with harness:
                if stage == "retry":
                    harness.browser.logged_in = False
                    await harness.tick()
                    assert harness.pending.delay == 5
                else:
                    entered = asyncio.Event()

                    async def block():
                        entered.set()
                        await asyncio.Event().wait()

                    harness.browser.cycle_hook = block
                    harness.pending.release.set()
                    await asyncio.wait_for(entered.wait(), timeout=1)
                    assert harness.lock.owner is harness.task
        assert harness.events == ["monitor_stopped"]

    asyncio.run(scenario())
