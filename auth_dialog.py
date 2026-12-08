# -*- coding: utf-8 -*-
"""Модальный диалог входа и настройки учетной записи студента КФ МГТУ им. Н.Э. Баумана.

Обеспечивает Zero-Plain-Text безопасность: пароли и сессии шифруются
встроенным аппаратным ключом Windows DPAPI (CryptProtectData).
"""

import logging
import os
import sys
import threading
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Callable, Optional

import customtkinter as ctk

import config
from config import (
    has_configured_credentials,
    save_user_credentials,
)
from bmstu_auth import BMSTUAuthSession
from vault import vault

logger = logging.getLogger("auth_dialog")


class LoginDialog(ctk.CTkToplevel):
    """Окно авторизации и настройки профиля студента."""

    def __init__(
        self,
        master,
        on_success_callback: Optional[Callable[[str, str], None]] = None,
        can_cancel: bool = True,
        prefill: bool = True,
    ):
        super().__init__(master)
        self.master_app = master
        self.on_success_callback = on_success_callback
        self.can_cancel = can_cancel
        self.is_logging_in = False
        self.show_password = False

        self.title("Вход в систему — КФ МГТУ им. Н.Э. Баумана")
        self.geometry("540x680")
        self.minsize(500, 640)
        self.resizable(False, False)
        self.configure(fg_color="#000000")

        self.transient(master)
        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui(prefill=prefill)

        # Центрирование окна относительно экрана
        self.update_idletasks()
        try:
            w = 540
            h = 680
            x = (self.winfo_screenwidth() // 2) - (w // 2)
            y = (self.winfo_screenheight() // 2) - (h // 2)
            self.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            pass

        self.focus_force()
        self.entry_login.focus()

    def _build_ui(self, prefill: bool = True):
        # 1. Шапка диалога
        header_frame = ctk.CTkFrame(self, fg_color="transparent")
        header_frame.pack(fill="x", padx=28, pady=(24, 12))

        lbl_badge = ctk.CTkLabel(
            header_frame,
            text="КФ МГТУ ИМ. Н.Э. БАУМАНА",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#60a5fa",
        )
        lbl_badge.pack(anchor="w")

        lbl_title = ctk.CTkLabel(
            header_frame,
            text="Личный кабинет студента",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color="#ffffff",
        )
        lbl_title.pack(anchor="w", pady=(2, 4))

        lbl_desc = ctk.CTkLabel(
            header_frame,
            text="Введите учетную запись от единой авторизации SSO / Moodle.\n"
                 "Данные защищены Windows DPAPI и хранятся только на этом ПК.",
            font=ctk.CTkFont(size=12),
            text_color="#a1a1aa",
            justify="left",
        )
        lbl_desc.pack(anchor="w")

        # 2. Карточка формы
        card = ctk.CTkFrame(
            self,
            fg_color="#080808",
            corner_radius=10,
            border_width=1,
            border_color="#181818",
        )
        card.pack(fill="both", expand=True, padx=24, pady=(0, 16))

        # 2.1. Логин SSO / Moodle
        ctk.CTkLabel(
            card,
            text="Логин SSO / Moodle *",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#f4f4f5",
        ).pack(anchor="w", padx=18, pady=(14, 3))

        cur_login = config.BMSTU_LOGIN if prefill else ""
        self.entry_login = ctk.CTkEntry(
            card,
            placeholder_text="Например: ivanov_i или stud001234",
            font=ctk.CTkFont(size=12),
            fg_color="#000000",
            border_color="#1c1c1c",
            text_color="#f4f4f5",
            height=34,
        )
        if cur_login:
            self.entry_login.insert(0, cur_login)
        self.entry_login.pack(fill="x", padx=18, pady=(0, 8))

        # 2.2. Пароль Moodle
        ctk.CTkLabel(
            card,
            text="Пароль Moodle / SSO *",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#f4f4f5",
        ).pack(anchor="w", padx=18, pady=(4, 3))

        pwd_row = ctk.CTkFrame(card, fg_color="transparent")
        pwd_row.pack(fill="x", padx=18, pady=(0, 8))

        self.entry_pwd = ctk.CTkEntry(
            pwd_row,
            placeholder_text="Пароль от личного кабинета",
            font=ctk.CTkFont(size=12),
            show="*",
            fg_color="#000000",
            border_color="#1c1c1c",
            text_color="#f4f4f5",
            height=34,
        )
        # Если пароль уже был сохранен в DPAPI, подставим его
        cur_pwd = vault.get("BMSTU_PASSWORD", "") if prefill else ""
        if cur_pwd:
            self.entry_pwd.insert(0, cur_pwd)
        self.entry_pwd.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.btn_eye = ctk.CTkButton(
            pwd_row,
            text="👁",
            width=36,
            height=34,
            command=self._toggle_pwd_visibility,
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#a1a1aa",
        )
        self.btn_eye.pack(side="right")

        # 2.3. Ф.И.О. студента (для отчетов ГОСТ)
        ctk.CTkLabel(
            card,
            text="Ф.И.О. студента (для титульных листов и ГОСТ-отчетов)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#f4f4f5",
        ).pack(anchor="w", padx=18, pady=(4, 3))

        cur_name = config.STUDENT_NAME if prefill else ""
        self.entry_name = ctk.CTkEntry(
            card,
            placeholder_text="Например: Иванов Иван Иванович",
            font=ctk.CTkFont(size=12),
            fg_color="#000000",
            border_color="#1c1c1c",
            text_color="#f4f4f5",
            height=34,
        )
        if cur_name and cur_name != "Студент":
            self.entry_name.insert(0, cur_name)
        self.entry_name.pack(fill="x", padx=18, pady=(0, 8))

        # 2.4. Группа
        ctk.CTkLabel(
            card,
            text="Учебная группа",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#f4f4f5",
        ).pack(anchor="w", padx=18, pady=(4, 3))

        cur_group = config.STUDENT_GROUP if prefill else ""
        self.entry_group = ctk.CTkEntry(
            card,
            placeholder_text="Например: ИУК5-31Б",
            font=ctk.CTkFont(size=12),
            fg_color="#000000",
            border_color="#1c1c1c",
            text_color="#f4f4f5",
            height=34,
        )
        if cur_group:
            self.entry_group.insert(0, cur_group)
        self.entry_group.pack(fill="x", padx=18, pady=(0, 8))

        # 2.5. Каталог с работами на ПК
        ctk.CTkLabel(
            card,
            text="Папка с учебными работами на этом компьютере",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#f4f4f5",
        ).pack(anchor="w", padx=18, pady=(4, 3))

        folder_row = ctk.CTkFrame(card, fg_color="transparent")
        folder_row.pack(fill="x", padx=18, pady=(0, 8))

        cur_main = str(config.MAIN_DIR) if prefill else str(Path.home() / "Documents" / "BMSTU")
        self.entry_main_dir = ctk.CTkEntry(
            folder_row,
            placeholder_text="Путь к локальной папке работ",
            font=ctk.CTkFont(size=12),
            fg_color="#000000",
            border_color="#1c1c1c",
            text_color="#f4f4f5",
            height=34,
        )
        self.entry_main_dir.insert(0, cur_main)
        self.entry_main_dir.pack(side="left", fill="x", expand=True, padx=(0, 8))

        btn_browse_main = ctk.CTkButton(
            folder_row,
            text="Обзор...",
            width=76,
            height=34,
            command=self._on_browse_main,
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
        )
        btn_browse_main.pack(side="right")

        # 3. Индикатор статуса
        self.lbl_status = ctk.CTkLabel(
            card,
            text="🔒 Защита Windows DPAPI включена",
            font=ctk.CTkFont(size=11),
            text_color="#71717a",
            wraplength=440,
        )
        self.lbl_status.pack(anchor="w", padx=18, pady=(6, 4))

        # 4. Панель кнопок
        btn_box = ctk.CTkFrame(self, fg_color="transparent")
        btn_box.pack(fill="x", padx=24, pady=(0, 20))

        if self.can_cancel:
            self.btn_cancel = ctk.CTkButton(
                btn_box,
                text="Отмена",
                width=100,
                height=38,
                command=self._on_close,
                fg_color="#141414",
                hover_color="#222222",
                border_color="#1f1f1f",
                border_width=1,
                text_color="#a1a1aa",
            )
            self.btn_cancel.pack(side="left")

        self.btn_submit = ctk.CTkButton(
            btn_box,
            text="Войти и синхронизировать",
            height=38,
            command=self._on_submit,
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            text_color="#ffffff",
        )
        self.btn_submit.pack(side="right", fill="x", expand=True, padx=(10 if self.can_cancel else 0, 0))

    def _toggle_pwd_visibility(self):
        self.show_password = not self.show_password
        self.entry_pwd.configure(show="" if self.show_password else "*")
        self.btn_eye.configure(text="🔒" if self.show_password else "👁")

    def _on_browse_main(self):
        initial = self.entry_main_dir.get().strip()
        chosen = filedialog.askdirectory(
            parent=self,
            title="Выберите папку с учебными работами",
            initialdir=initial if initial and os.path.exists(initial) else None,
        )
        if chosen:
            self.entry_main_dir.delete(0, "end")
            self.entry_main_dir.insert(0, str(Path(chosen).resolve()))

    def _on_submit(self):
        if self.is_logging_in:
            return

        login = self.entry_login.get().strip()
        pwd = self.entry_pwd.get().strip()
        name = self.entry_name.get().strip() or "Студент"
        group = self.entry_group.get().strip()
        main_dir = self.entry_main_dir.get().strip() or str(config.MAIN_DIR)

        if not login or not pwd:
            self.lbl_status.configure(
                text="⚠️ Пожалуйста, укажите логин и пароль от SSO / Moodle.",
                text_color="#ef4444",
            )
            return

        self.is_logging_in = True
        self.btn_submit.configure(state="disabled", text="Проверка входа...")
        if hasattr(self, "btn_cancel"):
            self.btn_cancel.configure(state="disabled")
        self.lbl_status.configure(
            text="Подключение к единой системе авторизации sso.bmstu.ru...",
            text_color="#38bdf8",
        )

        def _bg_check():
            try:
                auth = BMSTUAuthSession(login=login, password=pwd)
                success = auth.login(force=True)

                if success:
                    # Сохраняем учетные данные в Windows DPAPI
                    save_user_credentials(
                        login=login,
                        password=pwd,
                        student_name=name,
                        student_group=group,
                        main_dir=main_dir,
                    )
                    logger.info("Успешная авторизация студента %s, профиль сохранен.", login)

                    def _on_ok():
                        self.lbl_status.configure(
                            text="[OK] Авторизация успешна! Вход выполнен.",
                            text_color="#4ade80",
                        )
                        if self.on_success_callback:
                            self.on_success_callback(login, pwd)
                        self.after(500, self.destroy)

                    self.after(0, _on_ok)
                else:
                    def _on_fail():
                        self.is_logging_in = False
                        self.btn_submit.configure(state="normal", text="Войти и синхронизировать")
                        if hasattr(self, "btn_cancel"):
                            self.btn_cancel.configure(state="normal")
                        self.lbl_status.configure(
                            text="❌ Неверный логин или пароль SSO. Проверьте правильность ввода.",
                            text_color="#ef4444",
                        )

                    self.after(0, _on_fail)
            except Exception as e:
                logger.warning("Сетевая ошибка при проверке входа: %s", e)

                def _on_net_err():
                    self.is_logging_in = False
                    self.btn_submit.configure(state="normal", text="Войти и синхронизировать")
                    if hasattr(self, "btn_cancel"):
                        self.btn_cancel.configure(state="normal")

                    # Если произошла ошибка связи / таймаут / VPN
                    ask = messagebox.askyesno(
                        "Сервер недоступен",
                        f"Не удалось связаться с сервером Moodle ({e}).\n\n"
                        f"Возможно, включен сторонний VPN или отсутствует интернет.\n\n"
                        f"Желаете сохранить введенные учетные данные в защищенное хранилище "
                        f"для автоматического входа при восстановлении связи?",
                        parent=self,
                    )
                    if ask:
                        save_user_credentials(
                            login=login,
                            password=pwd,
                            student_name=name,
                            student_group=group,
                            main_dir=main_dir,
                        )
                        if self.on_success_callback:
                            self.on_success_callback(login, pwd)
                        self.destroy()
                    else:
                        self.lbl_status.configure(
                            text=f"⚠️ Сетевая ошибка: {e}",
                            text_color="#ef4444",
                        )

                self.after(0, _net_err if "_net_err" in locals() else _on_net_err)

        threading.Thread(target=_bg_check, daemon=True).start()

    def _on_close(self):
        if self.is_logging_in:
            return
        if not self.can_cancel and not has_configured_credentials():
            # Если отмена запрещена при первом старте
            if messagebox.askyesno(
                "Выход из программы",
                "Без учетной записи Moodle трекер не сможет получить ваши задания. Закрыть программу?",
                parent=self,
            ):
                if hasattr(self.master_app, "quit_app"):
                    self.master_app.quit_app()
                else:
                    self.master_app.destroy()
                    sys.exit(0)
            return
        self.destroy()


def open_login_dialog(
    master,
    on_success_callback: Optional[Callable[[str, str], None]] = None,
    can_cancel: bool = True,
    prefill: bool = True,
) -> LoginDialog:
    """Вспомогательная функция открытия окна авторизации."""
    dlg = LoginDialog(
        master=master,
        on_success_callback=on_success_callback,
        can_cancel=can_cancel,
        prefill=prefill,
    )
    dlg.grab_set()
    return dlg
