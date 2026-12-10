"""聊天 Agent — 包装 monitor + replier 的聊天监控和自动回复。"""

import asyncio
from .base import BaseAgent, AgentMessage
from ..models.settings import get_setting


def _get_resume_summary() -> str:
    from ..services.career import current_resume_text
    from boss_app.models.settings import get_setting
    text, _ = current_resume_text()
    preferences = get_setting("career_preferences", "")
    prefix = f"本人明确偏好（不是已有经历）：{preferences}\n\n" if preferences else ""
    return prefix + text[:6000]


class ChatAgent(BaseAgent):
    name = "chat"

    async def handle(self, msg: AgentMessage) -> None:
        action = msg.payload.get("action")
        if action in {"start_monitor", "stop_monitor"}:
            from ..routes.system import start_monitor, stop_monitor
            await (start_monitor() if action == "start_monitor" else stop_monitor())
        elif action == "reply":
            await self._handle_reply(msg)
        elif action == "scan_unread":
            await self._handle_scan(msg)

    async def _handle_reply(self, msg: AgentMessage) -> None:
        from ..services.replier import generate_reply
        conversation_id = msg.payload.get("conversation_id")
        hr_message = msg.payload.get("hr_message", "")
        job_info = msg.payload.get("job_info", {})
        wechat_id = msg.payload.get("wechat_id", "")

        loop = asyncio.get_event_loop()
        agent_cfg = self.get_llm_config()
        reply, interest, emotion, stage = await loop.run_in_executor(
            None, lambda: generate_reply(
                conversation_id, hr_message, job_info,
                resume_summary=_get_resume_summary(),
                wechat_id=wechat_id, cfg=agent_cfg,
            )
        )
        await self.send(msg.source, "result", {
            "reply": reply, "interest": interest,
            "emotion": emotion, "stage": stage,
            "correlation_id": msg.correlation_id,
        }, correlation_id=msg.correlation_id)

    async def _handle_scan(self, msg: AgentMessage) -> None:
        # 所有入口共用同一任务，未点击开始监控时不操作页面。
        from ..core.monitor import chat_monitor
        await self.send(msg.source, "result", {
            "monitor_running": chat_monitor.running,
            "correlation_id": msg.correlation_id,
        }, correlation_id=msg.correlation_id)
