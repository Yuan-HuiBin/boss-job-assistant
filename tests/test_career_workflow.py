"""离线验证真实简历约束、模式切换、聊天动作防重，不连接招聘平台。"""
import asyncio
import io
import json
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest

RESUME = "我有五年电商运营经验，负责商品上架、活动策划、用户增长和数据分析。熟练使用Excel和SQL，曾独立负责店铺运营及跨部门协作。希望继续从事电商或用户运营工作。"


@pytest.fixture
def client(test_db):
    from fastapi.testclient import TestClient
    from boss_app.main import app, API_TOKEN
    from boss_app.models.settings import init_default_settings
    init_default_settings()
    with TestClient(app, headers={"Authorization": "Bearer " + API_TOKEN}) as instance:
        yield instance


def fake_recommendation():
    return {
        "profile_summary": "具有电商与数据分析经验。",
        "roles": [{"title": "电商运营", "score": 86, "keywords": ["电商运营"],
                   "reason": "有相关职责与经验", "evidence": ["五年电商运营经验"], "gaps": []}],
        "questions": ["期望工作城市？"],
    }


def patch_model(monkeypatch, value):
    from boss_app.services import scorer
    monkeypatch.setattr(scorer, "_load_ai_config", lambda: {"api_key": "local-test-key", "model": "test-model", "base_url": "http://localhost"})
    monkeypatch.setattr(scorer, "llm_call_with_config", lambda *args, **kwargs: json.dumps(value, ensure_ascii=False))


def test_recommendation_uses_actual_resume(monkeypatch):
    from boss_app.services.career import recommend_roles
    patch_model(monkeypatch, fake_recommendation())
    result = recommend_roles(RESUME, "希望在杭州")
    assert result["roles"][0]["title"] == "电商运营"
    assert result["roles"][0]["evidence"] == ["五年电商运营经验"]
    assert len(result["resume_hash"]) == 64


def test_fabricated_evidence_is_rejected(monkeypatch):
    from boss_app.services.career import recommend_roles
    value = fake_recommendation()
    value["roles"][0]["evidence"] = ["博士学历，十年医疗器械研发经验"]
    patch_model(monkeypatch, value)
    with pytest.raises(RuntimeError, match="依据"):
        recommend_roles(RESUME)


def test_invalid_model_score_is_rejected(monkeypatch):
    from boss_app.services.career import recommend_roles
    value = fake_recommendation()
    value["roles"][0]["score"] = 1000
    patch_model(monkeypatch, value)
    with pytest.raises(RuntimeError):
        recommend_roles(RESUME)


def test_short_resume_has_no_model_call():
    from boss_app.services.career import recommend_roles
    with pytest.raises(ValueError, match="简历"):
        recommend_roles("电商")


def test_plan_persists_independent_modes(client):
    from boss_app.models.settings import get_setting
    client.put('/api/career/resume', json={"text": RESUME})
    plan = {"keywords": ["电商运营", "电商运营", "用户运营"], "city": "杭州",
            "application_mode": "auto", "send_resume": True, "exchange_wechat": True,
            "exchange_phone": False, "auto_reply": False, "min_score": 78, "daily_limit": 8}
    response = client.put('/api/career/plan', json=plan)
    assert response.status_code == 200
    assert get_setting("auto_apply_enabled") == "true"
    assert get_setting("auto_reply_enabled") == "false"
    assert get_setting("auto_send_resume_enabled") == "true"
    assert get_setting("auto_exchange_wechat_enabled") == "true"
    assert get_setting("auto_exchange_phone_enabled") == "false"
    assert get_setting("search_keywords") == "电商运营,用户运营"
    assert client.get('/api/career/plan').json()["application_mode"] == "auto"
    plan["application_mode"] = "review"
    assert client.put('/api/career/plan', json=plan).status_code == 200
    assert get_setting("auto_apply_enabled") == "false"


@pytest.mark.parametrize("limit", [50, 100])
def test_plan_supports_raised_daily_limit(client, limit):
    response = client.put('/api/career/plan', json={"keywords": ["Python"], "daily_limit": limit})
    assert response.status_code == 200
    assert client.get('/api/career/plan').json()["daily_limit"] == limit


def test_plan_defaults_to_100(client):
    assert client.get('/api/career/plan').json()["daily_limit"] == 100
    response = client.put('/api/career/plan', json={"keywords": ["Python"]})
    assert response.status_code == 200
    assert response.json()["plan"]["daily_limit"] == 100


def test_preferences_only_save_preserves_other_settings(client):
    from boss_app.models.settings import get_all_settings, get_setting, set_settings_bulk
    set_settings_bulk({"default_city": "杭州", "search_keywords": "Python,AI", "auto_apply_enabled": "true",
                       "auto_apply_threshold": "80", "daily_apply_limit": "12", "auto_reply_enabled": "true",
                       "auto_send_resume_enabled": "true", "auto_exchange_wechat_enabled": "true",
                       "boss_resume_name": "我的简历.pdf"})
    before = get_all_settings()
    result = client.put('/api/career/preferences', json={"preferences": "  不接受长期出差  "})
    assert result.status_code == 200
    assert result.json()["preferences"] == "不接受长期出差"
    assert get_all_settings() == {**before, "career_preferences": "不接受长期出差"}
    assert client.get('/api/career/plan').json()["preferences"] == "不接受长期出差"
    assert client.put('/api/career/preferences', json={"preferences": "x" * 4001}).status_code == 422
    assert get_setting("career_preferences") == "不接受长期出差"
    assert client.put('/api/career/preferences', json={"preferences": ""}).status_code == 200
    assert get_setting("career_preferences") == ""


def test_auto_reply_requires_resume(client):
    assert client.put('/api/career/plan', json={"keywords": ["电商运营"], "auto_reply": True}).status_code == 400
    assert client.put('/api/career/plan', json={"keywords": ["电商运营"], "application_mode": "auto"}).status_code == 400


def test_recommendation_does_not_start_sending(client, monkeypatch):
    from boss_app.models.settings import get_setting
    patch_model(monkeypatch, fake_recommendation())
    assert client.put('/api/career/resume', json={"text": RESUME}).status_code == 200
    response = client.post('/api/career/recommend', json={"preferences": "杭州"})
    assert response.status_code == 200
    assert get_setting('auto_apply_enabled') == 'false'
    assert get_setting('auto_reply_enabled') == 'false'
    data = client.get('/api/career/plan').json()
    assert not data['recommendation_stale']
    old_hash = data['recommendation']['resume_hash']
    client.put('/api/career/resume', json={"text": RESUME + "另外负责社群管理。"})
    assert client.get('/api/career/plan').json()['recommendation_stale']
    assert client.put('/api/career/plan', json={"keywords": ["电商运营"], "resume_hash": old_hash}).status_code == 409


def test_empty_keywords_and_bad_city_rejected(client):
    assert client.put('/api/career/plan', json={"keywords": [" "]}).status_code == 422
    assert client.put('/api/career/plan', json={"keywords": ["运营"], "city": "不存在的城市"}).status_code == 422


def test_api_is_authenticated(client):
    assert client.get('/api/career/plan', headers={"Authorization": "Bearer bad"}).status_code == 401


def test_docx_and_nontechnical_resume():
    from boss_app.services.resume_parser import parse_resume_file
    stream = io.BytesIO()
    with ZipFile(stream, 'w') as archive:
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>' + RESUME + '</w:t></w:r></w:p></w:body></w:document>')
    parsed = parse_resume_file(stream.getvalue(), '电商简历.docx')
    assert RESUME in parsed['full_text']
    assert len(parsed['summary']) >= 40


def test_contact_action_not_duplicated(test_db):
    from boss_app.services.contact_actions import perform_action
    automation = AsyncMock()
    automation.send_resume.return_value = True
    async def scenario():
        first = await perform_action(123, 'resume', '请发简历', automation)
        second = await perform_action(123, 'resume', '请再发简历', automation)
        assert first['status'] == 'request_sent'
        assert second['duplicate']
        automation.send_resume.assert_awaited_once()
    asyncio.run(scenario())


def test_uncertain_action_is_not_retried(test_db):
    from boss_app.services.contact_actions import perform_action
    automation = AsyncMock()
    automation.send_wechat.return_value = False
    async def scenario():
        first = await perform_action(124, 'wechat', '加微信', automation)
        second = await perform_action(124, 'wechat', '再加微信', automation)
        assert first['status'] == 'unconfirmed'
        assert second['duplicate']
        automation.send_wechat.assert_awaited_once()
    asyncio.run(scenario())


def test_scoring_is_not_fixed_to_ai_jobs(monkeypatch):
    from boss_app.services import scorer
    captured = []
    def fake_call(cfg, messages, *args):
        captured.append(messages[0]['content'])
        return '{"cv_score":88,"quality_score":70}'
    monkeypatch.setattr(scorer, 'llm_call_with_config', fake_call)
    result = scorer.score_job_combined('电商运营', '示例公司', '电商运营五年以上', '15-20K', '陈女士', RESUME, {'api_key':'local-test-key'})
    assert result['cv_score'] == 88
    assert 'Python/RAG/LLM/Agent/FastAPI' not in captured[0]
    assert '五年电商运营经验' in captured[0]
    without = scorer.score_job_combined('电商运营', '示例公司', '', '15K', '陈女士', '', {'api_key':'local-test-key'})
    assert without['cv_score'] is None


def test_greeting_does_not_invent_fresh_graduate(test_db):
    from boss_app.services.replier import generate_smart_greeting
    result = generate_smart_greeting('电商运营实习', '示例公司', resume_summary=RESUME)
    assert '应届毕业生' not in result
    assert '在学校期间' not in result


def test_negative_contact_requests_are_not_executed():
    from boss_app.services.contact_actions import detect_requested_actions
    assert detect_requested_actions('不用发简历，也不要加微信，先别留电话') == set()
    assert detect_requested_actions('简历不用发，可以加微信') == {'wechat'}
    assert detect_requested_actions('请发一下你的简历，并留个电话') == {'resume', 'phone'}


def test_empty_auto_apply_batch_does_not_leave_running_flag(test_db, monkeypatch):
    from boss_app.routes import jobs
    monkeypatch.setattr(jobs, '_auto_apply_running', False)
    monkeypatch.setattr(jobs, 'get_auto_apply_candidates', lambda *args: [])
    async def scenario():
        assert await jobs._execute_auto_apply() == 0
        assert jobs._auto_apply_running is False
        assert await jobs._execute_auto_apply() == 0
    asyncio.run(scenario())
