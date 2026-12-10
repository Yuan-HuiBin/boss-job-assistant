"""Verify controller/widget integration without opening a browser or account."""

import os
from queue import SimpleQueue

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

from boss_app.desktop_ui import populate, set_text, text_value
from desktop_app import DesktopApp


class FakeBackend:
    def __init__(self):
        self.events = SimpleQueue()
        self.calls = []
        self.stopped = False
        self.thread = self

    def start(self):
        pass

    def is_alive(self):
        return False

    def stop(self):
        self.stopped = True

    def submit(self, key, method, path, **kwargs):
        self.calls.append((key, method, path, kwargs))

    def complete(self, key, data):
        call = next(call for call in reversed(self.calls) if call[0] == key)
        self.events.put(("result", (key, call[3].get("callback"), data)))


@pytest.fixture(scope="module")
def qt():
    app = QApplication.instance() or QApplication([])
    # The offscreen plugin does not discover Windows' system font collection.
    for filename in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
        path = os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", filename)
        if os.path.isfile(path):
            QFontDatabase.addApplicationFont(path)
    return app


@pytest.fixture
def desktop(qt):
    backend = FakeBackend()
    window = DesktopApp(backend)
    window.timer.stop()
    window.resize(1280, 850)
    window.show()
    qt.processEvents()
    window.ready = True
    # Keep periodic polling out of these deterministic integration checks.
    window.last_poll = float("inf")
    window.last_delivery_poll = float("inf")
    window.last_chat_poll = float("inf")
    yield window, backend
    window.close()
    qt.processEvents()
    assert backend.stopped


def test_navigation_and_small_window_layout(desktop, qt):
    window, backend = desktop
    for index in range(4):
        window.nav_buttons[index].click()
        qt.processEvents()
        assert window.tabs.currentIndex() == index
        assert sum(nav.isChecked() for nav in window.nav_buttons) == 1
    assert any(path == "/api/delivery/status" for _key, _method, path, _kwargs in backend.calls)
    assert any(path == "/api/conversations?incoming_only=true" for _key, _method, path, _kwargs in backend.calls)
    window.nav_buttons[0].click()
    qt.processEvents()
    assert window.career_tab.rect().contains(window.role_details.mapTo(window.career_tab, window.role_details.rect().bottomRight()))
    window.resize(1060, 700)
    window.nav_buttons[0].click()
    qt.processEvents()
    assert window.career_tab.rect().contains(window.save_preferences_button.mapTo(window.career_tab, window.save_preferences_button.rect().bottomRight()))
    assert window.resume.width() >= 300
    assert window.save_preferences_button.isVisible()
    assert window.resume.geometry().bottom() < window.analyze_button.mapTo(window.resume.parentWidget(), window.analyze_button.rect().topLeft()).y()


def test_preferences_save_without_delivery_or_communication_settings(desktop):
    window, backend = desktop
    window.load_plan({
        "preferences": "希望在上海工作", "keywords": ["Python"], "cities": ["全国", "上海"],
        "city": "上海", "application_mode": "review", "min_score": 78, "daily_limit": 12,
        "boss_resume_name": "", "auto_reply": False, "send_resume": True,
        "exchange_wechat": False, "exchange_phone": False,
    })
    window.show_recommendations({"resume_hash": "sample-hash", "roles": [
        {"title": "Python 开发", "score": 88, "reason": "有相关开发经历", "evidence": ["维护后端服务"], "keywords": ["Python", "后端开发"]},
        {"title": "数据开发", "score": 80, "reason": "有数据处理经历", "evidence": ["编写数据处理脚本"], "keywords": ["Python", "数据开发"]},
    ]})
    window.role_tree.selection_set("1")
    assert "编写数据处理脚本" in text_value(window.role_details)
    assert not any(hasattr(window, attr) for attr in ("keywords", "plan_city_select", "mode", "save_plan_button"))
    assert window.settings_tab.isAncestorOf(window.min_score.widget)
    assert window.settings_tab.isAncestorOf(window.boss_resume_name.widget)
    window.job_city.set("全国")
    set_text(window.preferences, "接受远程工作")
    window.save_preferences_button.click()
    call = next(call for call in backend.calls if call[0] == "preferences-write")
    assert call[2] == "/api/career/preferences"
    assert call[3]["json"] == {"preferences": "接受远程工作"}
    backend.complete("preferences-write", {"preferences": "接受远程工作"})
    window.pump()
    assert window.saved_preferences == "接受远程工作"
    assert window.job_city.get() == "全国"


def test_settings_sections_save_independently(desktop):
    window, backend = desktop
    window.load_settings({"settings": {"auto_apply_threshold": "80", "daily_apply_limit": "12",
                                      "auto_send_resume_enabled": "true", "boss_resume_name": "我的简历.pdf"}})
    assert window.min_score.get() == "80" and window.daily_limit.get() == "12"
    assert window.communication_flags["auto_send_resume_enabled"].get()
    window.min_score.set("85")
    window.save_delivery_settings_button.click()
    assert backend.calls[-1][3]["json"] == {"auto_apply_threshold": "85", "daily_apply_limit": "12"}
    window.communication_flags["auto_exchange_wechat_enabled"].set(True)
    window.save_communication_settings_button.click()
    assert backend.calls[-1][3]["json"] == {
        "auto_send_resume_enabled": "true",
        "auto_exchange_wechat_enabled": "true", "auto_exchange_phone_enabled": "false",
        "auto_accept_location_enabled": "true",
        "boss_resume_name": "我的简历.pdf",
    }


def test_chat_monitor_buttons_and_incoming_auto_selection(desktop):
    window, backend = desktop
    window.tabs.setCurrentWidget(window.chat_tab)
    window.start_monitor_button.click()
    assert backend.calls[-1][2] == "/api/monitor/start"
    backend.complete("monitor", {"status": "running", "message": "沟通监控已开始"})
    window.pump()
    backend.complete("status", {"monitor_running": True, "monitor_paused": False,
                                "today_applications": 1, "active_conversations": 2})
    window.pump()
    assert not window.start_monitor_button.isEnabled() and window.stop_monitor_button.isEnabled()
    backend.complete("chats", {"conversations": [{"id": 15, "hr_name": "示例招聘方", "hr_company": "测试公司"}]})
    window.pump()
    assert window.active_chat == "15"
    set_text(window.reply, "保留正在编辑的草稿")
    window.show_messages("15", {"messages": [{"sender": "hr", "content": "请发简历"}],
                                "actions": [{"action": "resume", "status": "request_sent"}]})
    assert "简历附件：已提交" in text_value(window.transcript)
    assert text_value(window.reply) == "保留正在编辑的草稿"
    window.stop_monitor_button.click()
    assert backend.calls[-1][2] == "/api/monitor/stop"


def test_communication_status_distinguishes_unsaved_changes_and_stopped_monitor(desktop):
    window, backend = desktop
    window.load_settings({"settings": {"auto_send_resume_enabled": "false", "auto_accept_location_enabled": "false"}})
    assert "全部关闭" in window.communication_settings_status.get()
    window.communication_flags['auto_send_resume_enabled'].set(True)
    assert "尚未保存" in window.communication_settings_status.get()
    assert "全部关闭" in window.communication_settings_status.get()
    window.save_communication_settings()
    # 保存期间再次编辑，回执只确认已提交的那份设置。
    window.communication_flags['auto_exchange_phone_enabled'].set(True)
    backend.complete('communication-settings-write', {'status': 'ok'})
    window.pump()
    assert "尚未保存" in window.communication_settings_status.get()
    assert "当前生效的自动动作：简历附件。" in window.communication_settings_status.get()
    assert "监控未运行" in window.communication_settings_status.get()
    assert "开始监控" in window.notice.get()
    assert not any(call[2] == '/api/monitor/start' for call in backend.calls)
    window.save_communication_settings()
    backend.events.put(('request-error', ('communication-settings-write', RuntimeError('保存失败'))))
    window.pump()
    assert "保存失败，修改尚未生效" in window.communication_settings_status.get()
    assert window.saved_communication['auto_exchange_phone_enabled'] == 'false'


def test_resume_auto_send_defaults_on_and_respects_saved_off(desktop):
    window, _ = desktop
    assert window.communication_flags['auto_send_resume_enabled'].get()
    window.load_settings({'settings': {}})
    assert window.communication_flags['auto_send_resume_enabled'].get()
    window.load_settings({'settings': {'auto_send_resume_enabled': 'false'}})
    assert not window.communication_flags['auto_send_resume_enabled'].get()


def test_location_acceptance_defaults_on_and_saved_switch_controls_payload(desktop):
    window, backend = desktop
    key = "auto_accept_location_enabled"
    assert window.communication_flags[key].get()
    window.load_settings({"settings": {}})
    assert window.communication_flags[key].get()
    assert "接受工作地点" in window.communication_settings_status.get()
    window.communication_flags[key].set(False)
    window.save_communication_settings()
    assert backend.calls[-1][3]["json"][key] == "false"
    backend.complete("communication-settings-write", {"status": "ok"})
    window.pump()
    assert window.saved_communication[key] == "false"
    assert "接受工作地点" not in window.communication_settings_status.get()
    window.load_settings({"settings": {key: "false"}})
    assert not window.communication_flags[key].get()
    window.communication_flags[key].set(True)
    window.save_communication_settings()
    assert backend.calls[-1][3]["json"][key] == "true"
    window.transcript.set_messages([], [{"action": "location:example", "status": "accepted"}])
    assert "工作地点：已接受" in window.transcript.toPlainText()


def test_chat_list_and_heading_show_job_and_preserve_draft(desktop, qt):
    window, backend = desktop
    window.tabs.setCurrentWidget(window.chat_tab)
    conv = {"id": 15, "hr_name": "示例招聘方", "hr_company": "示例科技有限公司",
            "job_title": "智能办公助理", "salary": "5-10K", "city": "沈阳",
            "job_url": "https://www.zhipin.com/job_detail/sample.html"}
    backend.complete("chats", {"conversations": [conv]})
    window.pump()
    window.show_messages("15", {"conversation": conv, "messages": []})
    qt.processEvents()
    assert window.chat_tree.item(0, 1).text() == "智能办公助理\n示例科技有限公司"
    assert window.chat_job.get() == "当前岗位：智能办公助理"
    assert window.chat_job_meta.get() == "5-10K · 沈阳"
    set_text(window.reply, "保留我的草稿")
    window.show_messages("15", {"conversation": {**conv, "salary": "6-12K"}, "messages": []})
    assert text_value(window.reply) == "保留我的草稿"
    assert window.chat_job_meta.get() == "6-12K · 沈阳"
    for width, height in ((1280, 850), (1060, 700)):
        window.resize(width, height)
        qt.processEvents()
        assert window.chat_job.widget.isVisible()
        assert window.chat_tab.rect().contains(window.reply.mapTo(window.chat_tab, window.reply.rect().bottomRight()))


def test_chat_timestamps_do_not_use_history_import_time(desktop):
    window, _ = desktop
    window.transcript.set_messages([
        {"sender": "hr", "content": "请发附件简历", "sent_at": "", "created_at": "2026-11-26 08:32:43"},
        {"sender": "me", "content": "附件已发送", "sent_at": None, "created_at": "2026-11-26 08:32:43"},
        {"sender": "hr", "content": "收到了", "sent_at": "昨天 15:15", "created_at": "2026-11-26 08:32:43"},
    ])
    history = text_value(window.transcript)
    assert "08:32:43" not in history
    assert history.count("时间未提供") == 2
    assert "招聘方 · 昨天 15:15" in history


def test_chat_and_action_absolute_times_are_converted_to_local(desktop):
    from datetime import datetime, timezone
    window, _ = desktop
    local_time = datetime(2026, 11, 26, 8, 32, 40, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    window.transcript.set_messages([
        {"sender": "me", "content": "刚发送的回复", "sent_at": "2026-11-26T08:32:40+00:00"},
        {"sender": "hr", "content": "网页提供的本地时间", "sent_at": "2026-11-26 15:15:00"},
    ], [{"action": "resume", "status": "request_sent", "updated_at": "2026-11-26 08:32:40"}])
    history = text_value(window.transcript)
    assert f"我 · {local_time}" in history
    assert f"助手操作 · {local_time}" in history
    assert "招聘方 · 2026-11-26 15:15:00" in history


@pytest.mark.parametrize("limit", ["50", "100"])
def test_delivery_rules_allow_raised_daily_limit(desktop, limit):
    window, backend = desktop
    window.daily_limit.set(limit)
    window.save_delivery_settings_button.click()
    assert backend.calls[-1][2] == "/api/settings"
    assert backend.calls[-1][3]["json"]["daily_apply_limit"] == limit
    backend.complete("delivery-settings-write", {"status": "ok"})
    window.pump()
    assert limit in window.notice.get()


def test_delivery_rules_default_to_100(desktop):
    window, _ = desktop
    assert window.daily_limit.get() == "100"
    window.load_settings({"settings": {}})
    assert window.daily_limit.get() == "100"


@pytest.mark.parametrize("score,limit", [("bad", "15"), ("101", "15"), ("70", "0"), ("70", "101")])
def test_invalid_delivery_rules_do_not_reach_backend(desktop, score, limit):
    window, backend = desktop
    window.min_score.set(score)
    window.daily_limit.set(limit)
    window.save_delivery_settings()
    assert not backend.calls


def test_monitor_exit_reason_stays_visible_and_does_not_overwrite_next_notice(desktop):
    window, backend = desktop
    window.load_status()
    payload = {"monitor_running": False, "monitor_paused": False, "monitor_state": "error",
               "monitor_message": "沟通监控异常退出（RuntimeError），请重新开始监控",
               "today_applications": 0, "active_conversations": 0}
    backend.complete("status", payload)
    window.pump()
    assert "异常退出" in window.chat_monitor_status.get()
    assert "异常退出" in window.notice.get()
    window.notice.set("求职偏好已保存")
    window.load_status()
    backend.complete("status", payload)
    window.pump()
    assert window.notice.get() == "求职偏好已保存"


def test_background_login_preview_scales_input_and_closes_on_login(desktop, qt):
    from PySide6.QtCore import QBuffer, QIODevice, QPointF
    from PySide6.QtGui import QPixmap
    window, backend = desktop
    window.login()
    backend.complete("browser-command", {"status": "awaiting_login", "message": "等待扫码"})
    window.pump()
    qt.processEvents()
    preview = window.login_preview
    assert not preview.isVisible()
    assert "任务栏" in window.notice.get()
    preview.show_target("main", close_after_login=True)
    qt.processEvents()
    assert preview.isVisible() and preview.timer.isActive()
    pixels = QPixmap(1280, 800)
    pixels.fill(Qt.GlobalColor.white)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixels.save(buffer, "PNG")
    backend.complete("login-preview", {"image": bytes(buffer.data())})
    window.pump()
    assert not preview.image.original.isNull()
    mapped = preview.image.page_position(QPointF(preview.image.width()/2, preview.image.height()/2))
    assert mapped == {"x": 640, "y": 400}
    preview.send_command({"action": "click", **mapped})
    assert backend.calls[-1][2] == "/api/system/browser-input"
    assert backend.calls[-1][3]["json"]["x"] == 640
    window.session_result({"logged_in": True, "message": "BOSS 账号已登录", "state": "ready"})
    assert not preview.isVisible() and not preview.timer.isActive()
    assert preview.image.original.isNull()


def test_website_link_does_not_launch_external_browser(desktop):
    window, _backend = desktop
    window.open_website()
    assert QApplication.clipboard().text() == "https://www.zhipin.com/"
    assert "已复制" in window.notice.get()


def test_chat_preview_uses_chat_page_and_stays_open_when_main_is_logged_in(desktop, qt):
    window, backend = desktop
    window.show_chat_preview()
    assert backend.calls[-1][2] == "/api/system/navigate-chat"
    backend.complete("chat-preview-command", {"status": "ok"})
    window.pump()
    qt.processEvents()
    preview = window.login_preview
    assert preview.target == "chat" and preview.isVisible()
    assert any(call[2] == "/api/system/browser-preview?target=chat" for call in backend.calls)
    window.session_result({"logged_in": True, "state": "ready", "message": "BOSS 账号已登录"})
    assert preview.isVisible()
    backend.complete("login-page-session", {"state": "verification_required", "message": "需要本人验证"})
    window.pump()
    assert preview.hint.text() == "需要本人验证" and preview.isVisible()
    preview.send_command({"action": "click", "x": 20, "y": 30})
    assert backend.calls[-1][3]["json"]["target"] == "chat"
    preview.session_changed({"state": "ready", "logged_in": True, "message": "已就绪"}, target="chat")
    assert preview.isVisible()


@pytest.mark.parametrize("action,request_key,path", [("start_delivery", "delivery-command", "/api/delivery/start"),
                                                    ("recommend", "recommend", "/api/career/recommend")])
def test_analysis_and_delivery_save_current_profile_first(desktop, action, request_key, path):
    window, backend = desktop
    resume = "Python 开发经验，维护业务系统与自动化脚本。" * 4
    set_text(window.resume, resume)
    set_text(window.preferences, "不接受长期出差")
    window.job_city.set("全国")
    getattr(window, action)()
    assert backend.calls[-1][0] == "resume-write"
    getattr(window, action)()
    assert len(backend.calls) == 1
    backend.complete("resume-write", {"status": "ok"})
    window.pump()
    assert backend.calls[-1][0] == "preferences-write"
    assert not any(call[0] == request_key for call in backend.calls)
    backend.complete("preferences-write", {"preferences": "不接受长期出差"})
    window.pump()
    call = next(call for call in backend.calls if call[0] == request_key)
    assert call[2] == path
    assert call[3]["json"] == ({"city": "全国", "source": "direction"} if action == "start_delivery" else {"preferences": "不接受长期出差"})


def test_profile_save_error_prevents_delivery(desktop):
    window, backend = desktop
    set_text(window.preferences, "不接受长期出差")
    window.start_delivery()
    backend.events.put(("request-error", ("preferences-write", RuntimeError("保存失败"))))
    window.pump()
    assert not any(call[2] == "/api/delivery/start" for call in backend.calls)
    assert window.saved_preferences == ""


def test_refresh_retains_selection_and_chat_drafts(desktop):
    window, _backend = desktop
    populate(window.chat_tree, [("a", ("招聘方甲", "公司甲")), ("b", ("招聘方乙", "公司乙"))])
    window.chat_tree.selection_set("a")
    assert window.active_chat == "a"
    set_text(window.reply, "还没发送的回复")
    window.chat_tree.selection_set("b")
    set_text(window.reply, "另一份草稿")
    # A periodic list refresh must not discard drafts or the selected conversation.
    populate(window.chat_tree, [("a", ("招聘方甲", "公司甲")), ("b", ("招聘方乙", "公司乙 / 更新"))])
    assert window.chat_tree.selection() == ["b"]
    assert text_value(window.reply) == "另一份草稿"
    window.chat_tree.selection_set("a")
    assert text_value(window.reply) == "还没发送的回复"


def prepare_chat_send(window, text="这是一条回复", *, messages=None):
    populate(window.chat_tree, [("a", ("招聘方甲", "公司甲")), ("b", ("招聘方乙", "公司乙"))])
    window.chat_tree.selection_set("a")
    window.show_messages("a", {"messages": messages or [{"sender": "hr", "content": "你好"}]})
    window.confirm = lambda _message: True
    set_text(window.reply, text)
    window.drafts["a"] = text
    window.send_chat()


def test_confirmed_send_clears_editor_and_cached_draft(desktop):
    window, backend = desktop
    prepare_chat_send(window)
    backend.complete("chat-send", {"success": True, "browser_sent": True})
    window.pump()
    assert text_value(window.reply) == "" and "a" not in window.drafts
    window.chat_tree.selection_set("b")
    window.chat_tree.selection_set("a")
    assert text_value(window.reply) == ""


def test_delayed_delivery_receipt_clears_after_request_error_once(desktop):
    window, backend = desktop
    old = [{"sender": "me", "content": "同样的回复", "delivery_status": "已读"},
           {"sender": "hr", "content": "请再确认一下"}]
    prepare_chat_send(window, "同样的回复", messages=old)
    backend.events.put(("request-error", ("chat-send", RuntimeError("发送结果待确认"))))
    window.pump()
    window.show_messages("a", {"messages": old})
    assert text_value(window.reply) == "同样的回复", "旧的同文已读消息不能确认本次发送"
    window.show_messages("a", {"messages": old + [{"sender": "me", "content": "同样的回复", "delivery_status": "送达"},
                                                   {"sender": "hr", "content": "好的"}]})
    assert text_value(window.reply) == "" and "a" not in window.drafts
    assert window.notice.get() == "消息已发出"
    assert sum(call[0] == "chat-send" for call in backend.calls) == 1


@pytest.mark.parametrize("status", ["发送中", "发送失败", ""])
def test_unconfirmed_or_failed_message_keeps_draft(desktop, status):
    window, _backend = desktop
    prepare_chat_send(window)
    window.show_messages("a", {"messages": [{"sender": "me", "content": "这是一条回复", "delivery_status": status}]})
    assert text_value(window.reply) == "这是一条回复"
    assert not window.chat_sends["a"]["confirmed"]


@pytest.mark.parametrize("receipt_first", [False, True])
def test_delivery_confirmation_preserves_new_edits(desktop, receipt_first):
    window, backend = desktop
    prepare_chat_send(window)
    set_text(window.reply, "发送期间写的新草稿")
    if receipt_first:
        window.show_messages("a", {"messages": [{"sender": "me", "content": "这是一条回复", "delivery_status": "送达"}]})
        backend.events.put(("request-error", ("chat-send", RuntimeError("迟到的超时错误"))))
    else:
        backend.complete("chat-send", {"success": True, "browser_sent": True})
    window.pump()
    assert text_value(window.reply) == "发送期间写的新草稿"
    assert window.notice.get() == "消息已发出"
    window.chat_tree.selection_set("b")
    window.chat_tree.selection_set("a")
    assert text_value(window.reply) == "发送期间写的新草稿"


def test_inactive_chat_delivery_does_not_clear_other_chat(desktop):
    window, backend = desktop
    prepare_chat_send(window)
    window.chat_tree.selection_set("b")
    set_text(window.reply, "另一位招聘方的回复")
    window.show_messages("a", {"messages": [{"sender": "me", "content": "这是一条回复", "delivery_status": "已读"}]})
    backend.complete("chat-send", {"success": True, "browser_sent": True})
    window.pump()
    assert text_value(window.reply) == "另一位招聘方的回复"
    window.chat_tree.selection_set("a")
    assert text_value(window.reply) == ""


def test_resume_and_model_saves_use_current_widgets(desktop):
    window, backend = desktop
    set_text(window.resume, "Python 开发经验，维护业务系统与自动化脚本。" * 4)
    window.save_resume()
    assert backend.calls[-1][2] == "/api/career/resume"
    assert backend.calls[-1][3]["json"]["text"] == text_value(window.resume)
    window.api_url.set("https://example.invalid/v1")
    window.api_model.set("test-model")
    window.api_key.set("test-secret")
    window.save_settings()
    assert backend.calls[-1][3]["json"]["ai_api_key"] == "test-secret"
    backend.complete("settings-write", {"status": "ok"})
    window.pump()
    assert window.api_key.get() == ""
    assert "test-secret" not in window.key_status.get()
    assert window.api_key.widget.echoMode() == window.api_key.widget.EchoMode.Password


def test_api_key_eye_toggles_entered_key_without_fetching_saved_value(desktop):
    window, backend = desktop
    window.api_key.set("local-only-demo-key")
    window.api_key_visibility_action.trigger()
    assert window.api_key.widget.echoMode() == window.api_key.widget.EchoMode.Normal
    assert window.api_key.widget.displayText() == "local-only-demo-key"
    assert not backend.calls
    window.api_key_visibility_action.trigger()
    assert window.api_key.widget.echoMode() == window.api_key.widget.EchoMode.Password
    assert window.api_key.get() == "local-only-demo-key"
    assert "local-only-demo-key" not in window.api_key.widget.displayText()


def test_api_key_eye_reads_saved_value_on_demand_and_keeps_normal_saves_clean(desktop):
    window, backend = desktop
    window.load_settings({"settings": {"ai_key_configured": "true"}})
    assert not window.api_key.get() and not backend.calls
    assert "小眼睛" in window.api_key.widget.placeholderText()
    window.api_key_visibility_action.trigger()
    key = backend.calls[-1][0]
    assert backend.calls[-1][1:3] == ("POST", "/api/settings/ai-key/reveal")
    backend.complete(key, {"api_key": "local-saved-demo-key"})
    window.pump()
    assert window.api_key.widget.displayText() == "local-saved-demo-key"
    assert "local-saved-demo-key" not in window.key_status.get()
    window.save_settings()
    assert "ai_api_key" not in backend.calls[-1][3]["json"]
    backend.complete("settings-write", {"status": "ok"})
    window.pump()
    assert not window.api_key.get() and not window.api_key_visibility_action.isChecked()
    assert window.api_key.widget.echoMode() == window.api_key.widget.EchoMode.Password


def test_api_key_reveal_ignores_hidden_or_replaced_input_and_resets_after_error(desktop):
    window, backend = desktop
    window.load_settings({"settings": {"ai_key_configured": "true"}})
    window.api_key_visibility_action.trigger()
    old_key = backend.calls[-1][0]
    window.api_key_visibility_action.trigger()
    backend.complete(old_key, {"api_key": "outdated-demo-key"})
    window.pump()
    assert not window.api_key.get()
    window.api_key_visibility_action.trigger()
    key = backend.calls[-1][0]
    window.api_key.set("newly-entered-demo-key")
    backend.complete(key, {"api_key": "outdated-demo-key"})
    window.pump()
    assert window.api_key.get() == "newly-entered-demo-key"
    window.api_key_visibility_action.trigger()
    window.api_key.set("")
    window.api_key_visibility_action.trigger()
    key = backend.calls[-1][0]
    backend.events.put(("request-error", (key, RuntimeError("read failed"))))
    window.pump()
    assert not window.api_key_visibility_action.isChecked()
    assert window.api_key.widget.echoMode() == window.api_key.widget.EchoMode.Password
    assert "读取已保存的密钥失败" in window.notice.get()


def test_table_keys_and_duplicate_requests(desktop):
    window, backend = desktop
    populate(window.job_tree, [(17, ("后端工程师", "公司", "上海", "15-25K", 85, "待处理"))])
    window.job_tree.selection_set("17")
    assert window.job_tree.selection() == ["17"]
    assert window.job_tree.item(0, 0).data(Qt.ItemDataRole.UserRole) == "17"
    window.request("session", "GET", "/api/system/session", window.show_session)
    window.request("session", "GET", "/api/system/session", window.show_session)
    assert sum(call[0] == "session" for call in backend.calls) == 1
    backend.complete("session", {"logged_in": True, "message": "账号已登录"})
    window.pump()
    assert window.session.get() == "账号已登录"
    assert "#28A07C" in window.session_dot.styleSheet()


def test_delivery_uses_explicit_city_without_keyword_picker(desktop):
    window, backend = desktop
    assert not hasattr(window, "job_keyword_input")
    window.job_city_select.configure(values=["全国", "成都"])
    window.job_city.set("全国")
    window.start_delivery_button.click()
    call = next(c for c in backend.calls if c[0] == "delivery-command")
    assert call[2] == "/api/delivery/start" and call[3]["json"] == {"city": "全国", "source": "direction"}
    backend.complete("delivery-command", {"running": True, "results": []})
    window.pump()
    window.show_delivery_status({"running": True, "message": "正在阅读详情", "keywords": ["Python"],
                                 "processed": 1, "applied": 1, "skipped": 0, "failed": 0,
                                 "results": [{"id": 23, "job_title": "Python 后端", "company": "公司", "score": 90,
                                              "status": "applied", "delivery_reason": "职责匹配，发送已确认", "description": "岗位完整描述"}]})
    assert window.job_tree.rowCount() == 1
    assert not window.start_delivery_button.isEnabled() and window.stop_delivery_button.isEnabled()
    assert not window.job_city_select.isEnabled()
    window.job_tree.selection_set("23")
    assert "职责匹配，发送已确认" in text_value(window.job_details)
    window.stop_delivery_button.click()
    assert backend.calls[-1][2] == "/api/delivery/stop"
    window.show_delivery_status({"running": False, "stage": "stopped", "results": []})
    assert window.start_delivery_button.isEnabled() and window.job_city_select.isEnabled()


def test_boss_recommendation_source_payload_restore_and_polling(desktop, qt):
    window, backend = desktop
    window.load_settings({"settings": {"delivery_source": "boss_recommend"}})
    assert window.job_source.get() == "BOSS 推荐"
    assert not window.job_city_select.isEnabled()
    assert "BOSS 账号推荐列表" in window.delivery_directions.get()
    window.show_delivery_status({"running": False, "source": "direction", "results": []})
    assert window.job_source.get() == "BOSS 推荐"  # 空闲轮询不覆盖当前选择
    window.start_delivery()
    call = next(c for c in backend.calls if c[0] == "delivery-command")
    assert call[3]["json"] == {"source": "boss_recommend"}
    backend.complete("delivery-command", {"running": True, "source": "boss_recommend", "results": []})
    window.pump()
    assert not window.job_source_select.isEnabled() and not window.job_city_select.isEnabled()
    window.show_delivery_status({"running": False, "source": "boss_recommend", "results": []})
    assert window.job_source_select.isEnabled() and not window.job_city_select.isEnabled()
    window.job_source.set("按简历方向搜索")
    assert window.job_city_select.isEnabled()
    window.nav_buttons[1].click()
    for width, height in ((1280, 850), (1060, 700)):
        window.resize(width, height)
        qt.processEvents()
        for control in (window.job_source_select, window.job_city_select, window.start_delivery_button,
                        window.stop_delivery_button, window.job_filter.widget):
            assert window.jobs_tab.rect().contains(control.mapTo(window.jobs_tab, control.rect().bottomRight()))


def test_job_details_separate_capability_gaps_screening_risks_and_unknowns(desktop):
    import json
    window, _ = desktop
    window.render_jobs([{"id": 1, "job_title": "AI 应用开发", "status": "skipped", "score": 78,
                         "score_detail": json.dumps({"reason": "核心工作相关", "gaps": ["工具差异"],
                                                     "screening_risks": ["本科要求"],
                                                     "uncertainties": ["出差意愿待确认"]})}])
    window.job_tree.selection_set("1")
    detail = text_value(window.job_details)
    assert "差距：工具差异" in detail
    assert "招聘筛选风险（与核心能力分开）\n本科要求" in detail
    assert "待确认事项\n出差意愿待确认" in detail


def test_delivery_progress_explains_waiting_and_stage_time(desktop):
    window, _ = desktop
    window.show_delivery_status({"running": True, "stage": "waiting", "message": "投递间隔休息中",
                                 "wait_remaining_seconds": 23, "processed": 1, "applied": 1})
    assert "剩余 23 秒" in window.delivery_progress.get()
    assert "剩余 23 秒" in window.notice.get()
    window.show_delivery_status({"running": True, "stage": "matching", "message": "等待模型返回匹配结论",
                                 "stage_elapsed_seconds": 9, "processed": 1, "applied": 1})
    assert "等待模型返回匹配结论 · 已用时 9 秒" in window.delivery_progress.get()
    assert "剩余" not in window.delivery_progress.get()
    window.show_delivery_status({"running": False, "stage": "done", "message": "本轮投递完成"})
    assert window.notice.get() == "本轮投递完成"
