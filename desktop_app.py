"""Windows desktop entry point for BOSS 智能求职助手."""

import os
import json
import queue
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from boss_app.config import DEFAULT_DAILY_APPLY_LIMIT, MAX_DAILY_APPLY_LIMIT
from boss_app.desktop_backend import DesktopBackend
from boss_app.desktop_ui import DELIVERY_SOURCES, DesktopView, icon, populate, set_text, text_value
from boss_app.login_preview import LoginPreview
from boss_app.models.settings import DEFAULT_SETTINGS

TITLE = "BOSS 智能求职助手"
JOB_STATES = {"pending": "待处理", "new": "待处理", "scored": "已评分", "applied": "已投递", "skipped": "已跳过", "failed": "失败"}


def configure_frozen_runtime():
    if not getattr(sys, "frozen", False):
        return
    local_app_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    # The browser engines can already be installed in the user's Playwright cache.
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(local_app_data / "ms-playwright"))
    if os.environ.get("BOSS_DATA_DIR"):
        return
    directory = Path(sys.executable).resolve().parent
    if directory.name.lower() == "dist" and (directory.parent / "launch.py").is_file():
        data_dir = directory.parent / ".boss_profile"
    elif (directory / ".boss_profile").is_dir():
        data_dir = directory / ".boss_profile"
    else:
        data_dir = local_app_data / "BossJobAssistant"
    os.environ["BOSS_DATA_DIR"] = str(data_dir)


class DesktopApp(DesktopView):
    def __init__(self, backend):
        self.backend = backend
        self.ready = False
        self.pending = set()
        self.request_errors = {}
        self.closing = False
        self.exit_ready = False
        self.last_poll = 0.0
        self.last_delivery_poll = 0.0
        self.delivery_running = False
        self.monitor_running = False
        self.monitor_paused = False
        self.saved_communication = None
        self.communication_save_failed = False
        self.last_chat_poll = 0.0
        self.roles = []
        self.jobs = {}
        self.active_chat = ""
        self.drafts = {}
        self.chat_messages = {}
        self.chat_sends = {}
        self.api_key_reveal_generation = 0
        self.revealed_api_key = ""
        self.api_key_configured = False
        self.resume_name = ""
        self.saved_resume = ""
        self.saved_preferences = ""
        super().__init__()
        self.login_preview = LoginPreview(self)
        self.timer = QTimer(self)
        self.timer.setInterval(75)
        self.timer.timeout.connect(self.pump)
        self.backend.start()
        self.timer.start()

    def confirm(self, message):
        return QMessageBox.question(self, TITLE, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def request(self, key, method, path, callback=None, *, busy=None, on_error=None, **kwargs):
        if not self.ready or self.closing or key in self.pending:
            return
        self.pending.add(key)
        if on_error:
            self.request_errors[key] = on_error
        if busy:
            self.notice.set(busy)
        self.backend.submit(key, method, path, callback=callback, **kwargs)

    def pump(self):
        while True:
            try:
                event, info = self.backend.events.get_nowait()
            except queue.Empty:
                break
            if event == "ready":
                self.ready = True
                self.notice.set("本机数据已就绪")
                self.load_initial()
            elif event == "startup-error":
                self.session.set("本机服务启动失败")
                self.notice.set(str(info))
                QMessageBox.critical(self, TITLE, f"启动失败\n{info}")
            elif event == "request-error":
                key, exc = info
                self.pending.discard(key)
                handler = self.request_errors.pop(key, None)
                if handler:
                    handler(exc)
                else:
                    self.notice.set(str(exc))
            else:
                key, callback, payload = info
                self.pending.discard(key)
                self.request_errors.pop(key, None)
                if callback:
                    callback(payload)
        if self.ready and time.monotonic() - self.last_poll >= 6:
            self.last_poll = time.monotonic()
            self.load_session()
            self.load_status()
            self.tab_changed()
        if self.ready and time.monotonic() - self.last_delivery_poll >= (1 if self.delivery_running else 6):
            self.last_delivery_poll = time.monotonic()
            self.load_delivery_status()
        if self.ready and self.tabs.currentWidget() is self.chat_tab and time.monotonic() - self.last_chat_poll >= 2:
            self.last_chat_poll = time.monotonic()
            self.load_chats()
            self.load_chat_detail(self.active_chat)

    def load_initial(self):
        self.request("plan", "GET", "/api/career/plan", self.load_plan)
        self.request("resume", "GET", "/api/resumes/active", self.load_resume)
        self.request("settings", "GET", "/api/settings", self.load_settings)

    def tab_changed(self, event=None):
        selected = self.tabs.currentWidget()
        if selected is self.jobs_tab:
            self.load_jobs()
        elif selected is self.chat_tab:
            self.load_chats()
            self.load_chat_detail(self.active_chat)

    def load_session(self):
        self.request("session", "GET", "/api/system/session",
                     self.session_result)

    def session_result(self, data):
        self.show_session(data)
        self.login_preview.session_changed(data)

    def show_login_preview(self):
        self.login_preview.show_target("main")

    def show_chat_preview(self):
        self.request("chat-preview-command", "POST", "/api/system/navigate-chat",
                     lambda _: self.login_preview.show_target("chat"), busy="正在准备后台沟通画面…")

    def load_status(self):
        def report(data):
            self.counts.set(f"今日投递 {data['today_applications']}    活跃会话 {data['active_conversations']}")
            self.monitor_running = bool(data["monitor_running"])
            self.monitor_paused = bool(data["monitor_paused"])
            status = "已暂停" if self.monitor_running and data["monitor_paused"] else "运行中" if self.monitor_running else "未开始"
            self.monitor_status.set(f"监控状态：{status}")
            self.chat_monitor_status.set(f"监控状态：{status}")
            if not data["monitor_paused"] and data.get("monitor_message"):
                self.chat_monitor_status.set(data["monitor_message"])
                if (not self.monitor_running and data.get("monitor_state") in {"closed", "error", "interrupted"}
                        and data["monitor_message"] != getattr(self, "_last_monitor_error", "")):
                    self.notice.set(data["monitor_message"])
                    self._last_monitor_error = data["monitor_message"]
            self.start_monitor_button.setEnabled(not self.monitor_running or data["monitor_paused"])
            self.stop_monitor_button.setEnabled(self.monitor_running)
            self.communication_settings_changed()

        self.request("status", "GET", "/api/status", report)

    def login(self):
        def done(data):
            self.browser_result(data)
            if data.get("status") in {"awaiting_login", "verification_required", "security_check", "verification_loop"}:
                self.notice.set((data.get("message") or "需要登录或本人验证")
                                + "；请从任务栏打开助手浏览器，也可在连接操作中查看后台登录画面")
        self.request("browser-command", "POST", "/api/system/relogin", done,
                     busy="正在后台启动并检查登录…")

    def stop_browser(self):
        self.request("browser-command", "POST", "/api/system/stop", self.browser_result,
                     busy="正在停止助手…")

    def browser_result(self, data):
        self.notice.set(data.get("message") or "助手已停止")
        self.load_session()
        self.load_status()

    def monitor(self, action):
        def done(data):
            self.notice.set(data.get("message") or "监控状态已更新")
            self.load_status()
            self.load_chats()

        self.request("monitor", "POST", f"/api/monitor/{action}", done)

    def load_plan(self, data):
        self.saved_preferences = data["preferences"]
        set_text(self.preferences, self.saved_preferences)
        self.job_city_select.configure(values=data["cities"])
        self.job_city.set(data["city"] or "全国")
        self.show_recommendations(data.get("recommendation"), stale=data.get("recommendation_stale"))

    def persist_preferences(self, preferences, callback=None):
        if len(preferences) > 4000:
            self.notice.set("求职偏好最多填写 4000 个字符")
            return

        def saved(data):
            self.saved_preferences = data["preferences"]
            self.notice.set("求职偏好已保存")
            if callback:
                callback()

        self.request("preferences-write", "PUT", "/api/career/preferences", saved,
                     json={"preferences": preferences}, busy="正在保存求职偏好…")

    def save_preferences(self):
        self.persist_preferences(text_value(self.preferences).strip())

    def prepare_profile(self, callback):
        """Save the current inputs before analysis or a new delivery batch."""
        if {"resume-write", "preferences-write"} & self.pending:
            return
        text = text_value(self.resume).strip()
        preferences = text_value(self.preferences).strip()
        if text and len(text) < 40:
            self.notice.set("简历正文至少需要 40 个字符")
            return
        if len(preferences) > 4000:
            self.notice.set("求职偏好最多填写 4000 个字符")
            return

        def with_preferences():
            if preferences != self.saved_preferences:
                self.persist_preferences(preferences, callback)
            else:
                callback()

        if text and text != self.saved_resume.strip():
            def saved(data):
                self.saved_resume = text
                self.resume_saved(data)
                with_preferences()

            self.request("resume-write", "PUT", "/api/career/resume", saved,
                         json={"text": text}, busy="正在保存简历…")
        else:
            with_preferences()

    def load_resume(self, data):
        resume = data.get("resume") or {}
        self.resume_name = resume.get("filename") or resume.get("name") or ""
        self.resume_status.set(f"当前简历：{self.resume_name}" if self.resume_name else "尚未提供简历")
        self.saved_resume = resume.get("full_text") or resume.get("summary") or ""
        set_text(self.resume, self.saved_resume)

    def resume_saved(self, data):
        self.notice.set("简历已保存")
        self.request("resume", "GET", "/api/resumes/active", self.load_resume)
        if self.roles:
            self.recommendation_label.set("简历已更新，可重新分析岗位方向。")

    def import_resume(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择简历", "", "简历文件 (*.pdf *.docx *.txt *.md);;所有文件 (*)")
        if path:
            self.request("resume-write", "POST", "/api/resumes", self.resume_saved,
                         params={"activate": True}, upload=Path(path), busy="正在读取简历…")

    def save_resume(self):
        text = text_value(self.resume).strip()
        if len(text) < 40:
            self.notice.set("简历正文至少需要 40 个字符")
            return
        self.request("resume-write", "PUT", "/api/career/resume", self.resume_saved, json={"text": text})

    def recommend(self):
        if "recommend" in self.pending:
            return
        body = {"preferences": text_value(self.preferences).strip()}

        def analyze():
            self.request("recommend", "POST", "/api/career/recommend", self.recommend_done,
                         json=body, busy="正在分析岗位方向…")

        self.prepare_profile(analyze)

    def recommend_done(self, data):
        self.show_recommendations(data)
        self.notice.set("分析完成。选择推荐方向可查看简历依据。")

    def show_recommendations(self, data, *, stale=False):
        self.roles = (data or {}).get("roles", [])
        label = "历史建议 · 简历已变化" if stale else f"共 {len(self.roles)} 个方向" if self.roles else "等待分析"
        self.recommendation_label.set(label)
        populate(self.role_tree, [(i, (role["title"], role["score"])) for i, role in enumerate(self.roles)])
        if self.roles:
            self.role_tree.selection_set("0")
        self.show_role()

    def show_role(self, event=None):
        selected = self.role_tree.selection()
        if not selected:
            set_text(self.role_details, "", readonly=True)
            return
        role = self.roles[int(selected[0])]
        evidence = "\n".join(role["evidence"])
        gaps = "、".join(role.get("gaps", []))
        set_text(self.role_details, f"{role['reason']}\n\n简历依据\n{evidence}" + (f"\n\n待补充\n{gaps}" if gaps else ""),
                 readonly=True)

    def load_jobs(self):
        if self.job_filter.get() == "本次结果":
            self.load_delivery_status()
            return
        lookup = {"已投递": "applied", "已跳过": "skipped"}
        lookup["失败"] = "failed"
        status = lookup.get(self.job_filter.get())
        params = {"limit": 200}
        if status:
            params["status"] = status

        def render(data):
            if self.job_filter.get() == "本次结果" or lookup.get(self.job_filter.get()) != status:
                self.load_jobs()
                return
            self.render_jobs(data["jobs"])

        self.request("jobs", "GET", "/api/jobs", render, params=params)

    def render_jobs(self, jobs):
        self.jobs = {str(item["id"]): item for item in jobs}
        populate(self.job_tree, [(job_id, (
            j.get("job_title"), j.get("company"), j.get("city"), j.get("salary"),
            j.get("score"), JOB_STATES.get(j.get("delivery_status") or j.get("status"), j.get("status")),
        )) for job_id, j in self.jobs.items()])
        self.show_job()

    def delivery_source_changed(self, _text=None):
        recommended = DELIVERY_SOURCES.get(self.job_source.get()) == "boss_recommend"
        self.job_city_select.setEnabled(not self.delivery_running and not recommended)
        self.delivery_directions.set("使用 BOSS 账号推荐列表，地区跟随 BOSS；仍按简历逐条匹配。" if recommended
                                     else "岗位方向根据已保存的简历自动确定。")

    def start_delivery(self):
        if self.delivery_running or "delivery-command" in self.pending:
            return
        city = self.job_city.get() or "全国"
        source = DELIVERY_SOURCES.get(self.job_source.get(), "direction")
        payload = {"source": source}
        if source == "direction":
            payload["city"] = city

        def begin():
            self.job_filter.set("本次结果")
            self.request("delivery-command", "POST", "/api/delivery/start", self.show_delivery_status,
                         json=payload, busy="正在启动投递…")

        self.prepare_profile(begin)

    def stop_delivery(self):
        self.request("delivery-command", "POST", "/api/delivery/stop", self.show_delivery_status)

    def load_delivery_status(self):
        self.request("delivery-status", "GET", "/api/delivery/status", self.show_delivery_status)

    def show_delivery_status(self, data):
        was_running = self.delivery_running
        self.delivery_running = data.get("running", False)
        self.start_delivery_button.setEnabled(not self.delivery_running)
        self.stop_delivery_button.setEnabled(self.delivery_running)
        if self.delivery_running and data.get("source") in DELIVERY_SOURCES.values():
            self.job_source.set(next(name for name, code in DELIVERY_SOURCES.items() if code == data["source"]))
        self.job_source_select.setEnabled(not self.delivery_running)
        self.delivery_source_changed()
        counts = f"已处理 {data.get('processed', 0)} · 已投递 {data.get('applied', 0)} · 跳过 {data.get('skipped', 0)} · 失败 {data.get('failed', 0)}"
        message = data.get("message", "")
        if self.delivery_running:
            if data.get("stage") == "waiting":
                message += f" · 剩余 {data.get('wait_remaining_seconds', 0)} 秒"
            else:
                message += f" · 已用时 {data.get('stage_elapsed_seconds', 0)} 秒"
        self.delivery_progress.set(f"{message}\n{counts}")
        if self.delivery_running or was_running:
            self.notice.set(message)
        keywords = data.get("keywords", [])
        if keywords and DELIVERY_SOURCES.get(self.job_source.get()) == "direction":
            self.delivery_directions.set("本轮自动方向：" + "、".join(keywords))
        if self.job_filter.get() == "本次结果":
            self.render_jobs(data.get("results", []))

    def selected_job(self):
        selection = self.job_tree.selection()
        return self.jobs.get(selection[0]) if selection else None

    def show_job(self, event=None):
        job = self.selected_job() or {}
        try:
            match = json.loads(job.get("score_detail") or "{}")
        except (ValueError, TypeError):
            match = {}
        reason = job.get("delivery_reason") or match.get("delivery", {}).get("reason", "")
        parts = [reason, match.get("reason", "")]
        if match.get("resume_evidence"):
            parts.append("简历依据\n" + "\n".join(match["resume_evidence"]))
        if match.get("job_evidence"):
            parts.append("岗位要求依据\n" + "\n".join(match["job_evidence"]))
        if match.get("gaps"):
            parts.append("差距：" + "；".join(match["gaps"]))
        if match.get("screening_risks"):
            parts.append("招聘筛选风险（与核心能力分开）\n" + "\n".join(match["screening_risks"]))
        if match.get("uncertainties"):
            parts.append("待确认事项\n" + "\n".join(match["uncertainties"]))
        if job.get("description"):
            parts.append("职位介绍\n" + job["description"])
        set_text(self.job_details, "\n\n".join(p for p in parts if p) or ("等待岗位详情" if job else "请选择一条投递结果，查看匹配依据和职位介绍"), readonly=True)

    def open_job(self):
        job = self.selected_job() or {}
        url = job.get("job_url") or ""
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname in {"www.zhipin.com", "zhipin.com"}:
            QApplication.clipboard().setText(url)
            self.notice.set("岗位原页链接已复制")
        else:
            self.notice.set("请选择具有有效 BOSS 网址的岗位")

    def apply_job(self):
        job = self.selected_job()
        if not job or not job.get("job_url"):
            self.notice.set("请选择可投递的岗位")
            return
        if "job-action" in self.pending:
            return
        if not self.confirm(f"向 {job['company']} 的「{job['job_title']}」发起沟通？"):
            return
        self.request("job-action", "POST", "/api/jobs/apply", self.job_action_done,
                     json={"job_url": job["job_url"]}, busy="正在投递…")

    def score_job(self):
        self.change_job("score", "正在评分…")

    def skip_job(self):
        self.change_job("skip", "正在跳过岗位…")

    def change_job(self, action, busy):
        job = self.selected_job()
        if not job:
            self.notice.set("请先选择岗位")
            return
        self.request("job-action", "POST", f"/api/jobs/{job['id']}/{action}", self.job_action_done, busy=busy)

    def job_action_done(self, data):
        self.notice.set(data.get("message") or "岗位记录已更新")
        self.load_jobs()
        self.load_status()

    def load_chats(self):
        def render(data):
            populate(self.chat_tree, [(c["id"], (c.get("hr_name"), "\n".join((
                c.get("job_title") or "岗位待同步", c.get("hr_company") or "公司待同步",
            )))) for c in data["conversations"]])
            if not self.active_chat and data["conversations"]:
                self.chat_tree.selection_set(str(data["conversations"][0]["id"]))
                self.select_chat()
            elif self.active_chat and not self.chat_tree.exists(self.active_chat):
                self.select_chat()

        self.request("chats", "GET", "/api/conversations?incoming_only=true", render)

    def select_chat(self, event=None):
        selected = self.chat_tree.selection()
        active = selected[0] if selected else ""
        if active == self.active_chat:
            return
        if self.active_chat:
            self.drafts[self.active_chat] = text_value(self.reply)
        self.active_chat = active
        self.chat_title.set("正在读取会话" if active else "请选择会话")
        self.chat_job.set("岗位信息待同步")
        self.chat_job_meta.set("")
        self.transcript.clear()
        set_text(self.reply, self.drafts.get(active, ""))
        if active:
            self.load_chat_detail(active)
        else:
            self.chat_title.set("请选择会话")

    def load_chat_detail(self, chat_id):
        if chat_id:
            self.request(f"chat-{chat_id}", "GET", f"/api/conversations/{chat_id}",
                         lambda data: self.show_messages(chat_id, data))

    def show_messages(self, chat_id, data):
        messages = data.get("messages", [])
        self.chat_messages[chat_id] = messages
        attempt = self.chat_sends.get(chat_id)
        if attempt and attempt["baseline"] is not None:
            matching = [m for m in messages if m.get("sender") == "me"
                        and (m.get("content") or "").strip() == attempt["text"]]
            if len(matching) > attempt["baseline"] and matching[-1].get("delivery_status") in {"已发送", "送达", "已读", "未读"}:
                self.confirm_chat_send(chat_id, attempt)
        if self.active_chat != chat_id:
            return
        conv = data.get("conversation") or {}
        if conv:
            self.chat_title.set(" · ".join(filter(None, (conv.get("hr_name"), conv.get("hr_company")))))
            self.chat_job.set("当前岗位：" + (conv.get("job_title") or "待同步"))
            self.chat_job_meta.set(" · ".join(filter(None, (conv.get("salary"), conv.get("city")))))
            self.chat_job.widget.setToolTip(conv.get("job_url") or "")
        self.transcript.set_messages(messages, data.get("actions", []))

    def sync_chat(self):
        chat = self.active_chat
        if not chat:
            self.notice.set("请先选择会话")
            return
        def done(data):
            self.show_messages(chat, data)
            self.load_chats()
            self.notice.set(data.get("message") or "会话已同步")

        self.request("chat-sync", "POST", f"/api/conversations/{chat}/sync", done, busy="正在同步会话…")

    def generate_draft(self):
        chat = self.active_chat
        if not chat:
            self.notice.set("请先选择会话")
            return
        old = text_value(self.reply)

        def done(data):
            current = text_value(self.reply) if self.active_chat == chat else self.drafts.get(chat, "")
            if current != old:
                self.notice.set("草稿生成期间回复已修改，请再次生成草稿。")
                return
            self.drafts[chat] = data["reply"]
            if self.active_chat == chat:
                set_text(self.reply, data["reply"])
                self.reply.focus_set()
            self.notice.set("回复草稿已生成")

        self.request("draft", "POST", f"/api/career/conversations/{chat}/draft", done, busy="正在生成回复草稿…")

    def send_chat(self):
        chat, text = self.active_chat, text_value(self.reply).strip()
        if not chat or not text:
            self.notice.set("请选择会话并填写消息")
            return
        if "chat-send" in self.pending:
            return
        if not self.confirm(f"向「{self.chat_title.get()}」发送当前消息？"):
            return

        attempt = {"text": text, "confirmed": False, "baseline": None}
        if chat in self.chat_messages:
            attempt["baseline"] = sum(m.get("sender") == "me" and (m.get("content") or "").strip() == text
                                      for m in self.chat_messages[chat])
        self.chat_sends[chat] = attempt

        def done(data):
            if data.get("browser_sent"):
                self.confirm_chat_send(chat, attempt)
            self.notice.set("消息已发出" if attempt["confirmed"] else "发送结果待确认，草稿已保留，请同步查看会话")
            self.load_chat_detail(chat)

        def failed(exc):
            self.notice.set("消息已发出" if attempt["confirmed"] else f"{exc}；草稿已保留，后续确认送达会自动清空")
            self.load_chat_detail(chat)

        self.request("chat-send", "POST", f"/api/conversations/{chat}/send", done,
                     json={"content": text}, busy="正在发送消息…", on_error=failed)

    def confirm_chat_send(self, chat, attempt):
        attempt["confirmed"] = True
        if self.chat_sends.get(chat) is attempt:
            self.chat_sends.pop(chat, None)
        if self.drafts.get(chat, "").strip() == attempt["text"]:
            self.drafts.pop(chat, None)
        if self.active_chat == chat and text_value(self.reply).strip() == attempt["text"]:
            set_text(self.reply, "")
        self.notice.set("消息已发出")

    def chat_action(self, action, title):
        chat = self.active_chat
        if not chat:
            self.notice.set("请先选择会话")
            return
        if "chat-send" in self.pending:
            return
        if self.confirm(f"在「{self.chat_title.get()}」会话中执行「{title}」？"):
            self.request("chat-send", "POST", f"/api/career/conversations/{chat}/action",
                         lambda data: self.notice.set(data.get("message") or title), json={"action": action})

    def load_settings(self, data):
        settings = data["settings"]
        if not self.delivery_running:
            source = settings.get("delivery_source", "direction")
            self.job_source.set(next((name for name, code in DELIVERY_SOURCES.items() if code == source), "按简历方向搜索"))
            self.delivery_source_changed()
        self.api_url.set(settings.get("ai_base_url") or "")
        self.api_model.set(settings.get("ai_model") or "")
        self.api_key_configured = settings.get("ai_key_configured") == "true"
        self.update_api_key_hint()
        self.min_score.set(settings.get("auto_apply_threshold", "70"))
        self.daily_limit.set(settings.get("daily_apply_limit", str(DEFAULT_DAILY_APPLY_LIMIT)))
        self.boss_resume_name.set(settings.get("boss_resume_name", ""))
        for key, control in self.communication_flags.items():
            control.set(settings.get(key, DEFAULT_SETTINGS.get(key, "false")) == "true")
        self.saved_communication = self.communication_payload()
        self.communication_save_failed = False
        self.communication_settings_changed()

    def save_delivery_settings(self):
        try:
            minimum, limit = int(self.min_score.get()), int(self.daily_limit.get())
        except ValueError:
            self.notice.set("最低匹配分和每日投递上限需要填写整数")
            return
        if not 0 <= minimum <= 100 or not 1 <= limit <= MAX_DAILY_APPLY_LIMIT:
            self.notice.set(f"最低匹配分应为 0–100，每日投递上限应为 1–{MAX_DAILY_APPLY_LIMIT}；修改尚未保存")
            return
        self.request("delivery-settings-write", "PUT", "/api/settings",
                     lambda _: self.notice.set(f"投递规则已保存，每日上限 {limit}；再次点击「开始投递」即可按新上限继续"),
                     json={"auto_apply_threshold": str(minimum), "daily_apply_limit": str(limit)})

    def communication_payload(self):
        return {"boss_resume_name": self.boss_resume_name.get().strip(),
                **{key: "true" if control.get() else "false"
                   for key, control in self.communication_flags.items()}}

    def communication_settings_changed(self, *_args):
        saved = self.saved_communication
        if saved is None:
            message = "勾选后点击「保存沟通设置」，再开始监控。"
        else:
            dirty = saved != self.communication_payload()
            state = "保存失败，修改尚未生效。" if self.communication_save_failed else "有修改，尚未保存。" if dirty else "沟通设置已保存。"
            enabled = [title for key, title in (("auto_send_resume_enabled", "简历附件"),
                       ("auto_exchange_wechat_enabled", "微信"), ("auto_exchange_phone_enabled", "电话"),
                       ("auto_accept_location_enabled", "接受工作地点"))
                       if saved.get(key) == "true"]
            message = state + "当前生效的自动动作：" + ("、".join(enabled) if enabled else "全部关闭") + "。"
        if not self.monitor_running or self.monitor_paused:
            message += "\n监控未运行，请在「招聘沟通」点击「开始监控」。"
        else:
            message += "\n监控运行中，按已保存的开关处理请求；未发送的简历和待接受的工作地点也会补查。"
        self.communication_settings_status.set(message)

    def save_communication_settings(self):
        payload = self.communication_payload()

        def saved(_data):
            self.saved_communication = payload
            self.communication_save_failed = False
            self.communication_settings_changed()
            self.notice.set("沟通设置已保存" if self.monitor_running and not self.monitor_paused
                            else "沟通设置已保存；请在「招聘沟通」点击「开始监控」")

        def failed(_error):
            self.communication_save_failed = True
            self.communication_settings_changed()

        self.request("communication-settings-write", "PUT", "/api/settings",
                     saved, on_error=failed, json=payload)

    def update_api_key_hint(self):
        self.api_key.widget.setPlaceholderText("已保存，点击右侧小眼睛查看" if self.api_key_configured else "输入 API Key")
        self.key_status.set("密钥已保存，点击小眼睛可查看；留空时沿用。" if self.api_key_configured else "尚未保存密钥")

    def toggle_api_key_visibility(self, visible):
        self.api_key_reveal_generation += 1
        generation = self.api_key_reveal_generation
        field = self.api_key.widget
        field.setEchoMode(field.EchoMode.Normal if visible else field.EchoMode.Password)
        title = "隐藏 API Key" if visible else "显示 API Key"
        self.api_key_visibility_action.setText(title)
        self.api_key_visibility_action.setToolTip(title)
        self.api_key_visibility_action.setIcon(icon("eye-off" if visible else "eye", size=18))
        if not visible:
            if self.revealed_api_key and field.text() == self.revealed_api_key:
                field.clear()
            self.revealed_api_key = ""
            return
        if field.text() or not self.api_key_configured:
            return
        if not self.ready:
            self.api_key_visibility_action.setChecked(False)
            return

        def revealed(data):
            # 已关闭小眼睛、开始输入新值或保存了设置时，不让旧回执覆盖当前输入。
            if generation != self.api_key_reveal_generation or not self.api_key_visibility_action.isChecked() or field.text():
                return
            self.revealed_api_key = data.get("api_key") or ""
            field.setText(self.revealed_api_key)

        def failed(_error):
            if generation == self.api_key_reveal_generation:
                self.api_key_visibility_action.setChecked(False)
                self.notice.set("读取已保存的密钥失败，请重试")

        self.request(f"api-key-reveal-{generation}", "POST", "/api/settings/ai-key/reveal", revealed, on_error=failed)

    def save_settings(self):
        body = {"ai_base_url": self.api_url.get().strip(), "ai_model": self.api_model.get().strip()}
        entered = self.api_key.get().strip()
        if entered and entered != self.revealed_api_key:
            body["ai_api_key"] = entered

        def saved(_):
            if entered and self.api_key.get().strip() == entered:
                self.api_key.set("")
            if entered:
                self.api_key_configured = True
            self.api_key_reveal_generation += 1
            self.api_key_visibility_action.setChecked(False)
            self.revealed_api_key = ""
            self.update_api_key_hint()
            self.notice.set("模型配置已保存")

        self.request("settings-write", "PUT", "/api/settings", saved, json=body)

    def test_model(self):
        self.request("model-test", "POST", "/api/career/model/test",
                     lambda data: self.notice.set(f"模型连接成功 · {data['model']}"), busy="正在测试模型连接…")

    def closeEvent(self, event):
        if self.exit_ready:
            event.accept()
            return
        event.ignore()
        if self.closing:
            return
        self.closing = True
        self.timer.stop()
        self.login_preview.close()
        self.notice.set("正在退出并关闭助手浏览器…")
        self.setEnabled(False)
        self.backend.stop()
        self.close_deadline = time.monotonic() + 10
        self.finish_close()

    def finish_close(self):
        if not self.backend.thread.is_alive() or time.monotonic() >= self.close_deadline:
            self.exit_ready = True
            self.close()
        else:
            QTimer.singleShot(70, self.finish_close)


def main():
    configure_frozen_runtime()
    app = QApplication(sys.argv)
    app.setApplicationName(TITLE)
    app.setOrganizationName("BossJobAssistant")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    window = DesktopApp(DesktopBackend())
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
