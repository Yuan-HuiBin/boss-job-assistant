"""岗位关联的歧义、旧会话回填和消息不变时的元数据更新。"""

import asyncio
from unittest.mock import AsyncMock
from types import SimpleNamespace

from boss_app.core.database import get_db
from boss_app.models.application import add_application
from boss_app.models.conversation import get_conversation, get_or_create_conversation, update_conversation_job, list_active_conversations
from boss_app.models.message import add_message, get_messages
from boss_app.models.settings import set_setting
from boss_app.services.chat_sync import run_cycle
from test_chat_incoming import browser_for


def test_existing_empty_conversation_is_enriched_and_reused(test_db):
    conv_id = get_or_create_conversation(None, "陈女士", "", "")
    add_message(conv_id, "hr", "可以了解一下岗位")
    app_id = add_application({"title": "智能办公助理", "company": "示例科技有限公司", "city": "沈阳",
                              "salary": "5-10K", "url": "https://www.zhipin.com/job_detail/assistant.html"})
    assert get_or_create_conversation(None, "陈女士", "示例科技...", "智能办公助理") == conv_id
    conv = get_conversation(conv_id)
    assert conv["application_id"] == app_id and conv["hr_company"] == "示例科技有限公司"
    assert conv["job_title"] == "智能办公助理" and conv["salary"] == "5-10K" and conv["city"] == "沈阳"
    assert get_or_create_conversation(None, "陈女士", "示例科技...", "") == conv_id
    assert len(list_active_conversations(incoming_only=True)) == 1


def test_ambiguous_company_title_does_not_choose_arbitrary_job(test_db):
    for city in ("沈阳", "上海"):
        add_application({"title": "智能办公助理", "company": "示例科技", "city": city,
                         "url": f"https://www.zhipin.com/job_detail/{city}.html"})
    conv_id = get_or_create_conversation(None, "陈女士", "示例科技", "智能办公助理")
    conv = update_conversation_job(conv_id, hr_company="示例科技", job_title="智能办公助理")
    assert conv["application_id"] is None
    assert conv["job_title"] == "智能办公助理"
    conv = update_conversation_job(conv_id, city="沈阳")
    assert conv["application_id"] is not None and conv["city"] == "沈阳"


def test_job_url_links_despite_wrong_old_recruiter_name_and_ignores_tracking(test_db):
    app_id = add_application({"title": "智能办公助理", "company": "示例科技", "hr_name": "错误旧名称",
                              "url": "https://www.zhipin.com/job_detail/one.html?lid=old"})
    conv_id = get_or_create_conversation(None, "陈女士", "", "")
    conv = update_conversation_job(conv_id, job_url="https://www.zhipin.com/job_detail/one.html?ka=chat")
    assert conv["application_id"] == app_id and conv["job_title"] == "智能办公助理"
    assert conv["hr_name"] == "陈女士"


def test_new_position_clears_previous_job_association_and_salary(test_db):
    app_id = add_application({"title": "开发工程师", "company": "示例科技", "salary": "20-30K",
                              "url": "https://www.zhipin.com/job_detail/old.html"})
    conv_id = get_or_create_conversation(app_id, "陈女士", "示例科技", "开发工程师")
    conv = update_conversation_job(conv_id, job_title="智能办公助理", salary="5-10K")
    assert conv["application_id"] is None and conv["job_url"] == "" and conv["city"] == ""
    assert conv["salary"] == "5-10K" and conv["job_title"] == "智能办公助理"


def test_linked_application_fills_legacy_display_fields(test_db):
    app_id = add_application({"title": "智能办公助理", "company": "示例科技", "city": "沈阳",
                              "url": "https://www.zhipin.com/job_detail/join.html"})
    conv_id = get_or_create_conversation(app_id, "陈女士", "", "")
    get_db().execute("UPDATE conversations SET hr_company='',job_title='' WHERE id=?", (conv_id,))
    get_db().commit()
    assert get_conversation(conv_id)["job_title"] == "智能办公助理"
    assert list_active_conversations()[0]["hr_company"] == "示例科技"


def test_read_old_conversation_backfills_job_without_replaying_contact_action(test_db):
    async def scenario():
        conv_id = get_or_create_conversation(None, "陈女士", "", "")
        add_message(conv_id, "hr", "请发一下简历")
        set_setting("auto_send_resume_enabled", "true")
        browser = browser_for([{"sender": "hr", "content": "请发一下简历"}])
        browser.poll_conversation_list.return_value = [{"hr_name": "陈女士", "company": "", "has_unread": False, "is_active": True}]
        browser.read_current_chat_info = AsyncMock(return_value={"hr_name": "陈女士", "company": "示例科技",
                                                                  "job_title": "智能办公助理", "salary": "5-10K", "city": "沈阳"})
        result = await run_cycle(browser)
        assert result["conversation_ids"] == [conv_id] and not result["actions"]
        assert get_conversation(conv_id)["job_title"] == "智能办公助理"
        browser.send_resume.assert_not_awaited()
        browser.navigate_to_chat.assert_not_awaited()
        # 相同正文下再次变化的岗位元数据仍能更新。
        browser.read_current_chat_info.return_value["salary"] = "6-12K"
        assert (await run_cycle(browser))["conversation_ids"] == [conv_id]
        assert get_conversation(conv_id)["salary"] == "6-12K"
    asyncio.run(scenario())


def test_other_recruiter_header_does_not_fill_this_conversation(test_db):
    async def scenario():
        browser = browser_for([{"sender": "hr", "content": "您好"}])
        browser.read_current_chat_info = AsyncMock(return_value={"hr_name": "王女士", "company": "乙公司", "job_title": "其他岗位"})
        await run_cycle(browser)
        assert list_active_conversations()[0]["job_title"] == ""
        assert not get_messages(list_active_conversations()[0]["id"])
    asyncio.run(scenario())


def test_failed_legacy_lookup_retries_after_cooldown_without_replaying_replied_requests(test_db, monkeypatch):
    from boss_app.services import chat_sync
    clock = [100.0]
    monkeypatch.setattr(chat_sync, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def scenario():
        conv_id = get_or_create_conversation(None, "陈女士", "", "")
        add_message(conv_id, "hr", "请发一下简历")
        add_message(conv_id, "me", "简历已经发给您了")
        set_setting("auto_send_resume_enabled", "true")
        browser = browser_for([{"sender": "hr", "content": "请发一下简历"}, {"sender": "me", "content": "简历已经发给您了"}])
        browser.poll_conversation_list.return_value = [{"hr_name": "陈女士", "company": "示例科技", "has_unread": False}]
        browser.open_conversation_by_name.return_value = False
        first = await run_cycle(browser)
        assert first["conversation_ids"] == [conv_id]
        assert get_conversation(conv_id)["hr_company"] == "示例科技"
        assert not get_conversation(conv_id)["job_title"]
        browser.open_conversation_by_name.return_value = True
        browser.read_current_chat_info = AsyncMock(return_value={"hr_name": "陈女士", "company": "示例科技", "job_title": "数据测试"})
        clock[0] += 2
        await run_cycle(browser)
        assert browser.open_conversation_by_name.await_count == 1
        clock[0] += 30
        result = await run_cycle(browser)
        assert get_conversation(conv_id)["job_title"] == "数据测试"
        assert result["conversation_ids"] == [conv_id] and not result["actions"]
        browser.send_resume.assert_not_awaited()
    asyncio.run(scenario())


def test_missing_card_does_not_starve_other_legacy_conversations(test_db):
    async def scenario():
        ids = [get_or_create_conversation(None, name, "", "") for name in ("陈女士", "王女士")]
        for conv_id in ids:
            add_message(conv_id, "hr", "您好")
        browser = browser_for([{"sender": "hr", "content": "您好"}])
        browser.poll_conversation_list.return_value = [
            {"hr_name": name, "company": company, "has_unread": False}
            for name, company in (("陈女士", "甲公司"), ("王女士", "乙公司"))]
        browser.open_conversation_by_name.return_value = False
        first = await run_cycle(browser)
        assert set(first["conversation_ids"]) == set(ids)
        failed_name = browser.open_conversation_by_name.await_args.args[0]
        browser.open_conversation_by_name.return_value = True
        other = "陈女士" if failed_name == "王女士" else "王女士"
        browser.read_current_chat_info = AsyncMock(return_value={"hr_name": other, "job_title": "测试工程师"})
        await run_cycle(browser)
        assert browser.open_conversation_by_name.await_args.args[0] == other
        assert get_conversation(ids[0] if other == "陈女士" else ids[1])["job_title"] == "测试工程师"
    asyncio.run(scenario())
