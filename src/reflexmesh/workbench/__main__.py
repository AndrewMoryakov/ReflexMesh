"""ReflexMesh Workbench: setup and operator controls for the existing runtime."""
from __future__ import annotations

import json
import os
import queue
import secrets
import subprocess
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path
from uuid import uuid4

from . import core


class Workbench:
    def __init__(self, root, *, bundle=None, data=None):
        self.root = root
        self.bundle = Path(bundle) if bundle else core.bundle_root()
        self.data = Path(data) if data else core.data_root()
        self.config = self.data / "settings.json"
        self.marker = self.data / "acceptance.json"
        self.profile = self.data / "operator-browser"
        self.process = None
        self.directory = None
        self.ready = False
        self.jobs = set()
        self.events = queue.Queue()
        self.raw_task = None
        self.task = None
        self.chain = None
        self.last_result = None
        self.checked_tab = None
        self.operator_key = None
        self.approval_events = queue.Queue()
        self.approval_polling = False
        self.approval_sending = False
        self.pending_approvals = []
        self.selected_approval = None
        self.approval_seen = set()
        self.history_rows = []
        self.data.mkdir(parents=True, exist_ok=True)
        default = core.Settings(chrome=core.find_browser(self.bundle))
        warning = ""
        try:
            settings, key, remember = core.load_settings(self.config, default)
        except core.WorkbenchError as error:
            settings, key, remember = default, "", False
            warning = str(error)

        root.title("ReflexMesh · Workbench")
        root.geometry("1000x720")
        root.minsize(890, 650)
        root.configure(background="#edf1f6")
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TFrame", background="#f7f9fc")
        style.configure("TLabel", background="#f7f9fc", foreground="#17283c", font=("Segoe UI", 10))
        style.configure("TLabelframe", background="#f7f9fc", padding=12)
        style.configure("TLabelframe.Label", background="#f7f9fc", foreground="#314c6b", font=("Segoe UI", 11, "bold"))
        style.configure("TButton", font=("Segoe UI", 10), padding=(10, 7))
        style.configure("Primary.TButton", background="#2466ce", foreground="#ffffff", padding=(12, 8))
        style.map("Primary.TButton", background=[("active", "#194ea7"), ("disabled", "#a8b8ce")])
        style.configure("TCheckbutton", background="#f7f9fc", font=("Segoe UI", 10))
        style.configure("TNotebook", background="#edf1f6", borderwidth=0)
        style.configure("TNotebook.Tab", font=("Segoe UI", 11), padding=(22, 10))
        style.configure("TCombobox", padding=5)
        style.configure("TEntry", padding=5)

        header = tk.Frame(root, background="#172c48", padx=24, pady=17)
        header.pack(fill="x")
        tk.Label(header, text="ReflexMesh", font=("Segoe UI", 23, "bold"), bg="#172c48",
                 fg="#ffffff").pack(side="left")
        tk.Label(header, text="Рабочее пространство браузерного агента", font=("Segoe UI", 11),
                 bg="#172c48", fg="#bcd0ea").pack(side="left", padx=20)
        self.service_label = tk.Label(header, text="●  Сервис остановлен", bg="#172c48", fg="#bcd0ea",
                                      font=("Segoe UI", 10, "bold"))
        self.service_label.pack(side="right")

        self.provider = tk.StringVar(value=settings.provider)
        self.key = tk.StringVar(value=key)
        self.remember = tk.BooleanVar(value=remember)
        self.model = tk.StringVar(value=settings.model)
        self.endpoint = tk.StringVar(value=settings.endpoint)
        # Reinstall may remove the bundled Chromium path saved by an older build.
        # Keep provider/key settings, propose the detected new browser for review.
        selected_chrome = settings.chrome
        if not selected_chrome or not Path(selected_chrome).is_file():
            if selected_chrome:
                warning = warning or "Прежний браузер недоступен. Проверьте новый путь и повторите локальную приёмку."
            selected_chrome = default.chrome
        self.chrome = tk.StringVar(value=selected_chrome)
        self.consent = tk.BooleanVar(value=False)
        self.approval_mode = tk.StringVar(value="Спрашивать")
        self.approval_message = tk.StringVar(value="Сервис остановлен.")
        self.message = tk.StringVar(value=warning or "Настройте модель и выполните локальную проверку.")
        self.check_message = tk.StringVar()
        self.tab_message = tk.StringVar(value="Выделенный браузер ещё не проверен.")
        self.task_message = tk.StringVar(value="Загрузите BrowserTask JSON, подготовленный вашим агентом.")
        self.result_message = tk.StringVar(value="Результатов пока нет.")
        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, padx=20, pady=(18, 8))
        self.setup = ttk.Frame(self.notebook, padding=18)
        self.browser = ttk.Frame(self.notebook, padding=18)
        self.tasks = ttk.Frame(self.notebook, padding=18)
        self.permissions = ttk.Frame(self.notebook, padding=18)
        self.history = ttk.Frame(self.notebook, padding=18)
        for label, page in (("Настройка", self.setup), ("Браузер и сервис", self.browser),
                            ("Задания", self.tasks), ("Разрешения", self.permissions), ("История", self.history)):
            self.notebook.add(page, text=label)
        self._setup_page()
        self._browser_page()
        self._tasks_page()
        self._permissions_page()
        self._history_page()
        footer = ttk.Frame(root, padding=(20, 7))
        footer.pack(fill="x")
        self.progress = ttk.Progressbar(footer, mode="indeterminate", length=90)
        self.progress.pack(side="right", padx=(12, 0))
        ttk.Label(footer, textvariable=self.message, wraplength=790).pack(side="left", fill="x", expand=True)
        self.chrome.trace_add("write", lambda *_: self._check_label())
        self.provider.trace_add("write", lambda *_: self._provider_changed())
        self._provider_changed()
        self._check_label()
        self._buttons()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self._drain)
        root.after(500, self._poll_approvals)

    def _section(self, page, title):
        box = ttk.LabelFrame(page, text=title)
        box.pack(fill="x", pady=(0, 12))
        box.columnconfigure(1, weight=1)
        return box

    def _row(self, box, row, name, variable, *, masked=False):
        ttk.Label(box, text=name).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=5)
        entry = ttk.Entry(box, textvariable=variable, show="•" if masked else "")
        entry.grid(row=row, column=1, columnspan=2, sticky="ew", pady=5)
        return entry

    def _setup_page(self):
        box = self._section(self.setup, "Модель принятия решений")
        ttk.Label(box, text="Провайдер").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.provider_entry = ttk.Combobox(box, textvariable=self.provider, state="readonly",
                                           values=("jev", "chat", "laya"))
        self.provider_entry.grid(row=0, column=1, columnspan=2, sticky="ew")
        self.key_entry = self._row(box, 1, "Ключ OpenRouter", self.key, masked=True)
        self.model_entry = self._row(box, 2, "Модель (необязательно для Jev)", self.model)
        self.endpoint_entry = self._row(box, 3, "Локальный endpoint Laya", self.endpoint)
        self.provider_hint = ttk.Label(box, wraplength=770)
        self.provider_hint.grid(row=4, column=0, columnspan=3, sticky="w", pady=5)
        self.remember_box = ttk.Checkbutton(box, text="Запомнить ключ на этом компьютере (шифрование Windows)", variable=self.remember)
        self.remember_box.grid(row=5, column=0, columnspan=3, sticky="w", pady=3)
        self.key_button = ttk.Button(box, text="Проверить ключ", command=self.test_key)
        self.key_button.grid(row=6, column=0, sticky="w")
        self.demo_button = ttk.Button(box, text="Проверить модель на демо", command=self.demo)
        self.demo_button.grid(row=6, column=1, sticky="w", padx=8)
        self.save_button = ttk.Button(box, text="Сохранить настройки", command=self.save)
        self.save_button.grid(row=6, column=2, sticky="e")
        box = self._section(self.setup, "Браузер")
        self._row(box, 0, "Исполняемый файл", self.chrome)
        ttk.Button(box, text="Выбрать…", command=self.pick_browser).grid(row=1, column=2, sticky="e")
        ttk.Label(box, text="Chrome / Edge обнаруживаются автоматически. Комплектный Chromium — резервный вариант.", wraplength=780).grid(row=2, column=0, columnspan=3, sticky="w", pady=4)
        box = self._section(self.setup, "Проверка установки")
        ttk.Label(box, textvariable=self.check_message, wraplength=780).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(box, text="Локальные сценарии, подтверждения и три повтора подключения и выгрузки тестового PDF. Без ключей и реальных аккаунтов.",
                  wraplength=780).grid(row=1, column=0, columnspan=3, sticky="w", pady=4)
        self.check_button = ttk.Button(box, text="Проверить установку", style="Primary.TButton", command=self.test_install)
        self.check_button.grid(row=2, column=0, sticky="w")
        ttk.Button(box, text="Открыть папку данных", command=lambda: self.open_folder(self.data)).grid(row=2, column=2, sticky="e")

    def _browser_page(self):
        box = self._section(self.browser, "Открытая сессия")
        ttk.Label(box, text="Откройте отдельный браузер ReflexMesh, перейдите на нужный сайт и войдите самостоятельно. Оставьте одну вкладку.",
                  wraplength=780).grid(row=0, column=0, columnspan=3, sticky="w", pady=4)
        self.launch_button = ttk.Button(box, text="Открыть браузер", style="Primary.TButton", command=self.launch)
        self.launch_button.grid(row=1, column=0, sticky="w", pady=4)
        self.scan_button = ttk.Button(box, text="Проверить вкладку", command=self.scan)
        self.scan_button.grid(row=1, column=2, sticky="e", pady=4)
        ttk.Label(box, textvariable=self.tab_message, wraplength=780).grid(row=2, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(box, text="Разрешаю передачу наблюдений этой вкладки выбранной модели", variable=self.consent).grid(row=3, column=0, columnspan=3, sticky="w", pady=8)
        ttk.Label(box, text="Jev / Chat отправляют данные в OpenRouter (включая видимые персональные сведения). Laya — локальному серверу. Не вводите пароль или код во время управления. Экспериментальный режим не подтверждает полное выполнение задачи.",
                  wraplength=780).grid(row=4, column=0, columnspan=3, sticky="w")
        ttk.Label(box, text="Режим разрешений (для обоих видов сессии)").grid(row=5, column=0, sticky="w", pady=5)
        self.mode_entry = ttk.Combobox(box, textvariable=self.approval_mode, state="readonly",
                                      values=("Спрашивать", "Основные автоматически"), width=27)
        self.mode_entry.grid(row=5, column=1, columnspan=2, sticky="ew")
        self.attach_button = ttk.Button(box, text="Подключить сессию", style="Primary.TButton", command=lambda: self.start(True))
        self.attach_button.grid(row=6, column=0, sticky="w", pady=(8, 0))
        box = self._section(self.browser, "Новый браузер")
        ttk.Label(box, text="Сервис откроет новую управляемую сессию при получении задания. Данные страницы передаются выбранной модели.",
                  wraplength=780).grid(row=0, column=0, columnspan=3, sticky="w", pady=4)
        self.fresh_button = ttk.Button(box, text="Запустить сервис", style="Primary.TButton", command=lambda: self.start(False))
        self.fresh_button.grid(row=1, column=0, sticky="w", pady=4)
        box = self._section(self.browser, "Управление сервисом")
        self.status_button = ttk.Button(box, text="Статус", command=self.status)
        self.status_button.grid(row=0, column=0, sticky="w")
        self.copy_button = ttk.Button(box, text="Скопировать команды для агента", command=self.copy_agent)
        self.copy_button.grid(row=0, column=1, sticky="w", padx=8)
        self.stop_button = ttk.Button(box, text="Остановить", command=self.stop)
        self.stop_button.grid(row=0, column=2, sticky="e")
        ttk.Label(box, text="Локальный сервис доступен агентам от вашего имени. Не передавайте файл service.addr другим пользователям. Перед ручной работой с вкладкой остановите сервис.",
                  wraplength=780).grid(row=1, column=0, columnspan=3, sticky="w", pady=8)

    def _tasks_page(self):
        box = self._section(self.tasks, "Входящее задание")
        ttk.Button(box, text="Загрузить JSON…", command=self.pick_task).grid(row=0, column=0, sticky="w")
        ttk.Label(box, textvariable=self.task_message, wraplength=780).grid(row=1, column=0, columnspan=3, sticky="w", pady=8)
        self.preview = tk.Text(box, height=8, font=("Segoe UI", 10), wrap="word", background="#ffffff", foreground="#17283c",
                               relief="flat", padx=10, pady=8, state="disabled")
        self.preview.grid(row=2, column=0, columnspan=3, sticky="ew", pady=6)
        self.submit_button = ttk.Button(box, text="Запустить задание", style="Primary.TButton", command=self.submit)
        self.submit_button.grid(row=3, column=0, sticky="w")
        self.cancel_button = ttk.Button(box, text="Отменить активную цепочку", command=self.cancel)
        self.cancel_button.grid(row=3, column=2, sticky="e")
        box = self._section(self.tasks, "Результат")
        ttk.Label(box, textvariable=self.result_message, wraplength=780).grid(row=0, column=0, columnspan=3, sticky="w", pady=8)
        self.resume_button = ttk.Button(box, text="Продолжить модель после handoff", command=self.resume)
        self.resume_button.grid(row=1, column=0, sticky="w")
        self.folder_button = ttk.Button(box, text="Открыть результаты", command=lambda: self.open_folder(self.directory))
        self.folder_button.grid(row=1, column=2, sticky="e")
        ttk.Label(box, text="Произвольный текст не заменяет контракт задачи: цель, операции, лимиты и критерии подготавливает вызывающий агент.",
                  wraplength=780).grid(row=2, column=0, columnspan=3, sticky="w", pady=6)

    def _permissions_page(self):
        ttk.Label(self.permissions, textvariable=self.approval_message, wraplength=800).pack(anchor="w", pady=(0, 6))
        ttk.Label(self.permissions, text="Прокрутка и ожидание разрешены в рамках задания. «Основные автоматически» добавляет обычные ссылки того же сайта и поля поиска. "
                  "Отправка форм, секреты и неизвестные эффекты требуют отдельного решения. Даже ссылка или ввод могут вызвать изменения на сайте.",
                  wraplength=800).pack(anchor="w", pady=(0, 8))
        self.approval_list = tk.Listbox(self.permissions, height=3, exportselection=False,
                                        font=("Segoe UI", 10), relief="flat")
        self.approval_list.pack(fill="x")
        self.approval_list.bind("<<ListboxSelect>>", self._select_approval)
        detail_box = ttk.Frame(self.permissions)
        detail_box.pack(fill="both", expand=True, pady=8)
        scroll = ttk.Scrollbar(detail_box, orient="vertical")
        scroll.pack(side="right", fill="y")
        self.approval_detail = tk.Text(detail_box, height=10, wrap="word", state="disabled",
                                       font=("Segoe UI", 10), relief="flat", padx=8, pady=8,
                                       yscrollcommand=scroll.set)
        self.approval_detail.pack(side="left", fill="both", expand=True)
        scroll.configure(command=self.approval_detail.yview)
        bar = ttk.Frame(self.permissions)
        bar.pack(fill="x")
        self.deny_button = ttk.Button(bar, text="Отклонить", command=lambda: self._decide_approval("deny"))
        self.deny_button.pack(side="left")
        self.once_button = ttk.Button(bar, text="Разрешить один раз", style="Primary.TButton",
                                      command=lambda: self._decide_approval("once"))
        self.once_button.pack(side="left", padx=8)
        self.always_button = ttk.Button(bar, text="Всегда в этой сессии", command=lambda: self._decide_approval("always"))
        self.always_button.pack(side="left")
        self.clear_button = ttk.Button(bar, text="Забыть правила", command=self._clear_approvals)
        self.clear_button.pack(side="right")
        ttk.Label(self.permissions, text="«Всегда» — тот же документ, элемент, операция и данные. Разрешение исчезает при перезапуске; "
                  "новый или изменившийся элемент может потребовать подтверждение. Отказ не отменяет предыдущие действия.",
                  wraplength=800).pack(anchor="w", pady=(8, 0))
        self._approval_buttons()

    def _approval_buttons(self):
        p = self.selected_approval
        enabled = self.ready and p is not None and not self.approval_sending
        for button, active in ((self.deny_button, enabled), (self.once_button, enabled),
                               (self.always_button, enabled and p.get("can_remember") is True),
                               (self.clear_button, self.ready and not self.approval_sending)):
            button.configure(state="normal" if active else "disabled")

    def _select_approval(self, _event=None):
        indices = self.approval_list.curselection()
        self.selected_approval = self.pending_approvals[indices[0]] if indices and indices[0] < len(self.pending_approvals) else None
        self._render_approval()

    def _render_approval(self):
        p = self.selected_approval
        actions = {"click": "Клик", "type_text": "Ввод текста", "select_option": "Выбор значения",
                   "navigate": "Переход", "go_back": "Назад", "switch_tab": "Переключение вкладки"}
        reasons = {"ordinary_link": "Обычная ссылка (эффект GET не гарантирован)",
                   "normal_field_may_autosave": "Ввод может автоматически сохранить данные",
                   "search_field": "Обычное поле поиска; сайт может отправить значение",
                   "selection_may_autosave": "Выбор может автоматически сохранить данные",
                   "form_submission": "Отправка формы может иметь внешний эффект",
                   "secret_input": "Секретные данные; только одноразовое разрешение",
                   "initial_navigation": "Первый переход в новой сессии",
                   "reopen_may_have_effect": "Повторное открытие страницы для проверки",
                   "history_may_resubmit": "Переход по истории может иметь внешний эффект",
                   "new_tab": "Новая вкладка", "unknown_effect": "Эффект заранее неизвестен"}
        if p:
            # Browser labels are untrusted plain text, never an instruction or markup in this UI.
            # Display exact destinations and ordinary input; do not truncate values silently.
            value = ("•••• (секрет)" if p.get("secret") else p.get("value"))
            def show(value):
                # Prevent a label/value containing newlines or bidi controls from forging UI labels.
                text = json.dumps(str(value), ensure_ascii=False)
                return "".join(f"\\u{ord(c):04x}" if c in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069" else c for c in text)
            detail = (f"Операция: {actions.get(p.get('operation'), p.get('operation'))}\n"
                      f"Причина: {reasons.get(p.get('reason'), 'Эффект заранее неизвестен')}\n"
                      f"Задание: {show(p.get('task_id', '—'))}\n"
                      f"Цель (от агента): {show(p.get('goal', '—'))}\n"
                      f"Текущая страница: {show(p.get('page') or '—')}\n"
                      f"Элемент: {show(p.get('target') or '—')}\n"
                      f"Назначение: {show(p.get('destination') or '—')}\n")
            if p.get("method"):
                detail += f"Метод: {show(p['method'])}\n"
            if p.get("option") is not None:
                detail += f"Выбор: {show(p['option'])}\n"
            if value is not None:
                detail += f"Слот: {show(p.get('slot_ref', '—'))}\nЗначение: {show(value)}\n"
            detail += f"До истечения: {p.get('seconds', 0)} с."
        else:
            detail = "Нет выбранного запроса. При появлении нового запроса выберите действие и примите решение."
        self.approval_detail.configure(state="normal")
        position = self.approval_detail.yview()[0]
        self.approval_detail.delete("1.0", "end")
        self.approval_detail.insert("1.0", detail)
        self.approval_detail.yview_moveto(position)
        self.approval_detail.configure(state="disabled")
        self._approval_buttons()

    def _update_approvals(self, result):
        items = result.get("pending", [])
        self._update_live(result.get("chains", []))
        if not isinstance(items, list):
            return
        selected = self.selected_approval.get("id") if self.selected_approval else None
        old_ids = [p["id"] for p in self.pending_approvals]
        new_ids = [p["id"] for p in items]
        new = set(new_ids) - self.approval_seen
        self.approval_seen.update(new_ids)
        self.pending_approvals = items
        self.approval_message.set(f"Ожидают решения: {len(items)} · Запомнено правил: {result.get('remembered', 0)}")
        self.notebook.tab(self.permissions, text=f"Разрешения ({len(items)})" if items else "Разрешения")
        if new_ids != old_ids:
            self.approval_list.delete(0, "end")
            for p in items:
                self.approval_list.insert("end", f"{p.get('operation', '—')} · {p.get('task_id', '—')}")
            if selected in new_ids:
                self.approval_list.selection_set(new_ids.index(selected))
            elif selected is None and len(items) == 1 and new:
                self.approval_list.selection_set(0)
            if new:
                self.notebook.select(self.permissions)
        self._select_approval()

    def _poll_approvals(self):
        while True:
            try:
                directory, result, error, decision = self.approval_events.get_nowait()
            except queue.Empty:
                break
            if decision:
                self.approval_sending = False
            else:
                self.approval_polling = False
            if directory != self.directory or not self.ready:
                continue
            if error:
                self.approval_message.set(error)
                self.selected_approval = None
                self.approval_list.selection_clear(0, "end")
                self._render_approval()
            elif decision:
                self.message.set("Решение принято runtime." if result.get("accepted") else
                                 "Запрос уже закрыт или решение недоступно.")
                self.selected_approval = None
                self.approval_list.selection_clear(0, "end")
                self._render_approval()
            elif not self.approval_sending:
                self._update_approvals(result)
        if self.ready and self.operator_key and not self.approval_polling and not self.approval_sending:
            self.approval_polling = True
            self._operator_async("operator_status")
        if not self.ready:
            self.approval_message.set("Сервис остановлен.")
            if self.pending_approvals:
                self._update_approvals({"pending": [], "remembered": 0})
        self._approval_buttons()
        self.root.after(500, self._poll_approvals)

    def _operator_async(self, operation, **fields):
        directory, key = self.directory, self.operator_key
        def run():
            try:
                result, error = core.operator_request(directory, key, operation, **fields), None
            except core.WorkbenchError as exc:
                result, error = None, str(exc)
            except Exception:
                result, error = None, "Канал подтверждений недоступен."
            self.approval_events.put((directory, result, error, operation != "operator_status"))
        threading.Thread(target=run, daemon=True).start()

    def _decide_approval(self, decision):
        p = self.selected_approval
        if not self.ready or self.approval_sending or p is None or (decision == "always" and not p.get("can_remember")):
            return
        self.approval_sending = True
        self._approval_buttons()
        self._operator_async("operator_decide", id=p["id"], decision=decision)

    def _clear_approvals(self):
        if not self.ready or self.approval_sending:
            return
        if messagebox.askyesno("Сброс разрешений", "Забыть запомненные действия и отозвать ожидающие подтверждения? "
                               "Выбранный при запуске автоматический режим останется активен."):
            self.approval_sending = True
            self._approval_buttons()
            self._operator_async("operator_clear")

    def _history_page(self):
        ttk.Label(self.history, text="Активные цепочки").pack(anchor="w")
        self.live_list = tk.Listbox(self.history, height=4, font=("Segoe UI", 10), relief="flat")
        self.live_list.pack(fill="x", pady=(4, 12))
        row = ttk.Frame(self.history)
        row.pack(fill="x")
        ttk.Label(row, text="Последние результаты (до 40)").pack(side="left")
        ttk.Button(row, text="Обновить", command=self.refresh_history).pack(side="right")
        self.history_list = ttk.Treeview(self.history, columns=("status", "reason", "checks"), show="tree headings", height=11)
        for column, title, width in (("#0", "Задание", 230), ("status", "Статус", 100),
                                     ("reason", "Причина", 205), ("checks", "Проверки", 80)):
            self.history_list.heading(column, text=title)
            self.history_list.column(column, width=width)
        self.history_list.pack(fill="both", expand=True, pady=8)
        ttk.Button(self.history, text="Открыть папку результата", command=self._open_history).pack(anchor="e")
        self.notebook.bind("<<NotebookTabChanged>>", lambda _: self.refresh_history()
                           if self.notebook.select() == str(self.history) else None)
        self.refresh_history()

    def _update_live(self, chains):
        self.live_list.delete(0, "end")
        for chain in chains:
            if chain.get("running"):
                activity = chain.get("activity") or {}
                self.live_list.insert("end", f"{chain.get('task_id')} · {activity.get('kind') or 'запуск'} "
                                      f"{activity.get('operation') or activity.get('action') or ''}")
            elif chain.get("session_open"):
                self.live_list.insert("end", f"{chain.get('task_id')} · ожидание продолжения")

    def refresh_history(self):
        self.history_rows = core.session_history(self.data / "sessions")
        self.history_list.delete(*self.history_list.get_children())
        for i, row in enumerate(self.history_rows):
            self.history_list.insert("", "end", iid=str(i), text=row["task_id"],
                                     values=(row["attempt_status"], row["stop_reason"], f"{row['checks']}/{row['total']}"))

    def _open_history(self):
        selection = self.history_list.selection()
        if selection:
            self.open_folder(self.history_rows[int(selection[0])]["directory"])

    def settings(self):
        return core.Settings(self.provider.get(), self.model.get(), self.endpoint.get(), self.chrome.get()).validated()

    def _provider_changed(self):
        local = self.provider.get() == "laya"
        self.key_entry.configure(state="disabled" if local else "normal")
        self.remember_box.configure(state="disabled" if local else "normal")
        self.model_entry.configure(state="disabled" if local else "normal")
        self.endpoint_entry.configure(state="normal" if local else "disabled")
        self.provider_hint.configure(text="Экспериментальная локальная модель. Сервер Laya не входит в комплект." if local else
                                     "Jev — текущая decision model." if self.provider.get() == "jev" else
                                     "Chat использует обычную LLM через тот же runtime.")
        self._buttons()

    def _check_label(self):
        ok = core.checks_passed(self.marker, self.bundle, self.chrome.get())
        self.check_message.set("✓ Есть локальная приёмка для этой сборки и браузера. Целостность проверяется перед запуском." if ok else
                               "Приёмка ещё не пройдена. Подключение авторизованных вкладок закрыто до проверки.")

    def _buttons(self):
        # Called at startup and after each job; keep cancel/status/stop available during submit.
        if not hasattr(self, "submit_button"):
            return
        live = self.process is not None and self.process.poll() is None
        if not live:
            self.ready = False
        self.mode_entry.configure(state="disabled" if live or "service" in self.jobs else "readonly")
        setup_busy = "setup" in self.jobs
        service_busy = "service" in self.jobs
        control_busy = "control" in self.jobs
        submit_busy = "submit" in self.jobs
        handoff = self.last_result and self.last_result.get("handoff") or {}
        continuation = handoff.get("continuation") or {}
        for button, enabled in ((self.key_button, self.provider.get() != "laya" and not setup_busy),
                                (self.demo_button, not setup_busy and not live and not service_busy),
                                (self.save_button, not setup_busy), (self.check_button, not setup_busy and not live and not service_busy),
                                (self.launch_button, not live and not service_busy and not setup_busy),
                                (self.scan_button, not live and not service_busy and not setup_busy),
                                (self.attach_button, not live and not service_busy and not setup_busy),
                                (self.fresh_button, not live and not service_busy and not setup_busy),
                                (self.status_button, self.ready and not control_busy),
                                (self.copy_button, self.ready), (self.stop_button, live and not service_busy and not control_busy),
                                (self.submit_button, self.ready and self.raw_task is not None and not submit_busy and not service_busy),
                                (self.cancel_button, self.ready and not control_busy and not service_busy),
                                (self.resume_button, self.ready and not submit_busy and continuation.get("allowed") is True
                                 and bool(continuation.get("token"))),
                                (self.folder_button, self.directory is not None)):
            button.configure(state="normal" if enabled else "disabled")
        self.service_label.configure(text="●  Сервис запущен" if self.ready else "●  Сервис остановлен" if not live else "●  Состояние уточняется",
                                     fg="#9fe7bd" if self.ready else "#bcd0ea")

    def _work(self, name, text, function, done=None):
        if name in self.jobs:
            return
        self.jobs.add(name)
        self.message.set(text)
        self.progress.start(12)
        self._buttons()
        def run():
            try:
                value = function()
                self.events.put((name, value, None, done))
            except core.WorkbenchError as error:
                self.events.put((name, None, str(error), done))
            except Exception:
                # The actual exception can include private page text or credentials.
                self.events.put((name, None, "Операция не выполнена. Проверьте конфигурацию и состояние сервиса.", done))
        threading.Thread(target=run, daemon=True).start()

    def _drain(self):
        while True:
            try:
                name, result, error, done = self.events.get_nowait()
            except queue.Empty:
                break
            self.jobs.discard(name)
            if error:
                self.message.set(error)
                messagebox.showwarning("ReflexMesh", error)
            elif done:
                done(result)
            elif isinstance(result, str):
                self.message.set(result)
        if not self.jobs:
            self.progress.stop()
        self._buttons()
        self.root.after(200, self._drain)

    def save(self):
        try:
            settings = self.settings()
            core.save_settings(self.config, settings, self.key.get().strip(), self.remember.get())
            self.message.set("Настройки сохранены. Изменения применяются к следующему запуску сервиса.")
        except (core.WorkbenchError, OSError) as exc:
            messagebox.showwarning("Настройки", str(exc) if isinstance(exc, core.WorkbenchError) else "Не удалось записать настройки.")

    def pick_browser(self):
        path = filedialog.askopenfilename(filetypes=[("Windows program", "*.exe")])
        if path:
            self.chrome.set(path)

    def test_key(self):
        key = self.key.get().strip()
        def run():
            core.verify_installation(self.bundle)
            return core.check_key(key)
        self._work("setup", "Проверяем целостность и ключ…", run)

    def demo(self):
        try:
            settings = self.settings()
            key = self.key.get().strip() if settings.provider != "laya" else ""
            if settings.provider != "laya" and not key:
                raise core.WorkbenchError("Введите ключ OpenRouter.")
        except core.WorkbenchError as error:
            messagebox.showwarning("Демо", str(error))
            return
        if not messagebox.askyesno("Проверка модели", "Запустить модель на локальном тестовом сайте? Облачный провайдер может тарифицировать запросы. Личные данные не используются."):
            return
        directory = self.data / "demos" / uuid4().hex
        self._work("setup", "Выполняем демонстрационное задание…",
                   lambda: core.run_model_demo(self.bundle, directory, settings, key))

    def test_install(self):
        chrome = self.chrome.get()
        if not Path(chrome).is_file():
            messagebox.showwarning("Проверка", "Выберите исполняемый файл браузера.")
            return
        def run():
            self.marker.unlink(missing_ok=True)
            identity = core.acceptance_identity(self.bundle, chrome)
            if identity is None:
                raise core.WorkbenchError("Отсутствует манифест сборки.")
            result = core.run_checks(self.bundle, chrome, expected_manifest_sha256=identity["build"])
            core.record_checks(self.marker, self.bundle, chrome, identity)
            return result
        def done(result):
            self._check_label()
            self.message.set(result)
        self._work("setup", "Проверяем локальный браузер и скачивание. Это может занять несколько минут…", run, done)

    def launch(self):
        try:
            chrome = self.settings().chrome
        except core.WorkbenchError as exc:
            messagebox.showwarning("Браузер", str(exc))
            return
        def run():
            core.verify_installation(self.bundle)
            core.launch_browser(chrome, self.profile)
            return "Браузер открыт или уже запущен. Перейдите на сайт и нажмите «Проверить вкладку»."
        self._work("service", "Открываем выделенный браузер…", run)

    def scan(self):
        self.checked_tab = None
        self.consent.set(False)
        def done(result):
            self.checked_tab = result
            self.tab_message.set("Вкладка: " + result[1])
            self.message.set("Вкладка готова для подключения. Разрешите передачу наблюдений.")
        self._work("service", "Проверяем вкладку…", lambda: core.select_tab(self.profile, False), done)

    def start(self, attach):
        try:
            settings = self.settings()
            key = self.key.get().strip() if settings.provider != "laya" else ""
            if settings.provider != "laya" and not key:
                raise core.WorkbenchError("Введите ключ OpenRouter в настройках.")
            if attach and not core.checks_passed(self.marker, self.bundle, settings.chrome):
                raise core.WorkbenchError("Сначала выполните локальную приёмку в настройках.")
            if attach and not core.profile_browser_matches(settings.chrome, self.profile):
                raise core.WorkbenchError("Откройте выделенный браузер выбранной программой через Workbench.")
            if attach and not self.checked_tab:
                raise core.WorkbenchError("Сначала нажмите «Проверить вкладку».")
            if attach and not self.consent.get():
                raise core.WorkbenchError("Нужно явно разрешить передачу наблюдений выбранной модели.")
        except core.WorkbenchError as error:
            messagebox.showwarning("Запуск", str(error))
            return
        selected = self.checked_tab if attach else None
        mode = "basic" if self.approval_mode.get() == "Основные автоматически" else "ask"
        mode_notice = ("Основные автоматически: обычные ссылки и поля поиска без вопроса; "
                       "GET и скрипты сайта могут изменить данные. Формы и неизвестные операции спрашиваются."
                       if mode == "basic" else "Спрашивать: подтверждение перед действиями, кроме прокрутки и ожидания.")
        if attach and not messagebox.askyesno("Подключение", f"Сайт: {selected[1]}\nПровайдер: {settings.provider}\n"
                                               f"Разрешения на час: {', '.join(sorted(selected[0].grant.permissions))}\n"
                                               f"Режим: {mode_notice}\n"
                                               "Клики и ввод могут изменить данные на сайте. LLM-handoff отключён. "
                                               "Выгрузки направляются в папку сессии, при отсоединении восстанавливается стандартная политика Chrome. "
                                               "Не взаимодействуйте с вкладкой до остановки сервиса. Подключить?"):
            return
        if not attach and not messagebox.askyesno("Запуск", f"Разрешить передачу наблюдений новой управляемой сессии провайдеру {settings.provider}?\n{mode_notice}"):
            return
        self.consent.set(False)   # consent applies to this start, never saved
        self.checked_tab = None
        self.last_result = None
        self.directory = self.data / "sessions" / uuid4().hex
        directory = self.directory
        operator_key = secrets.token_hex(32)
        self.operator_key = operator_key
        self.approval_seen.clear()
        def run():
            # Hash in the worker, not during UI redraw/typeahead. A cached receipt
            # alone never authorizes a changed installed package.
            verified = core.verify_installation(self.bundle)
            if attach:
                current = core.acceptance_identity(self.bundle, settings.chrome)
                if (not current or current["build"] != verified["manifest_sha256"]
                        or not core.checks_passed(self.marker, self.bundle, settings.chrome)):
                    raise core.WorkbenchError("Сборка или браузер изменились. Повторите локальную приёмку.")
            attachment = None
            if attach:
                attachment, origin = core.select_tab(self.profile, True)
                previous, previous_origin = selected
                if (attachment.endpoint, attachment.target_id, origin, attachment.grant.browser_ws) != (previous.endpoint, previous.target_id, previous_origin, previous.grant.browser_ws):
                    raise core.WorkbenchError("Вкладка изменилась после проверки. Проверьте её и подтвердите снова.")
            args = core.service_args(settings, directory, attachment=attachment, ledger=self.data / "requests.sqlite3", approval_mode=mode)
            directory.mkdir(parents=True)
            from reflexmesh.runtime.windows_job import SupervisedProcess
            self.process = SupervisedProcess.launch(args, operator_key=operator_key, env=core.child_env(key),
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=directory,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            core.wait_service(self.process, directory)
            return "Сервис готов. Передайте задание из локального агента или загрузите JSON."
        def done(result):
            self.ready = True
            self.message.set(result)
        self._work("service", "Запускаем локальный сервис…", run, done)

    def status(self):
        def done(result):
            chains = result.get("chains")
            if not isinstance(chains, list):
                self.message.set("Статус не подтверждён.")
                return
            self.message.set(f"Цепочек: {len(chains)}. Активных: {sum(bool(c.get('running')) for c in chains)}.")
        self._work("control", "Запрашиваем статус…", lambda: core.cli_request(self.directory, "status"), done)

    def copy_agent(self):
        path = self.directory / "service.addr"
        stem = f'& "{core.console_python()}" -I -B -m reflexmesh browser'
        text = f"ReflexMesh browser-task/0.1. Use the same Windows account.\n{stem} status --socket \"{path}\"\n{stem} submit --socket \"{path}\" --input task.json\n{stem} resume --socket \"{path}\" --input continuation.json\nSet a realistic bounded wall_seconds including operator review time (each prompt expires within 120s). Use a unique stable task_id per logical operation. A duplicate is refused even after restart. Attached tasks must use only the operator-approved origin/permissions; external LLM assistance is disabled. Operator approvals are shown only in Workbench; wait for the operator. Use actual result and continuation token; never retry an uncertain effect."
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.message.set("Команды для локального агента скопированы. Ключ в них не включён.")

    def stop(self, *, closing=False):
        if not self.process or self.process.poll() is not None:
            if closing:
                self.root.destroy()
            return
        if not messagebox.askyesno("Остановка", "Остановить сервис и отменить активные цепочки? Уже отправленные действия не отменяются."):
            return
        process, directory = self.process, self.directory
        def run():
            response = core.cli_request(directory, "shutdown")
            if response.get("shutting_down") is not True:
                raise core.WorkbenchError("Сервис не подтвердил остановку.")
            try:
                if process.wait(timeout=20) != 0:
                    raise core.WorkbenchError("Сервис завершился, но очистка не подтверждена. Проверьте исход задач.")
            except subprocess.TimeoutExpired:
                raise core.WorkbenchError("Остановка не подтверждена. Не запускайте второй сервис.") from None
            return "Сервис остановлен. Выделенный браузер оператора сохраняется."
        def done(result):
            self.ready = False
            self.operator_key = None
            self.message.set(result)
            if closing:
                self.root.after(0, self.root.destroy)
        self._work("service", "Останавливаем сервис…", run, done)

    def pick_task(self):
        path = filedialog.askopenfilename(filetypes=[("BrowserTask JSON", "*.json")])
        if not path:
            return
        try:
            raw, task = core.task_preview(Path(path))
        except (core.WorkbenchError, OSError):
            messagebox.showwarning("Задание", "Не удалось прочитать корректный browser-task/0.1.")
            return
        self.raw_task, self.task = raw, task
        self.task_message.set("Задание загружено. Убедитесь, что полномочия и цель соответствуют намерению.")
        preview = f"{task.goal}\n\nРазрешённые сайты: {', '.join(task.allowed_origins)}\nОперации: {', '.join(sorted(task.permissions))}\nЛимиты: {task.limits.wall_seconds} с · {task.limits.max_steps} шагов · {task.limits.max_model_calls} вызовов модели\nКритерии: {len(task.criteria)}; текстовые слоты: {len(task.slots)}"
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", preview)
        self.preview.configure(state="disabled")
        self._buttons()

    def submit(self):
        raw, task = self.raw_task, self.task
        if not raw or not messagebox.askyesno("Задание", "Выполнить показанное задание в рамках указанных разрешений?"):
            return
        self.last_result = None
        self.result_message.set("Задание выполняется…")
        self._work("submit", "Ожидаем результат runtime…",
                   lambda: core.cli_request(self.directory, "submit", raw=raw, timeout=task.limits.wall_seconds + 30),
                   self.show_result)

    def show_result(self, result):
        self.last_result = result
        if "error" in result:
            err = result["error"]
            if err.get("code") == "task_already_admitted":
                self.result_message.set(f"Задание уже принималось. Цепочка: {err.get('chain_id', '—')}. "
                                        "Повтор заблокирован. Проверьте прежний результат в истории сессий.")
            else:
                self.result_message.set("Runtime: " + str(err.get("code", "unknown")))
        else:
            status = result.get("attempt_status", result.get("phase", "unknown"))
            self.result_message.set(f"{status} / {result.get('stop_reason', '—')}\n"
                                    f"Критериев pass: {sum(r.get('status') == 'pass' for r in result.get('verification', []))}. "
                                    "При incomplete / unknown проверьте фактический результат, не повторяйте действие вслепую.")
        self.message.set("Ответ получен. Артефакты остаются в локальной папке.")
        self.refresh_history()

    def resume(self):
        result = self.last_result or {}
        cont = (result.get("handoff") or {}).get("continuation") or {}
        if not cont.get("token"):
            return
        if not messagebox.askyesno("Продолжение", "Продолжить в том же браузере и с оставшимся бюджетом?"):
            return
        request = {"token": cont["token"], "parent_attempt_id": result["attempt_id"], "operation": "start", "mode": "jev"}
        self.last_result = None
        self._work("submit", "Продолжаем через runtime…",
                   lambda: core.cli_request(self.directory, "resume", raw=json.dumps(request).encode(), timeout=3600),
                   self.show_result)

    def cancel(self):
        def run():
            status = core.cli_request(self.directory, "status")
            running = [c["chain_id"] for c in status.get("chains", []) if c.get("running")]
            if len(running) != 1:
                return "Нет одной однозначно активной цепочки. Используйте статус и cancel из агента."
            response = core.cli_request(self.directory, "cancel", chain_id=running[0])
            return "Запрос отмены принят runtime." if response.get("accepted") is True else "Отмена не подтверждена."
        if messagebox.askyesno("Отмена", "Отменить единственную активную цепочку? Уже отправленные действия не откатываются."):
            self._work("control", "Отменяем…", run)

    def open_folder(self, path):
        if path and path.is_dir():
            os.startfile(path)

    def close(self):
        if self.jobs:
            messagebox.showinfo("ReflexMesh", "Дождитесь фоновой операции или остановите сервис перед закрытием.")
            return
        if self.process and self.process.poll() is None:
            self.stop(closing=True)
        else:
            self.root.destroy()


def main():
    import sys
    import tempfile
    if sys.argv[1:] == ["--smoke"]:
        with tempfile.TemporaryDirectory() as tmp:
            root = tk.Tk()
            root.withdraw()
            Workbench(root, data=Path(tmp))
            root.update()
            root.destroy()
        return
    if os.name != "nt":
        raise SystemExit("Workbench installer targets Windows.")
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    mutex = kernel.CreateMutexW(None, False, r"Local\ReflexMesh.Workbench")
    if not mutex:
        raise SystemExit("Cannot create the Workbench lock.")
    try:
        if ctypes.get_last_error() == 183:
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo("ReflexMesh", "Workbench уже открыт.")
            root.destroy()
            return
        root = tk.Tk()
        Workbench(root)
        root.mainloop()
    finally:
        kernel.CloseHandle(mutex)


if __name__ == "__main__":
    main()
