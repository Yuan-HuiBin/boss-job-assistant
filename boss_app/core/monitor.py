"""聊天监控循环模块。

提供 ChatMonitor 类，负责独立轮询 BOSS 直聘来信并处理联系方式请求，
包括只读页面状态检查、暂停/恢复控制等。
"""

import asyncio
from typing import Optional

from boss_app.core import state
from boss_app.models.settings import get_setting


class ChatMonitor:
    """后台聊天监控循环管理器。"""

    def __init__(self) -> None:
        self.task: Optional[asyncio.Task] = None
        self.paused: bool = False
        self.page_status = None
        self.message = ""
        self.state = "idle"

    def start(self, automation, ws_manager) -> None:
        """启动监控后台任务。

        Parameters
        ----------
        automation : BossAutomation
            浏览器自动化实例。
        ws_manager : WebSocketManager
            WebSocket 广播管理器。
        """
        if self.task is not None and not self.task.done():
            return
        self.page_status = None
        self.state = "starting"
        self.message = "正在打开沟通页，等待聊天列表加载"
        self.task = asyncio.create_task(self._loop(automation, ws_manager))
        self.task.add_done_callback(self._task_done)
        self._record("monitor_started", automation)

    def stop(self) -> None:
        """停止监控后台任务。"""
        if self.task is not None and not self.task.done():
            self.state = "stopped"
            self.message = "沟通监控已停止"
            self.task.cancel()
        self.task = None

    async def stop_and_wait(self) -> None:
        task = self.task
        self.stop()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    def pause(self) -> None:
        """暂停监控循环（不取消任务）。"""
        self.paused = True

    def resume(self) -> None:
        """恢复监控循环。"""
        self.paused = False

    @property
    def running(self) -> bool:
        """监控任务是否正在运行。"""
        return self.task is not None and not self.task.done()

    # ------------------------------------------------------------------
    #  内部监控循环
    # ------------------------------------------------------------------

    def _record(self, event, automation=None, *, detail=""):
        from boss_app.services.chat_page import record_event
        record_event(event, url=getattr(getattr(automation, "page", None), "url", ""),
                     state=self.state, detail=detail)

    def _task_done(self, task):
        if task.cancelled():
            return
        error = task.exception()
        if error is not None and self.task is task:
            self.state = "error"
            self.message = f"沟通监控异常退出（{type(error).__name__}），请重新开始监控"
            self._record("monitor_failed", detail=type(error).__name__)

    def _can_automate(self) -> bool:
        """同步不依赖自动处理开关，只有手动暂停会阻止轮询。"""
        return not self.paused

    async def _heartbeat(self, automation) -> Optional[bool]:
        """持锁读取登录态；暂不可操作浏览器时返回 None。"""
        if not self._can_automate() or state.chat_sync_lock.locked():
            return None
        async with state.chat_sync_lock:
            if not self._can_automate():
                return None
            if hasattr(automation, "chat_page_status"):
                self.page_status = await automation.chat_page_status()
                self.state = self.page_status["state"]
                self.message = self.page_status["message"]
                return self.page_status["state"] == "ready"
            return await automation.heartbeat()

    async def _loop(self, automation, ws_manager) -> None:
        """独立后台任务同步来信，只读取当前页判断是否就绪。"""
        _heartbeat_count = 0
        _heartbeat_misses = 0
        _had_login = False
        _safety_warned = False
        try:
            await asyncio.sleep(3)  # 启动后简短等待，不主动导航或扫描
            print("[监控] 后台监控任务已启动")

            while True:
                try:
                    delay = max(1, int(get_setting("chat_monitor_poll_sec", "2")))
                    await asyncio.sleep(delay)

                    if not automation or not self._can_automate():
                        continue
                    page = getattr(automation, "page", None)
                    if page is not None and page.is_closed():
                        self.state = "closed"
                        self.message = "沟通标签页已关闭，请重新开始监控"
                        await ws_manager.broadcast({"type": "error", "message": self.message})
                        break

                    # 登录探测同样读取浏览器，必须持锁；重试等待期间释放锁。
                    alive = await self._heartbeat(automation)
                    if alive is False:
                        await asyncio.sleep(5)
                        alive = await self._heartbeat(automation)
                    if alive is None or not self._can_automate():
                        continue

                    if not alive:
                        if self.page_status and self.page_status["state"] != "login_required":
                            continue  # 加载、网络、验证状态保留原页等候，不误报登录过期。
                        if _had_login:
                            _heartbeat_misses += 1
                            if _heartbeat_misses >= 2:
                                await ws_manager.broadcast(
                                    {
                                        "type": "session_expired",
                                        "message": "BOSS直聘登录已过期，请在设置中点击「打开助手登录页」",
                                    }
                                )
                                # 同一次掉线只提示一次，继续等待手动登录。
                                _had_login = False
                        continue

                    _had_login = True
                    _heartbeat_misses = 0

                    # 只与手动沟通互斥，不等待搜索或投递。
                    if state.chat_sync_lock.locked():
                        continue
                    async with state.chat_sync_lock:
                        if not self._can_automate():
                            continue

                        _heartbeat_count += 1
                        # 每五轮额外读取一次就绪状态，不导航或模拟页面活动。
                        if _heartbeat_count % 5 == 0:
                            if not await automation.keep_alive():
                                continue
                            if not self._can_automate():
                                continue

                        result = await automation.run_chat_monitor_cycle()
                        safety_ok = await automation.check_page_safety() if self._can_automate() else True

                    if result.get("conversation_ids") or result.get("checked"):
                        self._record("monitor_cycle", automation, detail=f"checked={result.get('checked', 0)} new={result.get('new_messages', 0)}")

                    has_new = result.get("new_messages", 0) > 0 or result.get("new_conversations")
                    if has_new:
                        await ws_manager.broadcast({"type": "new_messages", "summary": result})
                    if result.get("conversation_ids") or result.get("actions"):
                        await ws_manager.broadcast({"type": "chat_updated", "summary": result})
                    if result.get("replies_sent", 0) > 0:
                        await ws_manager.broadcast({"type": "auto_reply_sent", "summary": result})
                    if result.get("wechat_exchanged"):
                        await ws_manager.broadcast({"type": "wechat_exchanged"})

                    if not safety_ok:
                        if hasattr(automation, "chat_page_status"):
                            self.page_status = await automation.chat_page_status()
                            self.state = self.page_status["state"]
                            self.message = self.page_status["message"]
                        else:
                            self.state = "waiting"
                            self.message = "页面暂不可操作，保留监控等待恢复；请检查浏览器提示"
                        if not _safety_warned:
                            await ws_manager.broadcast({"type": "safety_warning", "message": self.message})
                            self._record("monitor_waiting", automation)
                        _safety_warned = True
                        continue
                    _safety_warned = False

                except Exception as e:
                    self.state = "retrying"
                    self.message = f"沟通读取暂时失败（{type(e).__name__}），监控稍后重试"
                    self._record("monitor_retry", automation, detail=type(e).__name__)
                    await ws_manager.broadcast(
                        {
                            "type": "error",
                            "message": self.message,
                        }
                    )
                    await asyncio.sleep(5)

        except asyncio.CancelledError:
            if self.state != "stopped":
                self.state = "interrupted"
                self.message = "沟通监控被中断，请重新开始监控"
        finally:
            # 启动等待、心跳重试或扫描中取消时，也统一通知前端。
            self._record("monitor_stopped", automation)
            await ws_manager.broadcast({"type": "monitor_stopped", "reason": self.state, "message": self.message})


chat_monitor = ChatMonitor()
