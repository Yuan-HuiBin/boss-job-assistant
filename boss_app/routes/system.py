"""系统管理相关 API 路由。

包含浏览器启动/停止、重新登录、心跳保活、监控暂停/恢复、
健康检查、诊断、状态查询、空闲跳转日志、定时任务等接口。
"""

import asyncio
import os
import sys as _sys
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from ..core.websocket import ws_manager
from ..core.monitor import chat_monitor
from ..core.scheduler import auto_scheduler
from ..models.application import (
    get_today_application_count,
    get_today_pending_count,
)
from ..models.conversation import list_active_conversations
from ..models.settings import (
    get_setting,
    set_setting,
    get_daily_stats,
)
from ..core import state
from boss_app.services.automation import BossAutomation
from boss_app.services.scraper import SECURITY_CHECK_MESSAGES

router = APIRouter()
_browser_lifecycle_lock = asyncio.Lock()


def _browser_running():
    automation = state.automation
    if automation is None or automation.page is None:
        return False
    try:
        return not automation.page.is_closed()
    except Exception:
        return False


# ══════════════════════════════════════
#  系统状态
# ══════════════════════════════════════


@router.get("/api/status")
def get_status():
    browser_ok = _browser_running()
    return {
        "browser_running": browser_ok,
        "auto_reply_enabled": get_setting("auto_reply_enabled", "false") == "true",
        "monitor_running": chat_monitor.running,
        "monitor_paused": chat_monitor.paused,
        "monitor_message": chat_monitor.message,
        "monitor_state": chat_monitor.state,
        "today_applications": get_today_application_count(),
        "active_conversations": len(list_active_conversations()),
        "daily_stats": get_daily_stats(),
    }


@router.get("/api/doctor")
async def doctor():
    """诊断环境：Python版本、浏览器状态、登录态、AI配置等。"""
    try:
        _sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "interview"))
        from llm_client import _load_ai_config

        cfg = _load_ai_config()
        ai_key_ok = bool(cfg.get("api_key") and len(cfg["api_key"]) > 10)
    except Exception:
        ai_key_ok = False

    browser_ok = _browser_running()
    login_ok = False
    if browser_ok:
        try:
            login_ok = await asyncio.wait_for(state.automation.check_logged_in(), timeout=5)
        except Exception:
            pass
    checks = {
        "python": {"ok": True, "detail": _sys.version.split()[0]},
        "browser": {"ok": browser_ok, "detail": "运行中" if browser_ok else "未启动"},
        "boss_login": {"ok": login_ok, "detail": "已识别登录账号" if login_ok else "未确认登录，请在助手浏览器中检查"},
        "ai_key": {"ok": ai_key_ok, "detail": "已配置" if ai_key_ok else "未配置"},
        "today_applications": get_today_application_count(),
        "pending_jobs": get_today_pending_count(),
    }
    all_ok = all(v.get("ok", True) for v in checks.values() if isinstance(v, dict))
    return {"ok": all_ok, "checks": checks}


@router.get("/api/health")
def health():
    return {"status": "ok", "browser": _browser_running()}


# ══════════════════════════════════════
#  浏览器控制
# ══════════════════════════════════════


@router.post("/api/system/start")
async def start_automation():
    async with _browser_lifecycle_lock:
        return await _start_automation()


async def _start_automation(start_background=True, *, open_home=True):
    if _browser_running():
        return {"status": "already_started"}

    chat_monitor.stop()
    auto_scheduler.stop()
    if state.automation:
        async with state.browser_sync_lock:
            await state.automation.close()
            state.automation = None
    a = None
    try:
        a = BossAutomation(headless=False)
        await a.start(open_home=open_home)
        state.automation = a
    except Exception as e:
        import traceback
        detail = str(e) or type(e).__name__
        traceback.print_exc()
        print(f"[系统] 浏览器启动失败: {detail}")
        if a is not None:
            await a.close()
        state.automation = None
        return {"status": "error", "message": f"浏览器启动失败: {detail}"}

    if state.automation is None or state.automation.page is None:
        state.automation = None
        return {"status": "error", "message": "浏览器启动后页面为空，请重试"}

    if start_background:
        _start_background_tasks()
    await ws_manager.broadcast({"type": "system", "event": "started"})
    return {"status": "started"}


def _start_background_tasks():
    if get_setting("auto_schedule_enabled", "false") == "true":
        auto_scheduler.start(state.automation, ws_manager)


@router.post("/api/system/stop")
async def stop_automation():
    async with _browser_lifecycle_lock:
        return await _stop_automation()


async def _stop_automation():
    await chat_monitor.stop_and_wait()
    auto_scheduler.stop()
    async with state.browser_sync_lock, state.chat_sync_lock:
        if state.automation:
            try:
                await state.automation._save_state()  # 正常关闭时保存登录态
            except Exception:
                pass
            try:
                await state.automation.close()
            except Exception:
                pass
            state.automation = None
    await ws_manager.broadcast({"type": "system", "event": "stopped"})
    return {"status": "stopped"}


@router.post("/api/system/relogin")
async def relogin():
    """打开登录页并确认页面状态，后续扫码由客户端轮询。"""
    async with _browser_lifecycle_lock:
        await chat_monitor.stop_and_wait()
        auto_scheduler.stop()
        if not _browser_running():
            started = await _start_automation(start_background=False)
            if started["status"] == "error":
                return started
        try:
            async with state.browser_sync_lock:
                login_state = await state.automation.open_login_page()
        except Exception as exc:
            return {"status": "error", "message": f"登录页打开失败：{exc}"}
        _start_background_tasks()
        if login_state == "ready":
            await ws_manager.broadcast({"type": "system", "event": "relogin_ok"})
            return {"status": "ready", "message": "BOSS 账号已登录"}
        if login_state in SECURITY_CHECK_MESSAGES:
            return {"status": login_state, "message": SECURITY_CHECK_MESSAGES[login_state]}
        await ws_manager.broadcast({"type": "system", "event": "login_required"})
        return {"status": "awaiting_login", "message": "登录页已打开，请扫码或使用手机号登录"}


def _browser_target(target):
    automation = state.automation
    if target == "chat":
        automation = getattr(automation, "_chat_automation", None)
    lock = state.chat_sync_lock if target == "chat" else state.browser_sync_lock
    return automation, lock


@router.get("/api/system/session")
async def browser_session(target: Literal["main", "chat"] = "main"):
    automation, lock = _browser_target(target)
    if automation is None or automation.page is None or automation.page.is_closed():
        return {"browser_running": False, "logged_in": False, "state": "closed", "message": "浏览器未启动"}
    if lock.locked():
        return {"browser_running": True, "logged_in": None, "state": "busy", "message": "浏览器正在执行任务"}
    async with lock:
        try:
            if target == "chat":
                status = await asyncio.wait_for(automation.chat_page_status(), timeout=8)
                return {"browser_running": True, "logged_in": status["state"] == "ready", **status}
            return await asyncio.wait_for(automation.session_status(), timeout=8)
        except asyncio.TimeoutError:
            return {"browser_running": True, "logged_in": None, "state": "loading", "message": "页面仍在响应，请稍候"}
        except Exception:
            return {"browser_running": _browser_running(), "logged_in": None, "state": "page_error", "message": "页面暂时无法读取，请在助手浏览器中检查"}


@router.get("/api/system/browser-preview")
async def browser_preview(target: Literal["main", "chat"] = "main"):
    """本机控制台查看登录页面，不公开浏览器凭据。"""
    automation, lock = _browser_target(target)
    if automation is None or automation.page is None or automation.page.is_closed():
        raise HTTPException(status_code=503, detail="后台页面未启动，请先启动并登录或开始监控")
    if lock.locked():
        raise HTTPException(status_code=409, detail="浏览器正在执行任务")
    async with lock:
        content = await automation.page.screenshot(type="png", scale="css", timeout=8000)
    return Response(content=content, media_type="image/png", headers={"Cache-Control": "no-store"})


class BrowserInput(BaseModel):
    target: Literal["main", "chat"] = "main"
    action: Literal["click", "drag", "text", "key"]
    x: float = Field(default=0, ge=0, lt=1280)
    y: float = Field(default=0, ge=0, lt=800)
    end_x: float = Field(default=0, ge=0, lt=1280)
    end_y: float = Field(default=0, ge=0, lt=800)
    text: str = Field(default="", max_length=1000)
    key: Literal["Tab", "Enter", "Backspace"] = "Enter"


@router.post("/api/system/browser-input")
async def browser_input(command: BrowserInput):
    """转发本人在助手登录画面中的输入，不激活浏览器窗口。"""
    automation, lock = _browser_target(command.target)
    if automation is None or automation.page is None or automation.page.is_closed():
        raise HTTPException(status_code=503, detail="后台页面未启动，请先启动并登录或开始监控")
    if lock.locked():
        raise HTTPException(status_code=409, detail="浏览器正在执行任务")
    async with lock:
        page = automation.page
        if command.action == "click":
            await page.mouse.click(command.x, command.y)
        elif command.action == "drag":
            await page.mouse.move(command.x, command.y)
            await page.mouse.down()
            try:
                await page.mouse.move(command.end_x, command.end_y, steps=16)
            finally:
                await page.mouse.up()
        elif command.action == "text":
            await page.keyboard.insert_text(command.text)
        else:
            await page.keyboard.press(command.key)
    return {"status": "ok"}


@router.post("/api/system/heartbeat")
async def manual_heartbeat():
    """手动心跳保活。"""
    if not state.automation or state.automation.page is None:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    async with state.browser_sync_lock:
        alive = await state.automation.heartbeat()
    if not alive:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    return {"status": "ok", "alive": True}


@router.post("/api/system/navigate-chat")
async def navigate_to_chat_page():
    """后台准备 BOSS 直聘聊天页，不激活浏览器窗口。"""
    if not state.automation or state.automation.page is None:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    async with state.chat_sync_lock:
        await state.automation.get_chat_automation()
    return {"status": "ok", "message": "后台沟通页已准备，请查看页面状态"}


# ══════════════════════════════════════
#  监控控制
# ══════════════════════════════════════


@router.post("/api/monitor/pause")
async def pause_monitor():
    chat_monitor.pause()
    await ws_manager.broadcast({"type": "monitor_paused"})
    return {"status": "paused"}


@router.post("/api/monitor/start")
async def start_monitor():
    async with _browser_lifecycle_lock:
        if not _browser_running():
            raise HTTPException(status_code=503, detail="请先启动助手浏览器并登录")
        if chat_monitor.running:
            chat_monitor.resume()
            return {"status": "running", "message": "沟通监控运行中"}
        async with state.chat_sync_lock:
            try:
                chat = await state.automation.get_chat_automation()
            except Exception as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        chat_monitor.resume()
        chat_monitor.start(chat, ws_manager)
        await ws_manager.broadcast({"type": "monitor_started"})
        return {"status": "running", "message": "沟通监控已开始，等待聊天列表就绪；标签页保持打开"}


@router.post("/api/monitor/stop")
async def stop_monitor():
    async with _browser_lifecycle_lock:
        await chat_monitor.stop_and_wait()
        chat_monitor.paused = False
        return {"status": "stopped", "message": "沟通监控已停止"}


@router.post("/api/monitor/resume")
async def resume_monitor():
    return await start_monitor()


# ══════════════════════════════════════
#  用户行为日志
# ══════════════════════════════════════


class IdleRedirectLog(BaseModel):
    timestamp: str = ""
    from_url: str = ""
    idle_duration: str = ""


@router.post("/api/log/idle-redirect")
async def log_idle_redirect(req: IdleRedirectLog):
    """记录空闲超时跳转日志"""
    from datetime import datetime
    log_entry = {
        "event": "idle_redirect",
        "timestamp": req.timestamp or datetime.now().isoformat(),
        "from_url": req.from_url,
        "idle_duration": req.idle_duration,
    }
    print(f"[行为日志] 空闲跳转: {log_entry}")
    return {"status": "ok"}


# ══════════════════════════════════════
#  定时任务
# ══════════════════════════════════════


class SchedulerConfig(BaseModel):
    enabled: bool = False
    cron: str = "09:00,14:00"


@router.post("/api/scheduler/start")
async def start_scheduler(req: SchedulerConfig):
    """启用/配置定时任务。"""
    set_setting("auto_schedule_enabled", "true" if req.enabled else "false")
    if req.cron:
        set_setting("auto_schedule_cron", req.cron)
    if req.enabled and state.automation:
        auto_scheduler.start(state.automation, ws_manager)
    return {
        "status": "ok",
        "enabled": req.enabled,
        "cron": req.cron,
        "running": auto_scheduler.running,
    }


@router.post("/api/scheduler/stop")
async def stop_scheduler():
    """停用定时任务。"""
    set_setting("auto_schedule_enabled", "false")
    auto_scheduler.stop()
    return {"status": "ok", "running": False}


@router.get("/api/scheduler/status")
def scheduler_status():
    """返回定时任务状态。"""
    return {
        "enabled": get_setting("auto_schedule_enabled", "false") == "true",
        "running": auto_scheduler.running,
        "cron": get_setting("auto_schedule_cron", "09:00,14:00"),
        "next_run": auto_scheduler.next_run,
        "last_run": auto_scheduler.last_run,
        "last_result": auto_scheduler.last_result,
    }
