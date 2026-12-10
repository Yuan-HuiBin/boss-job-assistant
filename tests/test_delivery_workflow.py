"""简历投递流程验收：隔离数据库、模型和浏览器，不向真实招聘方发消息。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from boss_app.core import state
from boss_app.models.application import add_application, get_application, get_today_application_count
from boss_app.models.settings import set_settings_bulk
from boss_app.services import delivery

REAL_ASSESS_JOB = delivery.assess_job

RESUME = "有三年 Python 后端开发经验，使用 FastAPI 开发业务接口，维护 PostgreSQL 数据库和自动化脚本。" * 3
DESCRIPTION = "负责 Python 后端接口开发和数据库维护，熟悉 FastAPI 和 PostgreSQL，有实际业务系统开发经验。" * 3


def job(key, title="Python 后端工程师"):
    return {"title": title, "company": "流程测试公司", "city": "上海", "salary": "15-20K",
            "url": f"https://www.zhipin.com/job_detail/{key}.html"}


@pytest.fixture
def flow(test_db, monkeypatch):
    set_settings_bulk({"default_city": "成都", "search_keywords": "与简历无关的旧关键词",
                       "auto_apply_threshold": "70", "daily_apply_limit": "15"})
    monkeypatch.setattr(delivery, "current_resume_text", lambda: (RESUME, "测试简历"))
    monkeypatch.setattr("boss_app.services.scorer._load_ai_config", lambda: {"api_key": "fixture", "model": "fixture"})
    monkeypatch.setattr(delivery, "recommend_roles", lambda *_: {"roles": [{"keywords": ["Python", "后端开发"]}]})
    monkeypatch.setattr(delivery, "assess_job", lambda *_: {
        "suitable": True, "score": 90, "reason": "实际职责与简历经历一致",
        "resume_evidence": ["Python 后端开发经验"], "job_evidence": ["Python 后端接口开发"], "gaps": [],
    })
    monkeypatch.setattr(state, "browser_sync_lock", asyncio.Lock())
    monkeypatch.setattr(state, "search_request_lock", asyncio.Lock())
    monkeypatch.setattr(state, "background_tasks", [])
    monkeypatch.setattr("boss_app.routes.jobs._auto_apply_running", False)
    monitor = SimpleNamespace(paused=False)
    monitor.pause = lambda: setattr(monitor, "paused", True)
    monitor.resume = lambda: setattr(monitor, "paused", False)
    browser = SimpleNamespace(page=object(), is_logged_in_page=AsyncMock(return_value=True),
                              search=AsyncMock(return_value=[]), recommended_jobs=AsyncMock(return_value=[]),
                              fetch_detail=AsyncMock(return_value={"description": DESCRIPTION}),
                              apply_to_job=AsyncMock(return_value={"success": True, "greeting_sent": True, "message": "已发送问候"}))
    monkeypatch.setattr(state, "automation", browser)
    runner = delivery.ResumeDelivery()
    runner._delay = lambda: 0
    return runner, browser, monitor


def run_flow(runner, city="全国", *, source="direction"):
    async def scenario():
        await runner.start(city, source=source)
        await runner.task
        return runner.status()
    return asyncio.run(scenario())


def test_nationwide_ignores_saved_chengdu_and_processes_results_one_at_a_time(flow, monkeypatch):
    runner, browser, monitor = flow
    browser.search.return_value = [job("a"), job("b", "高级架构师"), job("a")]
    order = []

    async def detail(url):
        order.append(("detail", url))
        if "b.html" in url:
            assert len(runner.status()["results"]) == 1  # 第一条已投完才开始下一条
        return {"description": DESCRIPTION}

    def assess(resume, preferences, item):
        assert resume == RESUME
        order.append(("match", item["url"]))
        return {"suitable": "b.html" not in item["url"], "score": 90,
                "reason": "职责匹配" if "a.html" in item["url"] else "缺少架构管理经验"}

    async def apply(url, **kwargs):
        assert state.search_request_lock.locked() and state.browser_sync_lock.locked()
        assert kwargs["resume_checked"] is True
        order.append(("apply", url))
        return {"success": True, "greeting_sent": True, "message": "已确认发送"}

    browser.fetch_detail.side_effect = detail
    browser.apply_to_job.side_effect = apply
    monkeypatch.setattr(delivery, "assess_job", assess)
    result = run_flow(runner)
    assert result["stage"] == "done"
    assert (result["applied"], result["skipped"], result["processed"]) == (1, 1, 2)
    assert all(call.args[1] == "100010000" for call in browser.search.await_args_list)
    assert [step for step, _url in order] == ["detail", "match", "apply", "detail", "match"]
    assert get_today_application_count() == 1
    assert "缺少架构管理经验" in result["results"][1]["delivery_reason"]
    assert not monitor.paused and not state.search_request_lock.locked()


def test_chosen_city_is_passed_to_every_search(flow):
    runner, browser, _ = flow
    run_flow(runner, "上海")
    assert browser.search.await_args.args[1] == "101020100"


def test_boss_recommendation_uses_account_list_and_shared_matching(flow, monkeypatch):
    from boss_app.models.settings import get_setting
    runner, browser, _ = flow
    previous_job = job("previous", "此前已沟通岗位")
    previous = add_application(previous_job)
    from boss_app.models.application import update_application_status
    update_application_status(previous, "applied")
    browser.recommended_jobs.return_value = [previous_job, job("related"), job("unrelated", "硬件工程师"),
                                             {**job("related"), "url": job("related")["url"] + "?lid=tracking"}]
    monkeypatch.setattr(delivery, "recommend_roles", lambda *_: pytest.fail("推荐模式不生成方向"))
    checked = []

    def assess(resume, preferences, item):
        assert resume == RESUME and preferences == "不接受长期出差"
        checked.append(item["url"])
        return {"suitable": "unrelated" not in item["url"], "score": 90, "reason": "核心职责判断"}

    set_settings_bulk({"career_preferences": "不接受长期出差"})
    monkeypatch.setattr(delivery, "assess_job", assess)
    result = run_flow(runner, "上海", source="boss_recommend")
    assert result["stage"] == "done" and result["source"] == "boss_recommend"
    assert result["city"] == "" and result["keywords"] == []
    assert (result["processed"], result["applied"], result["skipped"]) == (3, 1, 2)
    browser.recommended_jobs.assert_awaited_once_with(max_pages=3)
    browser.search.assert_not_awaited()
    assert len(checked) == 2 and browser.fetch_detail.await_count == 2
    browser.apply_to_job.assert_awaited_once()
    assert get_setting("default_city") == "成都" and get_setting("delivery_source") == "boss_recommend"
    assert not state.search_request_lock.locked()


@pytest.mark.parametrize("condition", ["missing", "threshold", "limit", "failure", "stop", "page-error"])
def test_recommended_jobs_respect_existing_delivery_controls(flow, monkeypatch, condition):
    runner, browser, _ = flow
    browser.recommended_jobs.return_value = [job("first"), job("second", "Python 数据接口开发")]
    if condition == "missing":
        browser.fetch_detail.return_value = {"description": ""}
        monkeypatch.setattr(delivery, "assess_job", lambda *_: pytest.fail("缺详情不能评分"))
    elif condition == "threshold":
        set_settings_bulk({"auto_apply_threshold": "95"})
    elif condition == "limit":
        set_settings_bulk({"daily_apply_limit": "1"})
    elif condition == "failure":
        browser.apply_to_job.return_value = {"success": False, "message": "发送未确认"}
    elif condition == "stop":
        async def detail(_url):
            runner.stop()
            return {"description": DESCRIPTION}
        browser.fetch_detail.side_effect = detail
    elif condition == "page-error":
        browser.recommended_jobs.side_effect = delivery.BrowserSessionError("BOSS 推荐入口未选中")
    result = run_flow(runner, source="boss_recommend")
    browser.search.assert_not_awaited()
    assert not state.search_request_lock.locked()
    if condition in {"missing", "threshold"}:
        assert result["skipped"] == 2 and result["applied"] == 0
        browser.apply_to_job.assert_not_awaited()
    elif condition == "limit":
        assert result["applied"] == 1 and "上限" in result["message"]
        browser.apply_to_job.assert_awaited_once()
    elif condition == "failure":
        assert result["stage"] == "error" and result["failed"] == 1
        browser.fetch_detail.assert_awaited_once()
    elif condition == "stop":
        assert result["stage"] == "stopped"
        browser.fetch_detail.assert_awaited_once()
        browser.apply_to_job.assert_not_awaited()
    else:
        assert result["stage"] == "error" and "推荐入口未选中" in result["message"]
        browser.fetch_detail.assert_not_awaited()


def test_missing_detail_never_reaches_model_or_apply(flow, monkeypatch):
    runner, browser, _ = flow
    browser.search.return_value = [job("missing")]
    browser.fetch_detail.return_value = {"description": ""}
    monkeypatch.setattr(delivery, "assess_job", lambda *_: pytest.fail("缺详情不能评分"))
    result = run_flow(runner)
    assert result["skipped"] == 1
    browser.apply_to_job.assert_not_awaited()


def test_unconfirmed_send_stops_batch_and_is_not_counted_as_applied(flow):
    runner, browser, _ = flow
    browser.search.return_value = [job("a"), job("b")]
    browser.apply_to_job.return_value = {"success": False, "unconfirmed": True, "message": "发送未确认"}
    result = run_flow(runner)
    assert result["stage"] == "error" and result["failed"] == 1 and result["applied"] == 0
    browser.apply_to_job.assert_awaited_once()
    assert get_today_application_count() == 0


def test_safety_failure_reason_is_saved_and_stops_next_job(flow):
    runner, browser, _ = flow
    browser.search.return_value = [job("safety"), job("next")]
    reason = "BOSS 页面提示操作过于频繁，请稍后再试"
    browser.apply_to_job.return_value = {"success": False, "message": reason}
    result = run_flow(runner)
    assert result["stage"] == "error" and result["failed"] == 1
    assert result["results"][0]["delivery_reason"] == reason
    saved = get_application(result["results"][0]["id"])
    assert saved["status"] == "failed" and saved["greeting_sent_at"] is None
    assert json.loads(saved["score_detail"])["delivery"]["reason"] == reason
    browser.apply_to_job.assert_awaited_once()
    browser.fetch_detail.assert_awaited_once()


def test_exception_during_send_stops_batch_for_manual_review(flow):
    runner, browser, _ = flow
    browser.search.return_value = [job("a"), job("b")]
    browser.apply_to_job.side_effect = TimeoutError()
    result = run_flow(runner)
    assert result["stage"] == "error" and result["failed"] == 1
    assert result["processed"] == 1
    browser.apply_to_job.assert_awaited_once()


def test_stop_after_detail_does_not_send_or_open_next_job(flow):
    runner, browser, monitor = flow
    browser.search.return_value = [job("a"), job("b")]

    async def detail(_url):
        runner.stop()
        return {"description": DESCRIPTION}

    browser.fetch_detail.side_effect = detail
    result = run_flow(runner)
    assert result["stage"] == "stopped"
    browser.fetch_detail.assert_awaited_once()
    browser.apply_to_job.assert_not_awaited()
    assert not monitor.paused and not state.search_request_lock.locked()


def test_resume_change_during_analysis_stops_before_send(flow, monkeypatch):
    runner, browser, _ = flow
    browser.search.return_value = [job("a")]
    async def detail(_url):
        monkeypatch.setattr(delivery, "current_resume_text", lambda: (RESUME + "新内容", "新简历"))
        return {"description": DESCRIPTION}
    browser.fetch_detail.side_effect = detail
    result = run_flow(runner)
    assert result["stage"] == "error" and "简历已更新" in result["message"]
    browser.apply_to_job.assert_not_awaited()


def test_daily_limit_stops_before_next_job(flow):
    runner, browser, _ = flow
    runner._delay = lambda: 30
    set_settings_bulk({"daily_apply_limit": "1"})
    browser.search.return_value = [job("a"), job("b")]
    result = run_flow(runner)
    assert result["applied"] == 1 and "上限" in result["message"]
    browser.apply_to_job.assert_awaited_once()


@pytest.mark.parametrize("limit,prior_count", [(50, 15), (50, 30), (100, 99)])
def test_raising_saved_daily_limit_resumes_delivery_and_stops_at_new_limit(flow, monkeypatch, limit, prior_count):
    runner, browser, _ = flow
    monkeypatch.setattr(delivery, "get_today_application_count", lambda: prior_count + runner.info["applied"])
    set_settings_bulk({"daily_apply_limit": str(prior_count)})

    async def blocked():
        with pytest.raises(ValueError, match="上限"):
            await runner.start("全国")

    asyncio.run(blocked())
    assert not state.search_request_lock.locked()
    browser.search.assert_not_awaited()
    set_settings_bulk({"daily_apply_limit": str(limit)})
    browser.search.return_value = [job("raised-first"), job("raised-second", "Python 数据接口开发")]
    result = run_flow(runner)
    assert result["stage"] == "done"
    assert result["applied"] == min(2, limit - prior_count)
    assert browser.apply_to_job.await_count == result["applied"]


@pytest.mark.parametrize("initial_limit,new_limit,expected", [(1, 2, 2), (2, 1, 1)])
def test_saved_limit_changes_apply_before_next_job(flow, initial_limit, new_limit, expected):
    runner, browser, _ = flow
    set_settings_bulk({"daily_apply_limit": str(initial_limit)})
    browser.search.return_value = [job("live-first"), job("live-second", "Python 数据接口开发")]

    async def apply(*_args, **_kwargs):
        set_settings_bulk({"daily_apply_limit": str(new_limit)})
        return {"success": True, "greeting_sent": True, "message": "离线模拟发送确认"}

    browser.apply_to_job.side_effect = apply
    result = run_flow(runner)
    assert result["stage"] == "done"
    assert result["applied"] == expected
    assert browser.apply_to_job.await_count == expected


def test_delivery_interval_is_random_15_to_30_seconds(monkeypatch):
    calls = []
    monkeypatch.setattr(delivery.random, "uniform", lambda low, high: calls.append((low, high)) or 23.5)
    assert delivery.ResumeDelivery()._delay() == 23.5
    assert calls == [(15, 30)]


def test_wait_reports_remaining_time_and_stop_interrupts_it(flow, monkeypatch):
    runner, browser, _ = flow
    clock = [100.0]
    monkeypatch.setattr(delivery, "monotonic", lambda: clock[0])
    runner._next_job_at = 123.5

    async def scenario():
        runner.task = asyncio.create_task(runner._wait_before_next_job(browser, RESUME))
        await asyncio.sleep(0)
        status = runner.status()
        assert status["stage"] == "waiting" and status["wait_remaining_seconds"] == 24
        assert not state.browser_sync_lock.locked()
        clock[0] += 10
        assert runner.status()["wait_remaining_seconds"] == 14
        assert runner.status()["stage_elapsed_seconds"] == 10
        runner.stop()
        assert await asyncio.wait_for(runner.task, 1) is False
        assert runner.status()["wait_remaining_seconds"] == 0

    asyncio.run(scenario())


def test_final_job_finishes_without_cooldown(flow, monkeypatch):
    runner, browser, _ = flow
    browser.search.return_value = [job("only")]
    runner._delay = lambda: 30
    stages = []
    original = runner._set_stage

    def record_stage(stage, message):
        stages.append(stage)
        original(stage, message)

    monkeypatch.setattr(runner, "_set_stage", record_stage)

    async def scenario():
        await runner.start("全国")
        await asyncio.wait_for(runner.task, 2)
        assert runner.status()["applied"] == 1
        assert runner.status()["wait_remaining_seconds"] == 0
        assert "waiting" not in stages

    asyncio.run(scenario())


def test_search_time_counts_toward_interval(flow, monkeypatch):
    runner, browser, _ = flow
    clock = [100.0]
    monkeypatch.setattr(delivery, "monotonic", lambda: clock[0])
    runner._delay = lambda: 30

    async def search(keyword, *_args, **_kwargs):
        if keyword == "Python":
            return [job("first")]
        clock[0] += 40
        return [job("second", "Python 数据接口工程师")]

    browser.search.side_effect = search

    async def scenario():
        await runner.start("全国")
        await asyncio.wait_for(runner.task, 2)
        assert runner.status()["applied"] == 2

    asyncio.run(scenario())


def test_previous_applications_are_skipped_and_manual_pause_is_preserved(flow):
    runner, browser, monitor = flow
    aid = add_application(job("a"))
    from boss_app.models.application import update_application_status
    update_application_status(aid, "applied")
    browser.search.return_value = [job("a")]
    monitor.paused = True
    result = run_flow(runner)
    assert result["skipped"] == 1 and result["applied"] == 0
    browser.fetch_detail.assert_not_awaited()
    browser.apply_to_job.assert_not_awaited()
    assert monitor.paused
    assert get_application(aid)["status"] == "applied"


def test_start_rejects_duplicate_task_and_releases_lock_when_login_fails(flow):
    runner, browser, _ = flow
    async def scenario():
        browser.is_logged_in_page.return_value = False
        with pytest.raises(ValueError, match="登录"):
            await runner.start("全国")
        assert not state.search_request_lock.locked()
        browser.is_logged_in_page.return_value = True
        await runner.start("全国")
        with pytest.raises(ValueError, match="已有"):
            await runner.start("上海")
        runner.stop()
        await runner.task
    asyncio.run(scenario())


@pytest.mark.parametrize("evidence,allowed", [("Python 后端开发经验", True), ("十年 Java 团队管理经验", False)])
def test_matching_requires_verifiable_quotes_from_resume_and_job(flow, monkeypatch, evidence, allowed):
    payload = {"suitable": True, "score": 92, "reason": "职责匹配", "resume_evidence": [evidence],
               "job_evidence": ["Python 后端接口开发"], "gaps": []}
    monkeypatch.setattr("boss_app.services.scorer.llm_call_with_config", lambda *_: json.dumps(payload))
    if allowed:
        assert REAL_ASSESS_JOB(RESUME, "", {"description": DESCRIPTION})["suitable"]
    else:
        with pytest.raises(ValueError, match="原文依据"):
            REAL_ASSESS_JOB(RESUME, "", {"description": DESCRIPTION})


def test_screening_risks_and_unknowns_do_not_veto_supported_core_work(flow, monkeypatch):
    runner, browser, _ = flow
    browser.search.return_value = [job("transferable")]
    payload = {"suitable": True, "score": 86, "reason": "主要后端工作有实际项目支撑",
               "resume_evidence": ["Python 后端开发经验"], "job_evidence": ["Python 后端接口开发"],
               "gaps": ["需熟悉另一部署工具"], "screening_risks": ["本科要求可能影响招聘方筛选"],
               "uncertainties": ["出差意愿尚未说明"]}
    monkeypatch.setattr("boss_app.services.scorer.llm_call_with_config", lambda *_: json.dumps(payload))
    monkeypatch.setattr(delivery, "assess_job", REAL_ASSESS_JOB)
    result = run_flow(runner)
    assert result["applied"] == 1
    detail = json.loads(get_application(result["results"][0]["id"])["score_detail"])
    assert detail["screening_risks"] == payload["screening_risks"]
    assert detail["uncertainties"] == payload["uncertainties"]
    assert detail["policy_version"] == delivery.MATCH_POLICY_VERSION


@pytest.mark.parametrize("suitable,score,reason", [
    (True, 78, "低于当前自动投递门槛 80"),
    (False, 90, "核心职责或明确条件不匹配"),
])
def test_skip_reason_distinguishes_threshold_from_role_mismatch(flow, monkeypatch, suitable, score, reason):
    runner, browser, _ = flow
    set_settings_bulk({"auto_apply_threshold": "80"})
    browser.search.return_value = [job("decision")]
    monkeypatch.setattr(delivery, "assess_job", lambda *_: {"suitable": suitable, "score": score, "reason": "具体判断"})
    result = run_flow(runner)
    assert result["skipped"] == 1 and result["applied"] == 0
    assert reason in result["results"][0]["delivery_reason"]
    browser.apply_to_job.assert_not_awaited()
