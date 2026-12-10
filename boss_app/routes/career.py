"""求职方向、投递模式、回复草稿与聊天动作。"""

import asyncio
import json
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from ..config import CITY_MAP, DEFAULT_DAILY_APPLY_LIMIT, MAX_DAILY_APPLY_LIMIT
from ..core import state
from ..models.settings import get_setting, get_daily_apply_limit, set_settings_bulk
from ..services.career import current_resume_text, recommend_roles, resume_hash

router = APIRouter(prefix="/api/career", tags=["智能求职"])


class ResumeTextRequest(BaseModel):
    text: str = Field(min_length=40, max_length=30000)


@router.put("/resume")
def save_resume_text(req: ResumeTextRequest):
    from ..core.database import create_resume, set_active_resume
    text = req.text.strip()
    if len(text) < 40:
        raise HTTPException(status_code=400, detail="简历正文至少40个字符")
    resume_id = create_resume("手动简历", text[:6000], text, "手动简历.txt")
    set_active_resume(resume_id)
    set_settings_bulk({"resume_summary": text[:6000], "resume_full_text": text, "resume_filename": "手动简历.txt"})
    return {"status": "ok", "resume_hash": resume_hash(text), "id": resume_id}


@router.post("/model/test")
def test_model_connection():
    from ..services.scorer import _load_ai_config, llm_call_with_config
    cfg = _load_ai_config()
    if not cfg.get("api_key") or not cfg.get("model"):
        raise HTTPException(status_code=400, detail="请先保存模型配置")
    try:
        content = llm_call_with_config(cfg, [{"role": "user", "content": '请返回JSON：{"ok":true}'}], "模型连通性测试，仅返回JSON。", 0.0)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty")
    except Exception as exc:
        raise HTTPException(status_code=502, detail="模型连接失败，请检查 API Key、Base URL、模型名及网络") from exc
    return {"status": "ok", "model": cfg["model"]}


class RecommendationRequest(BaseModel):
    resume_text: str = Field(default="", max_length=30000)
    preferences: str = Field(default="", max_length=4000)


class PreferencesRequest(BaseModel):
    preferences: str = Field(max_length=4000)


@router.put("/preferences")
def save_preferences(req: PreferencesRequest):
    preferences = req.preferences.strip()
    set_settings_bulk({"career_preferences": preferences})
    return {"status": "ok", "preferences": preferences}


class CareerPlan(BaseModel):
    keywords: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(min_length=1, max_length=30)
    city: str = "全国"
    preferences: str = Field(default="", max_length=4000)
    application_mode: Literal["review", "auto"] = "review"
    auto_reply: bool = False
    send_resume: bool = True
    exchange_wechat: bool = False
    exchange_phone: bool = False
    min_score: int = Field(default=70, ge=0, le=100)
    daily_limit: int = Field(default=DEFAULT_DAILY_APPLY_LIMIT, ge=1, le=MAX_DAILY_APPLY_LIMIT)
    boss_resume_name: str = Field(default="", max_length=200)
    resume_hash: str = ""

    @field_validator("keywords")
    @classmethod
    def normalize_keywords(cls, values):
        result = list(dict.fromkeys(v.strip() for v in values if v.strip()))
        if not result:
            raise ValueError("至少填写一个岗位关键词")
        if any("," in v or "，" in v or "\n" in v for v in result):
            raise ValueError("每个关键词应单独填写")
        return result

    @field_validator("city")
    @classmethod
    def valid_city(cls, value):
        value = value.strip() or "全国"
        if value != "全国" and value not in CITY_MAP:
            raise ValueError("请选择支持的城市")
        return value


@router.get("/plan")
def read_plan():
    text, filename = current_resume_text()
    try:
        recommendation = json.loads(get_setting("career_recommendation", "null"))
    except json.JSONDecodeError:
        recommendation = None
    return {
        "keywords": [v.strip() for v in get_setting("search_keywords").replace("，", ",").replace("\n", ",").split(",") if v.strip()],
        "city": get_setting("default_city", "全国"),
        "preferences": get_setting("career_preferences"),
        "application_mode": "auto" if get_setting("auto_apply_enabled", "false") == "true" else "review",
        "auto_reply": get_setting("auto_reply_enabled", "false") == "true",
        "send_resume": get_setting("auto_send_resume_enabled", "true") == "true",
        "exchange_wechat": get_setting("auto_exchange_wechat_enabled", "false") == "true",
        "exchange_phone": get_setting("auto_exchange_phone_enabled", "false") == "true",
        "min_score": int(get_setting("auto_apply_threshold", "70")),
        "daily_limit": get_daily_apply_limit(),
        "boss_resume_name": get_setting("boss_resume_name"),
        "has_resume": len(text.strip()) >= 40,
        "resume_name": filename,
        "resume_hash": resume_hash(text),
        "recommendation": recommendation,
        "recommendation_stale": bool(recommendation and recommendation.get("resume_hash") != resume_hash(text)),
        "cities": ["全国", *CITY_MAP],
    }


@router.post("/recommend")
def generate_recommendations(req: RecommendationRequest):
    saved, filename = current_resume_text()
    text = req.resume_text.strip() or saved
    try:
        result = recommend_roles(text, req.preferences)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        # 不把模型端的凭据/响应原文放进客户端错误。
        raise HTTPException(status_code=502, detail="模型分析失败，请检查配置；模型需返回含简历原文依据的JSON建议") from exc
    result["resume_name"] = "本次粘贴的简历" if req.resume_text.strip() else filename
    set_settings_bulk({"career_recommendation": json.dumps(result, ensure_ascii=False)})
    return result


@router.put("/plan")
def save_plan(req: CareerPlan):
    text, _ = current_resume_text()
    if req.resume_hash and req.resume_hash != resume_hash(text):
        raise HTTPException(status_code=409, detail="当前简历已变化，请重新分析，或手动修改并保存岗位关键词")
    if (req.auto_reply or req.application_mode == "auto") and len(text.strip()) < 40:
        raise HTTPException(status_code=400, detail="启用自动投递或自动回复前请先提供简历资料")
    flag = lambda value: "true" if value else "false"
    set_settings_bulk({
        "search_keywords": ",".join(req.keywords),
        "default_city": req.city,
        "career_preferences": req.preferences,
        "application_mode": req.application_mode,
        "auto_apply_enabled": flag(req.application_mode == "auto"),
        "auto_reply_enabled": flag(req.auto_reply),
        "auto_send_resume_enabled": flag(req.send_resume),
        "auto_exchange_wechat_enabled": flag(req.exchange_wechat),
        "auto_exchange_phone_enabled": flag(req.exchange_phone),
        "auto_apply_threshold": str(req.min_score),
        "daily_apply_limit": str(req.daily_limit),
        "boss_resume_name": req.boss_resume_name.strip(),
        "smart_greeting_enabled": "true",
    })
    return {"status": "ok", "plan": req.model_dump(), "message": "求职方案已保存；在岗位与投递页选择地区后点击「开始投递」"}


@router.post("/conversations/{conv_id}/draft")
async def reply_draft(conv_id: int):
    from ..models.conversation import get_conversation
    from ..models.message import get_recent_messages
    from ..models.application import get_application
    from ..services.replier import generate_reply

    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    recent = get_recent_messages(conv_id, 15)
    hr = next((m["content"] for m in recent if m["sender"] == "hr"), "")
    if not hr:
        raise HTTPException(status_code=400, detail="请先在聊天页同步招聘方的消息")
    app = get_application(conv["application_id"]) if conv.get("application_id") else {}
    text, _ = current_resume_text()
    reply, interest, emotion, stage = await asyncio.to_thread(
        generate_reply, conv_id, hr,
        {"title": conv.get("job_title"), "company": conv.get("hr_company"), "description": (app or {}).get("description", "")},
        get_setting("ai_reply_style", "professional"), text[:6000], "",
    )
    if not reply:
        raise HTTPException(status_code=502, detail="未生成有效回复，请检查模型配置")
    return {"reply": reply, "interest": interest, "emotion": emotion, "stage": stage}


class ConversationAction(BaseModel):
    action: Literal["resume", "wechat", "phone"]


@router.post("/conversations/{conv_id}/action")
async def conversation_action(conv_id: int, req: ConversationAction):
    from ..models.conversation import get_conversation
    from ..services.contact_actions import perform_action

    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    if not state.automation or not state.automation.page:
        raise HTTPException(status_code=503, detail="请先点击「启动助手」并在助手窗口登录")
    async with state.chat_sync_lock:
        chat = await state.automation.get_chat_automation()
        chat._chat_current = None
        opened = await chat.open_conversation_by_name(conv["hr_name"], conv.get("hr_company", ""))
        if not opened:
            raise HTTPException(status_code=409, detail="无法唯一定位该会话，请在 BOSS 页面手动确认招聘方")
        chat._chat_current = conv
        return await perform_action(conv_id, req.action, "manual", chat, conv["hr_name"])
