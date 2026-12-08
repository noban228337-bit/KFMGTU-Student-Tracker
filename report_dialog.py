import logging
import os
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional

import customtkinter as ctk
from tkinter import filedialog, messagebox

import config
from execution_capture import grab_clipboard_image, run_command_and_capture
from moodle_parser import MoodleParser
from report_generator import (
    GostReportBuilder,
    ReportMetadata,
    generate_full_report,
    generate_title_page_only,
    package_code_and_report_zip,
)

logger = logging.getLogger("report_dialog")


class ReportGeneratorDialog(ctk.CTkToplevel):
    """Интерактивное окно генератора титульных листов и отчетов по ГОСТ 7.32-2017."""

    def __init__(
        self,
        parent,
        discipline: str = "",
        work_title: str = "",
        teachers: Optional[List[str]] = None,
        moodle_url: str = "",
        local_folder: Optional[Path] = None,
    ):
        super().__init__(parent)

        self.title("Генератор титульных листов и отчетов КФ МГТУ (ГОСТ)")
        self.geometry("1100x760")
        self.minsize(920, 640)
        self.configure(fg_color="#000000")

        # Поднимаем окно поверх родительского без проваливания назад
        self.transient(parent)
        self.lift()
        self.focus_force()
        try:
            self.attributes("-topmost", True)
            self.after(200, lambda: self.attributes("-topmost", False))
        except Exception:
            pass

        # Данные
        self.moodle_url = moodle_url
        self.local_folder = Path(local_folder) if local_folder else None
        self.teachers_list = teachers or []
        self.last_generated_file: Optional[Path] = None
        self.captured_image_path: Optional[Path] = None

        self.parser = MoodleParser()

        # Разбор номера и типа работы из заголовка
        self.work_type = "Лабораторная работа"
        self.work_num = "1"
        if work_title:
            import re
            num_m = re.search(r"№?\s*(\d+)", work_title)
            if num_m:
                self.work_num = num_m.group(1)
            if "дом" in work_title.lower() or "дз" in work_title.lower():
                self.work_type = "Домашняя работа"
            elif "расчет" in work_title.lower() or "ргр" in work_title.lower():
                self.work_type = "Расчетное задание"

        self.discipline = discipline or "Объектно-ориентированное программирование"
        from report_generator import format_teacher_short, get_teacher_from_subject_dir

        teacher_from_dir = get_teacher_from_subject_dir(self.local_folder)
        self.default_teacher = (
            teacher_from_dir
            or (format_teacher_short(self.teachers_list[0]) if self.teachers_list else "")
        )
        self.control_questions: List[Dict[str, str]] = []

        self._build_ui()
        self._auto_detect_local_files()

        # Если есть URL Moodle, запускаем фоновую подгрузку темы и методички
        if self.moodle_url:
            threading.Thread(target=self._fetch_moodle_info_bg, daemon=True).start()

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # 1. Шапка
        top_bar = ctk.CTkFrame(self, fg_color="#080808", height=60, corner_radius=0, border_width=1, border_color="#181818")
        top_bar.grid(row=0, column=0, columnspan=2, sticky="ew")

        lbl_head = ctk.CTkLabel(
            top_bar,
            text="Генератор титульных листов и отчетов КФ МГТУ им. Н.Э. Баумана",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color="#f4f4f5",
        )
        lbl_head.pack(side="left", padx=20, pady=12)

        lbl_sub = ctk.CTkLabel(
            top_bar,
            text="ГОСТ 7.32-2017 • Кафедра ИУК5 • Детерминированные отступы 1.25 см",
            font=ctk.CTkFont(size=11),
            text_color="#a1a1aa",
        )
        lbl_sub.pack(side="right", padx=20, pady=12)

        # 2. Левая колонка — Реквизиты
        left_frame = ctk.CTkScrollableFrame(self, fg_color="#080808", border_width=1, border_color="#181818", label_text="ПАРАМЕТРЫ ТИТУЛЬНОГО ЛИСТА", label_text_color="#f4f4f5")
        left_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=10)

        # Дисциплина
        ctk.CTkLabel(left_frame, text="Дисциплина:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=5, pady=(5, 2))
        self.entry_disc = ctk.CTkEntry(left_frame, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.entry_disc.insert(0, self.discipline)
        self.entry_disc.pack(fill="x", padx=5, pady=(0, 8))

        # Вид и номер работы
        row_work = ctk.CTkFrame(left_frame, fg_color="transparent")
        row_work.pack(fill="x", padx=5, pady=(0, 8))
        row_work.grid_columnconfigure(0, weight=2)
        row_work.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(row_work, text="Вид работы:", font=ctk.CTkFont(size=12, weight="bold")).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(row_work, text="Номер:", font=ctk.CTkFont(size=12, weight="bold")).grid(row=0, column=1, sticky="w", padx=(10, 0))

        self.combo_work_type = ctk.CTkComboBox(
            row_work,
            values=["Лабораторная работа", "Домашняя работа", "Расчетное задание", "Практическая работа"],
            font=ctk.CTkFont(size=12),
            fg_color="#0a0a0a",
            border_width=1,
            border_color="#1c1c1c",
            button_color="#141414",
            button_hover_color="#222222",
            dropdown_fg_color="#0a0a0a",
            dropdown_hover_color="#181818",
            dropdown_text_color="#f4f4f5",
            text_color="#f4f4f5",
        )
        self.combo_work_type.set(self.work_type)
        self.combo_work_type.grid(row=1, column=0, sticky="ew")

        self.entry_work_num = ctk.CTkEntry(row_work, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.entry_work_num.insert(0, self.work_num)
        self.entry_work_num.grid(row=1, column=1, sticky="ew", padx=(10, 0))

        # Тема работы
        ctk.CTkLabel(left_frame, text="Тема работы (если есть):", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=5, pady=(4, 2))
        self.entry_theme = ctk.CTkEntry(left_frame, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.entry_theme.pack(fill="x", padx=5, pady=(0, 8))

        # Вариант
        ctk.CTkLabel(left_frame, text="Вариант (необязательно):", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=5, pady=(4, 2))
        self.entry_variant = ctk.CTkEntry(left_frame, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.entry_variant.pack(fill="x", padx=5, pady=(0, 8))

        # Преподаватель
        ctk.CTkLabel(left_frame, text="Преподаватель (Ф.И.О.):", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=5, pady=(4, 2))
        self.entry_teacher = ctk.CTkEntry(left_frame, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.entry_teacher.insert(0, self.default_teacher)
        self.entry_teacher.pack(fill="x", padx=5, pady=(0, 8))

        import config
        # Студент и группа (динамическое чтение актуальных данных профиля)
        ctk.CTkLabel(left_frame, text="Студент:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=5, pady=(4, 2))
        self.entry_student = ctk.CTkEntry(left_frame, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.entry_student.insert(0, config.STUDENT_NAME or "Студент")
        self.entry_student.pack(fill="x", padx=5, pady=(0, 8))

        ctk.CTkLabel(left_frame, text="Группа:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=5, pady=(4, 2))
        self.entry_group = ctk.CTkEntry(left_frame, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.entry_group.insert(0, config.STUDENT_GROUP or "")
        self.entry_group.pack(fill="x", padx=5, pady=(0, 8))

        # Факультет и кафедра
        ctk.CTkLabel(left_frame, text="Факультет:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=5, pady=(4, 2))
        self.entry_faculty = ctk.CTkEntry(left_frame, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.entry_faculty.insert(0, "ИУК «Информатика и управление»")
        self.entry_faculty.pack(fill="x", padx=5, pady=(0, 8))

        ctk.CTkLabel(left_frame, text="Кафедра:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=5, pady=(4, 2))
        self.entry_dept = ctk.CTkEntry(left_frame, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.entry_dept.insert(0, "ИУК5 «Системы обработки информации»")
        self.entry_dept.pack(fill="x", padx=5, pady=(0, 8))

        # Блок методички Moodle
        self.frame_moodle_files = ctk.CTkFrame(left_frame, fg_color="#080808", corner_radius=6, border_width=1, border_color="#181818")
        self.frame_moodle_files.pack(fill="x", padx=5, pady=(10, 5))

        self.lbl_moodle_status = ctk.CTkLabel(
            self.frame_moodle_files,
            text="Проверка методичек в Moodle...",
            font=ctk.CTkFont(size=11),
            text_color="#a1a1aa",
            wraplength=340,
            justify="left",
        )
        self.lbl_moodle_status.pack(anchor="w", padx=10, pady=8)

        # 3. Правая колонка — Содержимое отчета (Вкладки)
        right_frame = ctk.CTkFrame(self, fg_color="#080808", border_width=1, border_color="#181818")
        right_frame.grid(row=1, column=1, sticky="nsew", padx=10, pady=10)
        right_frame.grid_rowconfigure(1, weight=1)
        right_frame.grid_columnconfigure(0, weight=1)

        self.tabview = ctk.CTkTabview(
            right_frame,
            fg_color="#0a0a0a",
            segmented_button_fg_color="#0a0a0a",
            segmented_button_selected_color="#1f1f1f",
            segmented_button_selected_hover_color="#262626",
            segmented_button_unselected_color="#0a0a0a",
            segmented_button_unselected_hover_color="#141414",
            text_color="#f4f4f5",
            border_width=1,
            border_color="#181818",
        )
        self.tabview.grid(row=0, column=0, sticky="nsew", padx=5, pady=5)
        self.tab_text = self.tabview.add("Цель и задачи")
        self.tab_code = self.tabview.add("Исходный код программы")
        self.tab_output = self.tabview.add("Результат работы")

        # Вкладка 1: Цель, задачи, выводы
        ctk.CTkLabel(self.tab_text, text="Цель работы:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", pady=(2, 2))
        self.txt_objective = ctk.CTkTextbox(self.tab_text, height=75, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.txt_objective.pack(fill="x", pady=(0, 8))

        ctk.CTkLabel(self.tab_text, text="Постановка задачи:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", pady=(2, 2))
        self.txt_task = ctk.CTkTextbox(self.tab_text, height=85, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.txt_task.pack(fill="x", pady=(0, 8))

        ctk.CTkLabel(self.tab_text, text="Выводы по работе:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", pady=(2, 2))
        self.txt_conclusions = ctk.CTkTextbox(self.tab_text, height=75, font=ctk.CTkFont(size=12), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.txt_conclusions.pack(fill="x", pady=(0, 8))

        # Вкладка 2: Исходный код
        code_ctrl_bar = ctk.CTkFrame(self.tab_code, fg_color="transparent")
        code_ctrl_bar.pack(fill="x", pady=(0, 6))

        self.btn_pick_code = ctk.CTkButton(
            code_ctrl_bar,
            text="Выбрать файл кода (.cs, .cpp, .asm, .py)",
            command=self._on_pick_code_file,
            font=ctk.CTkFont(size=11),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
        )
        self.btn_pick_code.pack(side="left")

        self.lbl_code_file = ctk.CTkLabel(
            code_ctrl_bar,
            text="Файл не выбран",
            font=ctk.CTkFont(size=11),
            text_color="#a1a1aa",
        )
        self.lbl_code_file.pack(side="left", padx=10)

        self.txt_code = ctk.CTkTextbox(self.tab_code, font=ctk.CTkFont(family="Consolas", size=11), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.txt_code.pack(fill="both", expand=True)

        # Вкладка 3: Результат работы программы
        out_ctrl_bar = ctk.CTkFrame(self.tab_output, fg_color="transparent")
        out_ctrl_bar.pack(fill="x", pady=(0, 6))

        self.btn_run_cmd = ctk.CTkButton(
            out_ctrl_bar,
            text="Запустить программу (консоль)",
            command=self._on_run_command,
            font=ctk.CTkFont(size=11),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#ffffff",
        )
        self.btn_run_cmd.pack(side="left", padx=(0, 6))

        self.btn_clipboard_img = ctk.CTkButton(
            out_ctrl_bar,
            text="Вставить скриншот из буфера (Ctrl+V)",
            command=self._on_paste_clipboard_image,
            font=ctk.CTkFont(size=11),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
        )
        self.btn_clipboard_img.pack(side="left", padx=6)

        self.btn_pick_img = ctk.CTkButton(
            out_ctrl_bar,
            text="Выбрать картинку...",
            command=self._on_pick_image_file,
            font=ctk.CTkFont(size=11),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
        )
        self.btn_pick_img.pack(side="left", padx=6)

        self.lbl_output_status = ctk.CTkLabel(
            self.tab_output,
            text="Текст консольного вывода программы:",
            font=ctk.CTkFont(size=11),
            text_color="#a1a1aa",
        )
        self.lbl_output_status.pack(anchor="w", pady=(4, 2))

        self.txt_output = ctk.CTkTextbox(self.tab_output, height=130, font=ctk.CTkFont(family="Consolas", size=11), fg_color="#000000", border_width=1, border_color="#1c1c1c", text_color="#f4f4f5")
        self.txt_output.pack(fill="x", pady=(0, 8))

        self.lbl_img_preview = ctk.CTkLabel(
            self.tab_output,
            text="Скриншот не прикреплен (будет сгенерирован автоматически из текста консоли)",
            font=ctk.CTkFont(size=11),
            text_color="#71717a",
        )
        self.lbl_img_preview.pack(anchor="w", pady=4)

        # 4. Нижняя панель действий (Экспорт)
        bottom_bar = ctk.CTkFrame(self, fg_color="#080808", height=65, corner_radius=0, border_width=1, border_color="#181818")
        bottom_bar.grid(row=2, column=0, columnspan=2, sticky="ew")

        self.lbl_action_status = ctk.CTkLabel(
            bottom_bar,
            text="Готов к генерации документа",
            font=ctk.CTkFont(size=11),
            text_color="#a1a1aa",
        )
        self.lbl_action_status.pack(side="left", padx=20, pady=15)

        self.btn_open_folder = ctk.CTkButton(
            bottom_bar,
            text="Папка работы",
            command=self._on_open_folder,
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
            width=100,
            state="disabled",
        )
        self.btn_open_folder.pack(side="right", padx=(4, 20), pady=15)

        self.btn_open_word = ctk.CTkButton(
            bottom_bar,
            text="Открыть в Word",
            command=self._on_open_word,
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#ffffff",
            width=120,
            state="disabled",
        )
        self.btn_open_word.pack(side="right", padx=4, pady=15)

        self.btn_gen_zip = ctk.CTkButton(
            bottom_bar,
            text="📦 Отчет (.docx) + Код (.zip)",
            command=lambda: self._generate(full=True, pack_zip=True),
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#0f172a",
            hover_color="#1e293b",
            text_color="#38bdf8",
            border_width=1,
            border_color="#1e3a8a",
            width=195,
        )
        self.btn_gen_zip.pack(side="right", padx=4, pady=15)

        self.btn_gen_full = ctk.CTkButton(
            bottom_bar,
            text="Создать полный отчет (.docx)",
            command=lambda: self._generate(full=True),
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#08200f",
            hover_color="#0d3319",
            text_color="#34d399",
            border_width=1,
            border_color="#0d3319",
            width=200,
        )
        self.btn_gen_full.pack(side="right", padx=4, pady=15)

        self.btn_gen_title = ctk.CTkButton(
            bottom_bar,
            text="Только титульник (.docx)",
            command=lambda: self._generate(full=False),
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
            width=160,
        )
        self.btn_gen_title.pack(side="right", padx=4, pady=15)

    def _auto_detect_local_files(self):
        """Автоматически находит код программы в локальной папке задания."""
        if not self.local_folder or not self.local_folder.exists():
            return

        code_exts = [".cs", ".cpp", ".c", ".asm", ".py", ".java"]
        found_code = None
        for root, dirs, files in os.walk(self.local_folder):
            for f in files:
                p = Path(root) / f
                if p.suffix.lower() in code_exts:
                    found_code = p
                    break
            if found_code:
                break

        if found_code:
            self._load_code_from_path(found_code)

    def _load_code_from_path(self, code_path: Path):
        try:
            with open(code_path, "r", encoding="utf-8", errors="replace") as f:
                code_text = f.read()
            self.txt_code.delete("1.0", "end")
            self.txt_code.insert("1.0", code_text)
            self.lbl_code_file.configure(text=f"Файл: {code_path.name} ({len(code_text.splitlines())} строк)")
            self.code_filename = code_path.name
        except Exception as e:
            logger.warning("Не удалось прочитать файл кода %s: %s", code_path, e)

    def _on_pick_code_file(self):
        initial = str(self.local_folder) if self.local_folder and self.local_folder.exists() else str(config.MAIN_DIR)
        path = filedialog.askopenfilename(
            title="Выберите файл исходного кода",
            initialdir=initial,
            filetypes=[("Файлы кода", "*.cs;*.cpp;*.c;*.asm;*.py;*.java"), ("Все файлы", "*.*")],
        )
        if path:
            self._load_code_from_path(Path(path))

    def _on_run_command(self):
        """Запускает программу в фоне и перехватывает вывод."""
        # Автоматическое определение команды по типу файла
        cwd = self.local_folder if self.local_folder and self.local_folder.exists() else config.MAIN_DIR
        code_file = getattr(self, "code_filename", "Program.cs")
        cmd = "dotnet run"
        if code_file.endswith(".py"):
            cmd = f"py {code_file}"
        elif code_file.endswith(".asm"):
            cmd = "nasm -f win32 task1.asm"

        self.lbl_action_status.configure(text=f"Выполнение команды: {cmd}...")

        def _bg():
            res = run_command_and_capture(cmd, cwd=cwd)
            self.after(0, lambda: self._on_command_finished(res))

        threading.Thread(target=_bg, daemon=True).start()

    def _on_command_finished(self, res: dict):
        output = res["combined"] or "Программа завершилась без консольного вывода."
        self.txt_output.delete("1.0", "end")
        self.txt_output.insert("1.0", output)
        self.lbl_action_status.configure(text=f"Выполнено за {res['elapsed_sec']} с. Код возврата: {res['returncode']}")

    def _on_paste_clipboard_image(self):
        """Захватывает картинку из буфера обмена Windows."""
        save_dir = self.local_folder or (config.MAIN_DIR / "Screenshots")
        save_path = save_dir / "screenshot_clipboard.png"
        saved = grab_clipboard_image(save_path)
        if saved:
            self.captured_image_path = saved
            self.lbl_img_preview.configure(
                text=f"[OK] Скриншот прикреплен из буфера: {saved.name} ({saved.stat().st_size / 1024:.1f} КБ)",
                text_color="#4ade80",
            )
            messagebox.showinfo("Буфер обмена", "Снимок экрана успешно скопирован и прикреплен к отчету!")
        else:
            messagebox.showwarning(
                "Буфер обмена пуст",
                "В буфере обмена нет изображения.\nСделайте снимок экрана (нажмите Win+Shift+S или PrintScreen) и повторите попытку.",
            )

    def _on_pick_image_file(self):
        initial = str(self.local_folder) if self.local_folder and self.local_folder.exists() else str(config.MAIN_DIR)
        path = filedialog.askopenfilename(
            title="Выберите скриншот программы",
            initialdir=initial,
            filetypes=[("Изображения", "*.png;*.jpg;*.jpeg;*.bmp"), ("Все файлы", "*.*")],
        )
        if path:
            self.captured_image_path = Path(path)
            self.lbl_img_preview.configure(
                text=f"[OK] Прикреплен файл: {self.captured_image_path.name}",
                text_color="#4ade80",
            )

    def _fetch_moodle_info_bg(self):
        """В фоне извлекает тему, цели и файлы методички со страницы задания Moodle."""
        try:
            info = self.parser.get_assignment_instructions_and_files(self.moodle_url)
            self.after(0, lambda: self._apply_moodle_info(info))
        except Exception as e:
            logger.debug("Moodle info fetch error: %s", e)

    def _apply_moodle_info(self, info: dict):
        if info.get("theme") and not self.entry_theme.get().strip():
            self.entry_theme.delete(0, "end")
            self.entry_theme.insert(0, info["theme"])

        if info.get("objective") and not self.txt_objective.get("1.0", "end").strip():
            self.txt_objective.insert("1.0", info["objective"])

        if info.get("tasks") and not self.txt_task.get("1.0", "end").strip():
            self.txt_task.insert("1.0", info["tasks"])

        atts = info.get("attachments", [])
        if atts:
            first_att = atts[0]
            txt = f"[Методичка] Прикреплена: {first_att['name']}"
            self.lbl_moodle_status.configure(text=txt, text_color="#38bdf8")

            # Кнопка скачивания
            btn_dl = ctk.CTkButton(
                self.frame_moodle_files,
                text="Скачать методичку в папку работы",
                command=lambda: self._download_moodle_file(first_att["url"], first_att["name"]),
                font=ctk.CTkFont(size=11),
                height=26,
                fg_color="#141414",
                hover_color="#222222",
                border_color="#1f1f1f",
                border_width=1,
                text_color="#38bdf8",
            )
            btn_dl.pack(anchor="w", padx=10, pady=(0, 8))
        else:
            self.lbl_moodle_status.configure(text="Методических файлов к заданию не прикреплено.", text_color="#64748b")

    def _download_moodle_file(self, url: str, filename: str):
        target_dir = self.local_folder or (config.MAIN_DIR / "Методички")
        target_path = target_dir / filename
        self.lbl_moodle_status.configure(text=f"Загрузка {filename}...")

        def _bg():
            ok = self.parser.download_attachment(url, target_path)
            if ok:
                msg = f"Файл сохранен: {target_path}"
                self.after(0, lambda: messagebox.showinfo("Загрузка методички", msg))
                self.after(0, lambda: self.lbl_moodle_status.configure(text=f"[OK] Сохранено: {filename}", text_color="#4ade80"))
            else:
                self.after(0, lambda: messagebox.showerror("Ошибка", f"Не удалось скачать {filename}"))

        threading.Thread(target=_bg, daemon=True).start()

    def _generate(self, full: bool = True, pack_zip: bool = False):
        """Запускает процесс генерации документа .docx (и опционально упаковки в .zip)."""
        out_dir = self.local_folder or config.MAIN_DIR
        out_dir.mkdir(parents=True, exist_ok=True)

        prefix = "Отчет" if full else "Титульный_лист"
        clean_disc = "".join(c for c in self.entry_disc.get() if c.isalnum() or c in (" ", "_", "-")).strip()
        filename = f"{prefix}_{clean_disc}_ЛР{self.entry_work_num.get().strip()}.docx"
        out_path = out_dir / filename

        from report_schemas import ControlQuestionAnswer, GostReportSchema

        cq_models = [
            ControlQuestionAnswer(question=item["question"], answer=item["answer"])
            for item in getattr(self, "control_questions", [])
            if isinstance(item, dict) and item.get("question") and item.get("answer")
        ]

        try:
            schema = GostReportSchema(
                discipline=self.entry_disc.get().strip(),
                work_type=self.combo_work_type.get().strip(),
                work_number=self.entry_work_num.get().strip(),
                theme=self.entry_theme.get().strip(),
                faculty=self.entry_faculty.get().strip(),
                department=self.entry_dept.get().strip(),
                group=self.entry_group.get().strip(),
                student_fio=self.entry_student.get().strip(),
                teacher_fio=self.entry_teacher.get().strip(),
                variant=self.entry_variant.get().strip() or None,
                objective=self.txt_objective.get("1.0", "end").strip(),
                task_description=self.txt_task.get("1.0", "end").strip(),
                code_content=self.txt_code.get("1.0", "end").strip() or None,
                code_filename=getattr(self, "code_filename", "Program.cs"),
                output_text=self.txt_output.get("1.0", "end").strip() or None,
                output_image_path=self.captured_image_path,
                conclusions=self.txt_conclusions.get("1.0", "end").strip(),
                control_questions=cq_models,
            )
            meta = schema.to_report_metadata()
            meta.subject_dir = self.local_folder
        except Exception as val_err:
            logger.warning("Валидация Pydantic сработала с предупреждением (%s), применяем исходные метаданные", val_err)
            meta = ReportMetadata(
                discipline=self.entry_disc.get().strip(),
                work_type=self.combo_work_type.get().strip(),
                work_number=self.entry_work_num.get().strip(),
                theme=self.entry_theme.get().strip(),
                faculty=self.entry_faculty.get().strip(),
                department=self.entry_dept.get().strip(),
                group=self.entry_group.get().strip(),
                student_fio=self.entry_student.get().strip(),
                teacher_fio=self.entry_teacher.get().strip(),
                variant=self.entry_variant.get().strip() or None,
                objective=self.txt_objective.get("1.0", "end").strip(),
                task_description=self.txt_task.get("1.0", "end").strip(),
                code_content=self.txt_code.get("1.0", "end").strip() or None,
                code_filename=getattr(self, "code_filename", "Program.cs"),
                output_text=self.txt_output.get("1.0", "end").strip() or None,
                output_image_path=self.captured_image_path,
                conclusions=self.txt_conclusions.get("1.0", "end").strip(),
                control_questions=getattr(self, "control_questions", []),
                subject_dir=self.local_folder,
            )

        self.btn_gen_full.configure(state="disabled", text="Формирование документа...")
        self.btn_gen_title.configure(state="disabled")
        if hasattr(self, "btn_gen_zip"):
            self.btn_gen_zip.configure(state="disabled")
        self.lbl_action_status.configure(text="Генерация Word и PDF документа по скиллу bmstu-report-generator...", text_color="#38bdf8")

        def _worker():
            try:
                if full:
                    saved = generate_full_report(meta, out_path, export_pdf=True)
                else:
                    saved = generate_title_page_only(meta, out_path)

                zip_saved: Optional[Path] = None
                if pack_zip:
                    zip_saved = package_code_and_report_zip(out_dir, report_docx_path=saved)

                self.last_generated_file = saved

                def _on_success():
                    self.btn_gen_full.configure(state="normal", text="Сгенерировать полный отчет (DOCX)")
                    self.btn_gen_title.configure(state="normal")
                    if hasattr(self, "btn_gen_zip"):
                        self.btn_gen_zip.configure(state="normal")
                    status_msg = f"[OK] Создан файл: {saved.name} ({saved.stat().st_size / 1024:.1f} КБ)"
                    if zip_saved and zip_saved.exists():
                        status_msg += f" + ZIP: {zip_saved.name}"
                    self.lbl_action_status.configure(
                        text=status_msg,
                        text_color="#4ade80",
                    )
                    self.btn_open_word.configure(state="normal")
                    self.btn_open_folder.configure(state="normal")

                    zip_note = f"\n• Архив исходников и отчета для Moodle: {zip_saved}" if zip_saved else ""
                    messagebox.showinfo(
                        "Документ готов!",
                        f"Файл успешно создан по стандартам КФ МГТУ им. Н.Э. Баумана (ИУК5):\n\n{saved}{zip_note}\n\n"
                        f"• Официальный герб и реквизиты КФ МГТУ (шапка)\n"
                        f"• Поля: левое 30 мм, правое 15 мм, верх/низ 20 мм\n"
                        f"• Идеальная верстка титульного листа строго на 1 странице\n"
                        f"• Реальный стиль отчетов 1-го курса без капслок-заголовков\n"
                        f"• Чистый код с отступами и скриншот выполнения",
                    )

                self.after(0, _on_success)
            except Exception as e:
                logger.error("Ошибка при генерации отчета: %s", e)

                def _on_error():
                    self.btn_gen_full.configure(state="normal", text="Сгенерировать полный отчет (DOCX)")
                    self.btn_gen_title.configure(state="normal")
                    if hasattr(self, "btn_gen_zip"):
                        self.btn_gen_zip.configure(state="normal")
                    self.lbl_action_status.configure(text=f"Ошибка: {e}", text_color="#ef4444")
                    messagebox.showerror("Ошибка генерации", f"Не удалось создать документ:\n{e}")

                self.after(0, _on_error)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join(timeout=0.05)

    def _on_open_word(self):
        if self.last_generated_file and self.last_generated_file.exists():
            os.startfile(self.last_generated_file)

    def _on_open_folder(self):
        if self.last_generated_file and self.last_generated_file.exists():
            os.startfile(self.last_generated_file.parent)
        elif self.local_folder and self.local_folder.exists():
            os.startfile(self.local_folder)
