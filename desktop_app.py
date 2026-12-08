import datetime
import logging
import os
import re
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional, Union

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk
import pystray
from pystray import MenuItem as tray_item
from tkinter import filedialog, messagebox

from academic_calendar import calculate_next_semester_group, get_current_academic_context
from auth_dialog import LoginDialog, open_login_dialog
from backup_manager import BackupManager
import config
from config import (
    BACKUP_DIR,
    BASE_DIR,
    BMSTU_LOGIN,
    MAIN_DIR,
    STUDENT_GROUP,
    STUDENT_NAME,
    clear_user_credentials,
    has_configured_credentials,
    save_user_credentials,
)
from diff_engine import ComparedItem, CourseReport, DiffEngine, SystemReport, WorkStatus
from smart_matcher import SmartMatcher
from vault import vault

logger = logging.getLogger("desktop_app")


def _get_report_dialog_cls():
    from report_dialog import ReportGeneratorDialog
    return ReportGeneratorDialog

# Активация нативного аппаратного DPI Windows (Per-Monitor V2)
# В Windows 10 (1703+) и Windows 11 контекст DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (-4)
# обеспечивает аппаратную плавность DWM, мгновенное перемещение окна без «вязкости» и размытия.
if sys.platform.startswith("win"):
    import ctypes
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-Monitor V1
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)  # System DPI
            except Exception:
                try:
                    ctypes.windll.user32.SetProcessDPIAware()
                except Exception:
                    pass


# Оптимизация 1: Полное устранение лагов перетаскивания окна («в меду»)
# При обычном перемещении окна размеры не меняются. Мы отсекаем вызовы Tcl (winfo_width/winfo_height),
# которые при высокой частоте мыши (1000 Гц) забивали очередь событий Tkinter.
def _optimized_update_dimensions_event(self, event=None):
    if event is None or event.widget != self:
        return
    w = event.width
    h = event.height
    if w == getattr(self, "_last_seen_w", None) and h == getattr(self, "_last_seen_h", None):
        return
    self._last_seen_w = w
    self._last_seen_h = h

    if not getattr(self, "_block_update_dimensions_event", False):
        rev_w = self._reverse_window_scaling(w)
        rev_h = self._reverse_window_scaling(h)
        if self._current_width != rev_w or self._current_height != rev_h:
            self._current_width = rev_w
            self._current_height = rev_h

ctk.CTk._update_dimensions_event = _optimized_update_dimensions_event

# Оптимизация 2: Отключение постоянного таймера ScalingTracker, сбрасывающего DWM
@classmethod
def _disabled_check_dpi_scaling(cls):
    return

ctk.ScalingTracker.check_dpi_scaling = _disabled_check_dpi_scaling
ctk.ScalingTracker.update_loop_running = True


class SmoothScrollController:
    """Контроллер плавного и чистого скроллинга без артефактов, смазывания и шлейфов.
    
    1. Троттлинг перемещения холста при быстром перетаскивании ползунка (~80 FPS),
       что исключает переполнение очереди GDI ScrollWindowEx и наслоение неотрисованных копий.
    2. Синхронный вызов update_idletasks() после сдвига для мгновенной и чистой перерисовки виджетов.
    3. Мгновенная фиксация и отрисовка при отпускании мыши (<ButtonRelease-1>).
    4. Комфортный и гладкий скроллинг колесиком мыши без рывков и грязи.
    """

    def __init__(self, scrollable_frame: ctk.CTkScrollableFrame):
        self.sf = scrollable_frame
        self.canvas = scrollable_frame._parent_canvas
        self.scrollbar = scrollable_frame._scrollbar
        self._pending_moveto = None
        self._flush_timer = None
        self._last_flush_time = 0
        self._min_interval_s = 0.012  # ~80 FPS

        # Перехватываем команду ползунка скроллбара
        self.scrollbar.configure(command=self._on_scrollbar_command)

        # Мгновенная фиксация и сброс при отпускании мыши
        self.scrollbar._canvas.bind("<ButtonRelease-1>", self._on_release, add="+")

        # Перехват колесика мыши для гладкого шага и чистой отрисовки
        self.sf._mouse_wheel_all = self._custom_mouse_wheel

    def _on_scrollbar_command(self, *args):
        if not args:
            return self.canvas.yview()
        action = args[0]
        if action == "moveto":
            val = float(args[1])
            self._pending_moveto = val
            now = time.perf_counter()
            elapsed = now - self._last_flush_time
            if elapsed >= self._min_interval_s:
                self._flush()
            elif not self._flush_timer:
                wait_ms = max(1, int((self._min_interval_s - elapsed) * 1000))
                self._flush_timer = self.canvas.after(wait_ms, self._flush)
        else:
            self.canvas.yview(*args)
            self.canvas.update_idletasks()

    def _flush(self):
        self._flush_timer = None
        if self._pending_moveto is not None:
            val = self._pending_moveto
            self._pending_moveto = None
            self._last_flush_time = time.perf_counter()
            self.canvas.yview("moveto", val)
            self.canvas.update_idletasks()

    def _on_release(self, event=None):
        if self._flush_timer:
            try:
                self.canvas.after_cancel(self._flush_timer)
            except Exception:
                pass
            self._flush_timer = None
        if self._pending_moveto is not None:
            val = self._pending_moveto
            self._pending_moveto = None
            self.canvas.yview("moveto", val)
        self.canvas.update_idletasks()

    def _is_widget_inside_canvas(self, widget) -> bool:
        for attr in ("check_if_master_is_canvas", "_check_if_master_is_canvas"):
            fn = getattr(self.sf, attr, None)
            if callable(fn):
                return bool(fn(widget))
        cur = widget
        while cur is not None:
            if cur is self.canvas:
                return True
            cur = getattr(cur, "master", None)
        return False

    def _custom_mouse_wheel(self, event):
        if self._is_widget_inside_canvas(event.widget):
            shift_pressed = bool(getattr(self.sf, "_shift_pressed", False))
            if sys.platform.startswith("win"):
                # На Windows один щелчок колесика равен 120; комфортный шаг без рывков:
                units = -int(event.delta / 4)
                if shift_pressed:
                    if self.canvas.xview() != (0.0, 1.0):
                        self.canvas.xview("scroll", units, "units")
                        self.canvas.update_idletasks()
                else:
                    if self.canvas.yview() != (0.0, 1.0):
                        self.canvas.yview("scroll", units, "units")
                        self.canvas.update_idletasks()
            elif sys.platform == "darwin":
                units = -event.delta
                if self.sf._shift_pressed:
                    if self.canvas.xview() != (0.0, 1.0):
                        self.canvas.xview("scroll", units, "units")
                        self.canvas.update_idletasks()
                else:
                    if self.canvas.yview() != (0.0, 1.0):
                        self.canvas.yview("scroll", units, "units")
                        self.canvas.update_idletasks()
            else:
                units = -event.delta
                if self.sf._shift_pressed:
                    if self.canvas.xview() != (0.0, 1.0):
                        self.canvas.xview("scroll", units, "units")
                        self.canvas.update_idletasks()
                else:
                    if self.canvas.yview() != (0.0, 1.0):
                        self.canvas.yview("scroll", units, "units")
                        self.canvas.update_idletasks()




class WorkSelectorModal(ctk.CTkToplevel):
    def __init__(self, master, courses: List[CourseReport], on_select_callback):
        super().__init__(master)
        self.title("Выбор дисциплины и работы — AI-Решение")
        self.geometry("560x360")
        self.resizable(False, False)
        self.configure(fg_color="#000000")
        self.transient(master)
        self.attributes("-topmost", True)
        self.courses = courses
        self.on_select_callback = on_select_callback

        pad = 24
        lbl_head = ctk.CTkLabel(
            self,
            text="Запуск AI-Решения по дисциплине",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color="#f4f4f5",
        )
        lbl_head.pack(anchor="w", padx=pad, pady=(22, 4))

        lbl_desc = ctk.CTkLabel(
            self,
            text="Выберите предмет из списка и укажите название работы (лабораторная, расчетная, реферат).",
            font=ctk.CTkFont(size=12),
            text_color="#a1a1aa",
            wraplength=510,
            justify="left",
        )
        lbl_desc.pack(anchor="w", padx=pad, pady=(0, 16))

        # Выбор дисциплины
        lbl_c = ctk.CTkLabel(self, text="Дисциплина:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#f4f4f5")
        lbl_c.pack(anchor="w", padx=pad, pady=(0, 4))

        course_names = [c.course_name for c in self.courses] if self.courses else ["Объектно-ориентированное программирование"]
        self.selected_cname = ctk.StringVar(value=course_names[0])
        self.opt_course = ctk.CTkOptionMenu(
            self,
            values=course_names,
            variable=self.selected_cname,
            command=self._on_course_changed,
            fg_color="#0a0a0a",
            button_color="#181818",
            button_hover_color="#262626",
            text_color="#f4f4f5",
            dropdown_fg_color="#0a0a0a",
            dropdown_text_color="#f4f4f5",
            dropdown_hover_color="#181818",
            height=32,
        )
        self.opt_course.pack(fill="x", padx=pad, pady=(0, 12))

        # Название работы
        lbl_w = ctk.CTkLabel(self, text="Название работы:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#f4f4f5")
        lbl_w.pack(anchor="w", padx=pad, pady=(0, 4))

        self.entry_work = ctk.CTkEntry(
            self,
            placeholder_text="Лабораторная работа № 1",
            font=ctk.CTkFont(size=13),
            fg_color="#000000",
            border_color="#1f1f1f",
            text_color="#f4f4f5",
            height=34,
        )
        self.entry_work.insert(0, "Лабораторная работа № 1")
        self.entry_work.pack(fill="x", padx=pad, pady=(0, 20))

        # Кнопки управления
        btn_box = ctk.CTkFrame(self, fg_color="transparent")
        btn_box.pack(fill="x", padx=pad, pady=(0, 20))

        btn_cancel = ctk.CTkButton(
            btn_box,
            text="Отмена",
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            text_color="#a1a1aa",
            border_width=1,
            border_color="#222222",
            width=100,
            command=self.destroy,
        )
        btn_cancel.pack(side="left")

        btn_ok = ctk.CTkButton(
            btn_box,
            text="Перейти к AI-Решению",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#08200f",
            hover_color="#0d3319",
            text_color="#34d399",
            border_width=1,
            border_color="#0d3319",
            command=self._on_confirm,
        )
        btn_ok.pack(side="right")

        # Инициализируем первое значение работы если есть
        self._on_course_changed(self.selected_cname.get())

    def _on_course_changed(self, choice):
        for c in self.courses:
            if c.course_name == choice and c.items:
                for it in c.items:
                    if it.status == WorkStatus.NOT_DONE:
                        self.entry_work.delete(0, "end")
                        self.entry_work.insert(0, it.assignment_title)
                        return
                self.entry_work.delete(0, "end")
                self.entry_work.insert(0, c.items[0].assignment_title)
                return

    def _on_confirm(self):
        cname = self.selected_cname.get()
        wtitle = self.entry_work.get().strip() or "Лабораторная работа № 1"
        target_course = None
        for c in self.courses:
            if c.course_name == cname:
                target_course = c
                break
        self.destroy()
        self.on_select_callback(target_course, cname, wtitle)


class GradebookModal(ctk.CTkToplevel):
    """Модальное окно детальной ведомости БРС (Балльно-рейтинговой системы) по предмету."""

    def __init__(self, master, course: CourseReport, parser):
        super().__init__(master)
        self.title(f"Ведомость БРС — {course.course_name}")
        self.geometry("780x540")
        self.minsize(640, 420)
        self.configure(fg_color="#000000")
        self.transient(master)
        self.lift()
        self.focus_force()

        self.course = course
        self.parser = parser

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # Заголовок
        header = ctk.CTkFrame(self, fg_color="#050505", corner_radius=0, border_width=1, border_color="#141414")
        header.grid(row=0, column=0, sticky="ew")

        ctk.CTkLabel(
            header,
            text=f"ВЕДОМОСТЬ БРС: {course.course_name.upper()}",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color="#f4f4f5",
        ).pack(side="left", padx=20, pady=12)

        pts_str = f"Итого баллов: {course.current_points:.1f} / {course.max_points:.0f}" if course.max_points else f"Баллов: {course.current_points:.1f}"
        self.lbl_total_pts = ctk.CTkLabel(
            header,
            text=pts_str,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#34d399",
        )
        self.lbl_total_pts.pack(side="right", padx=20, pady=12)

        # Полоса прогресса БРС
        prog_frame = ctk.CTkFrame(self, fg_color="#080808", corner_radius=0, border_width=1, border_color="#141414")
        prog_frame.grid(row=1, column=0, sticky="ew")

        self.progress = ctk.CTkProgressBar(prog_frame, height=8, corner_radius=4, progress_color="#34d399")
        ratio = min(1.0, max(0.0, course.current_points / course.max_points)) if course.max_points > 0 else 0.0
        self.progress.set(ratio)
        self.progress.pack(fill="x", padx=20, pady=10)

        # Таблица оценок
        self.scroll = ctk.CTkScrollableFrame(self, fg_color="#000000")
        self.scroll.grid(row=2, column=0, sticky="nsew", padx=15, pady=10)

        self.lbl_loading = ctk.CTkLabel(
            self.scroll,
            text="Загрузка ведомости оценок из Moodle...",
            font=ctk.CTkFont(size=12),
            text_color="#a1a1aa",
        )
        self.lbl_loading.pack(pady=30)

        if course.grade_rows:
            self._populate_rows(course.grade_rows)
        elif course.course_id:
            threading.Thread(target=self._fetch_bg, daemon=True).start()
        else:
            self.lbl_loading.configure(text="Ведомость БРС для данного курса пока не заполнена в Moodle.")

    def _fetch_bg(self):
        try:
            gb = self.parser.get_course_gradebook(self.course.course_id, self.course.course_name)
            rows = [
                {
                    "item_name": r.item_name,
                    "grade_raw": r.grade_raw,
                    "range_raw": r.range_raw,
                    "feedback": r.feedback,
                    "is_total": r.is_total,
                }
                for r in gb.rows
            ]
            self.course.current_points = gb.current_points
            self.course.max_points = gb.max_points
            self.course.grade_rows = rows
            self.after(0, lambda: self._on_loaded(rows))
        except Exception as e:
            self.after(0, lambda: self.lbl_loading.configure(text=f"Не удалось загрузить ведомость: {e}"))

    def _on_loaded(self, rows: List[dict]):
        pts_str = f"Итого баллов: {self.course.current_points:.1f} / {self.course.max_points:.0f}"
        self.lbl_total_pts.configure(text=pts_str)
        ratio = min(1.0, max(0.0, self.course.current_points / self.course.max_points)) if self.course.max_points > 0 else 0.0
        self.progress.set(ratio)
        self._populate_rows(rows)

    def _populate_rows(self, rows: List[dict]):
        self.lbl_loading.destroy()
        if not rows:
            ctk.CTkLabel(
                self.scroll,
                text="В электронном журнале Moodle пока нет выставленных баллов.",
                font=ctk.CTkFont(size=12),
                text_color="#71717a",
            ).pack(pady=30)
            return

        for r in rows:
            is_tot = r.get("is_total", False)
            row_f = ctk.CTkFrame(
                self.scroll,
                fg_color="#111827" if is_tot else "#0a0a0a",
                corner_radius=6,
                border_width=1,
                border_color="#1f2937" if is_tot else "#181818",
            )
            row_f.pack(fill="x", padx=6, pady=3)

            ctk.CTkLabel(
                row_f,
                text=r.get("item_name", ""),
                font=ctk.CTkFont(size=12, weight="bold" if is_tot else "normal"),
                text_color="#f4f4f5",
                anchor="w",
                wraplength=420,
                justify="left",
            ).pack(side="left", padx=12, pady=8, fill="x", expand=True)

            rng = r.get("range_raw", "")
            rng_txt = f"Диапазон: {rng}" if rng else ""
            if rng_txt:
                ctk.CTkLabel(
                    row_f,
                    text=rng_txt,
                    font=ctk.CTkFont(size=11),
                    text_color="#71717a",
                ).pack(side="right", padx=10)

            g_val = r.get("grade_raw", "-")
            ctk.CTkLabel(
                row_f,
                text=f"Балл: {g_val}",
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color="#34d399" if g_val not in ("-", "", "0") else "#a1a1aa",
            ).pack(side="right", padx=12)

            fb = r.get("feedback", "")
            if fb:
                ctk.CTkLabel(
                    row_f,
                    text=f"💬 {fb[:60]}",
                    font=ctk.CTkFont(size=11),
                    text_color="#facc15",
                ).pack(side="right", padx=8)


class AssignmentViewerModal(ctk.CTkToplevel):
    """Модальное окно быстрого просмотра условия работы, вложений и замечаний преподавателя из Moodle."""

    def __init__(self, master, course: Optional[CourseReport], item: ComparedItem, parser, on_open_report_cb=None):
        super().__init__(master)
        self.title(f"Условие и рецензия — {item.assignment_title}")
        self.geometry("820x620")
        self.minsize(680, 480)
        self.configure(fg_color="#000000")
        self.transient(master)
        self.lift()
        self.focus_force()

        self.course = course
        self.item = item
        self.parser = parser
        self.on_open_report_cb = on_open_report_cb
        self.loaded_info: dict = {}

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Верхняя панель
        top = ctk.CTkFrame(self, fg_color="#050505", corner_radius=0, border_width=1, border_color="#141414")
        top.grid(row=0, column=0, sticky="ew")

        ctk.CTkLabel(
            top,
            text=f"{item.course_name} • {item.assignment_title}",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#f4f4f5",
        ).pack(side="left", padx=18, pady=12)

        if self.on_open_report_cb is not None:
            btn_report = ctk.CTkButton(
                top,
                text="Сформировать отчёт",
                font=ctk.CTkFont(size=12, weight="bold"),
                fg_color="#08200f",
                hover_color="#0d3319",
                text_color="#34d399",
                border_width=1,
                border_color="#0d3319",
                height=30,
                command=self._open_in_report,
            )
            btn_report.pack(side="right", padx=15, pady=10)

        self.btn_dl_atts = ctk.CTkButton(
            top,
            text="📥 Скачать вложения в папку",
            font=ctk.CTkFont(size=11),
            fg_color="#141414",
            hover_color="#222222",
            text_color="#f4f4f5",
            border_width=1,
            border_color="#262626",
            height=30,
            state="disabled",
            command=self._download_all_attachments,
        )
        self.btn_dl_atts.pack(side="right", padx=5, pady=10)

        # Текстовая область просмотра
        self.txt_view = ctk.CTkTextbox(
            self,
            font=ctk.CTkFont(size=12),
            wrap="word",
            fg_color="#050505",
            border_width=1,
            border_color="#181818",
            text_color="#f4f4f5",
        )
        self.txt_view.grid(row=1, column=0, sticky="nsew", padx=15, pady=12)
        self.txt_view.insert("1.0", "Загрузка условий задания, статуса проверки и комментариев преподавателя из Moodle...")

        if item.moodle_url:
            threading.Thread(target=self._fetch_bg, daemon=True).start()
        else:
            self.txt_view.delete("1.0", "end")
            self.txt_view.insert("1.0", "Ссылка на задание в Moodle отсутствует (локальная работа).")

    def _fetch_bg(self):
        try:
            info = self.parser.get_assignment_instructions_and_files(self.item.moodle_url)
            self.loaded_info = info
            self.after(0, lambda: self._render_info(info))
        except Exception as e:
            self.after(0, lambda: self.txt_view.insert("end", f"\n\nОшибка загрузки: {e}"))

    def _render_info(self, info: dict):
        self.txt_view.delete("1.0", "end")
        blocks = []
        blocks.append(f"ДИСЦИПЛИНА: {self.item.course_name}")
        blocks.append(f"РАБОТА: {self.item.assignment_title}")
        if info.get("theme"):
            blocks.append(f"ТЕМА: {info['theme']}")
        blocks.append(f"СТАТУС: {self.item.status_label}  |  СРОК: {self.item.due_date}")

        sub_st = info.get("submission_status", "")
        grd_st = info.get("grading_status", "")
        grd_val = info.get("grade", "") or self.item.grade
        if sub_st or grd_st or grd_val:
            blocks.append(f"ДАННЫЕ MOODLE: Отправка: {sub_st or '-'} | Проверка: {grd_st or '-'} | Оценка: {grd_val or '-'}")

        fb = info.get("feedback_comment", "").strip()
        if fb:
            blocks.append(
                "\n==========================================================\n"
                "💬 ЗАМЕЧАНИЯ / КОММЕНТАРИЙ ПРЕПОДАВАТЕЛЯ:\n"
                f"{fb}\n"
                "=========================================================="
            )

        intro = info.get("intro_text", "").strip()
        if intro:
            blocks.append(f"\n--- ОПИСАНИЕ И УСЛОВИЯ ЗАДАНИЯ ---\n{intro}")

        atts = info.get("attachments", [])
        if atts:
            att_lines = [f"• {a['name']}" for a in atts]
            blocks.append("\n--- ПРИКРЕПЛЕННЫЕ ФАЙЛЫ И МЕТОДИЧКИ ---\n" + "\n".join(att_lines))
            self.btn_dl_atts.configure(state="normal", text=f"📥 Скачать вложения ({len(atts)})")

        self.txt_view.insert("1.0", "\n".join(blocks))

    def _download_all_attachments(self):
        atts = self.loaded_info.get("attachments", [])
        if not atts:
            return
        folder = self.item.local_folder_path
        if not folder:
            c_name = self.course.local_folder_matched if (self.course and self.course.local_folder_matched) else self.item.course_name
            safe_c = re.sub(r'[\\/*?:"<>|]', "", c_name).strip()
            safe_w = re.sub(r'[\\/*?:"<>|]', "", self.item.assignment_title).strip()
            folder = config.MAIN_DIR / safe_c / safe_w
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)

        self.btn_dl_atts.configure(state="disabled", text="Скачивание...")

        def _bg_dl():
            count = 0
            for a in atts:
                dest = folder / a["name"]
                if self.parser.download_attachment(a["url"], dest):
                    count += 1
            self.after(
                0,
                lambda: messagebox.showinfo(
                    "Вложения скачаны",
                    f"Скачано файлов: {count} из {len(atts)}\nПапка: {folder}",
                    parent=self,
                ),
            )
            self.after(0, lambda: self.btn_dl_atts.configure(state="normal", text=f"📥 Скачано ({count})"))

        threading.Thread(target=_bg_dl, daemon=True).start()

    def _open_in_report(self):
        self.destroy()
        if callable(self.on_open_report_cb):
            self.on_open_report_cb(self.course, self.item)


class ModernStudentTracker(ctk.CTk):

    def __init__(self):
        super().__init__()

        self.title("КФ МГТУ им. Н.Э. Баумана — Трекер учебных работ")
        self.geometry("1180x760")
        self.minsize(980, 640)
        self.configure(fg_color="#000000")

        self._search_timer = None

        # Application state
        self.engine = DiffEngine()
        self.backup_mgr = BackupManager()
        self.matcher = SmartMatcher()
        self.current_report: Optional[SystemReport] = None
        self.current_tab = "all"  # 'all', 'todo', 'ready_local', 'done', 'settings'
        self.search_query = ""

        # Кэш отрисованных карточек для мгновенной фильтрации без пересоздания виджетов
        self._rendered_cards: List[dict] = []
        self._rendered_report_id: Optional[int] = None
        self._in_settings_view: bool = False
        self._empty_filter_label: Optional[ctk.CTkLabel] = None

        # Tray & background monitoring state
        self.minimize_to_tray_on_close = False
        self.enable_tray_notifications = False
        self._tray_notified_once = False
        self.tray_icon: Optional[pystray.Icon] = None
        self.is_shutting_down = False
        self._refresh_lock = threading.Lock()

        self._set_window_icon()
        self._build_ui()
        self._init_tray_icon()
        self.protocol("WM_DELETE_WINDOW", self.on_window_close)

        # Мгновенная загрузка данных из локального кеша (Stale-While-Revalidate)
        cached = self.engine.load_report_cache()
        if cached:
            self.current_report = cached
            self._update_stats_ui(cached)
            self.render_content()
            self.set_status("Показаны сохраненные данные. Проверяем обновления...")

        # Фоновый прогрев тяжелых модулей (генератор ГОСТ) после появления окна
        self.after(600, lambda: threading.Thread(target=self._warmup_heavy_modules, daemon=True).start())

        # Автоматическая проверка обновлений в фоне или запрос авторизации
        if not has_configured_credentials():
            self.set_status("Требуется авторизация в Moodle. Нажмите для входа.")
            self.after(350, self._prompt_first_run_login)
        else:
            self.after(300, self.start_refresh)

        # Периодическая фоновая проверка каждые 30 минут
        self.after(30 * 60 * 1000, self._auto_refresh_tick)

    def _warmup_heavy_modules(self):
        """В фоне подгружает тяжелые модули, чтобы открытие диалогов происходило за 0 мс."""
        try:
            _get_report_dialog_cls()
        except Exception:
            pass

    def _build_ui(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ==============================================================
        # ЛЕВАЯ ПАНЕЛЬ (SIDEBAR) — ГЛУБОКИЙ ЧЕРНЫЙ
        # ==============================================================
        self.sidebar = ctk.CTkFrame(self, width=260, corner_radius=0, fg_color="#050505", border_width=1, border_color="#141414")
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_rowconfigure(10, weight=1)

        # Логотип и заголовок
        lbl_brand = ctk.CTkLabel(
            self.sidebar,
            text="КФ МГТУ им. Баумана",
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color="#f4f4f5",
        )
        lbl_brand.grid(row=0, column=0, padx=20, pady=(20, 2), sticky="w")

        lbl_subbrand = ctk.CTkLabel(
            self.sidebar,
            text="Трекер учебных работ",
            font=ctk.CTkFont(size=13),
            text_color="#a1a1aa",
        )
        lbl_subbrand.grid(row=1, column=0, padx=20, pady=(0, 15), sticky="w")

        # Информация о студенте
        student_card = ctk.CTkFrame(self.sidebar, fg_color="#0a0a0a", corner_radius=8, border_width=1, border_color="#181818", cursor="hand2")
        student_card.grid(row=2, column=0, padx=15, pady=(0, 15), sticky="ew")

        lbl_user_icon = ctk.CTkLabel(student_card, text="[Студент]", font=ctk.CTkFont(size=11, weight="bold"), text_color="#f4f4f5")
        lbl_user_icon.pack(side="left", padx=(10, 5), pady=8)

        disp_user = BMSTU_LOGIN if BMSTU_LOGIN else "Вход в аккаунт"
        self.lbl_user = ctk.CTkLabel(
            student_card,
            text=f"{disp_user}\nКалужский филиал",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#e4e4e7",
            justify="left",
            cursor="hand2",
        )
        self.lbl_user.pack(side="left", padx=5, pady=8)
        self.lbl_user.bind("<Button-1>", lambda e: self.open_account_dialog())
        student_card.bind("<Button-1>", lambda e: self.open_account_dialog())
        lbl_user_icon.bind("<Button-1>", lambda e: self.open_account_dialog())

        # Главная кнопка синхронизации
        self.btn_refresh = ctk.CTkButton(
            self.sidebar,
            text="Синхронизация Moodle",
            command=self.start_refresh,
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#262626",
            border_width=1,
            text_color="#ffffff",
            height=36,
            corner_radius=8,
        )
        self.btn_refresh.grid(row=3, column=0, padx=15, pady=4, sticky="ew")

        # Кнопка генератора титульников и отчетов
        self.btn_report_gen = ctk.CTkButton(
            self.sidebar,
            text="Титульный лист и отчет",
            command=self.open_general_report_dialog,
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color="#08200f",
            hover_color="#0d3319",
            text_color="#34d399",
            border_width=1,
            border_color="#0d3319",
            height=34,
            corner_radius=8,
        )
        self.btn_report_gen.grid(row=4, column=0, padx=15, pady=4, sticky="ew")

        # Кнопка бэкапа файлов
        self.btn_backup = ctk.CTkButton(
            self.sidebar,
            text="Резервная копия",
            command=self.run_backup_only,
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
            height=30,
            corner_radius=8,
        )
        self.btn_backup.grid(row=6, column=0, padx=15, pady=3, sticky="ew")

        # Кнопка создания компактного ZIP-снимка
        self.btn_snapshot = ctk.CTkButton(
            self.sidebar,
            text="Создать ZIP-архив",
            command=self.run_snapshot_only,
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
            height=30,
            corner_radius=8,
        )
        self.btn_snapshot.grid(row=7, column=0, padx=15, pady=3, sticky="ew")

        # Переключатель: только предметы из расписания (2 курс)
        self.switch_schedule = ctk.CTkSwitch(
            self.sidebar,
            text="Только 2 курс (расписание)",
            command=self.start_refresh,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#f4f4f5",
            progress_color="#34d399",
        )
        self.switch_schedule.select()  # По умолчанию включено!
        self.switch_schedule.grid(row=8, column=0, padx=16, pady=(6, 4), sticky="w")

        # Карточка суммарной статистики
        self.stats_card = ctk.CTkFrame(self.sidebar, fg_color="#0a0a0a", corner_radius=8, border_width=1, border_color="#181818")
        self.stats_card.grid(row=9, column=0, padx=15, pady=(10, 10), sticky="ew")

        lbl_stat_head = ctk.CTkLabel(
            self.stats_card,
            text="СВОДКА СДАЧИ",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#a1a1aa",
        )
        lbl_stat_head.pack(anchor="w", padx=12, pady=(10, 4))

        self.lbl_stat_total = ctk.CTkLabel(
            self.stats_card,
            text="Всего заданий: -",
            font=ctk.CTkFont(size=12),
            text_color="#f4f4f5",
        )
        self.lbl_stat_total.pack(anchor="w", padx=12, pady=1)

        self.lbl_stat_submitted = ctk.CTkLabel(
            self.stats_card,
            text="Сдано: -",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#34d399",
        )
        self.lbl_stat_submitted.pack(anchor="w", padx=12, pady=1)

        self.lbl_stat_local = ctk.CTkLabel(
            self.stats_card,
            text="На ПК: -",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#facc15",
        )
        self.lbl_stat_local.pack(anchor="w", padx=12, pady=1)

        self.lbl_stat_todo = ctk.CTkLabel(
            self.stats_card,
            text="К выполнению: -",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#f87171",
        )
        self.lbl_stat_todo.pack(anchor="w", padx=12, pady=(1, 10))

        # Быстрые кнопки папок
        lbl_folders = ctk.CTkLabel(
            self.sidebar,
            text="ПАПКИ С РАБОТАМИ",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#71717a",
        )
        lbl_folders.grid(row=10, column=0, padx=15, pady=(8, 4), sticky="w")

        self.btn_main_dir = ctk.CTkButton(
            self.sidebar,
            text=f"Основная папка ({config.MAIN_DIR.name})",
            command=lambda: self.open_in_explorer(config.MAIN_DIR),
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
            anchor="w",
            height=30,
        )
        self.btn_main_dir.grid(row=11, column=0, padx=15, pady=3, sticky="ew")

        self.btn_backup_dir = ctk.CTkButton(
            self.sidebar,
            text=f"Резервная папка ({config.BACKUP_DIR.name})",
            command=lambda: self.open_in_explorer(config.BACKUP_DIR),
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
            anchor="w",
            height=30,
        )
        self.btn_backup_dir.grid(row=12, column=0, padx=15, pady=3, sticky="ew")

        # Кнопка сворачивания в трей (без уведомлений и звуков)
        self.btn_tray = ctk.CTkButton(
            self.sidebar,
            text="Свернуть в трей",
            command=lambda: self.hide_to_tray(notify=False),
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#a1a1aa",
            height=30,
        )
        self.btn_tray.grid(row=13, column=0, padx=15, pady=6, sticky="ew")

        # Статус-бар внизу сайдбара
        self.sidebar.grid_rowconfigure(13, weight=1)
        self.lbl_status = ctk.CTkLabel(
            self.sidebar,
            text="Готов к работе",
            font=ctk.CTkFont(size=11),
            text_color="#71717a",
            wraplength=220,
            justify="left",
        )
        self.lbl_status.grid(row=14, column=0, padx=15, pady=(10, 15), sticky="w")

        # ==============================================================
        # ПРАВАЯ ЧАСТЬ (ОСНОВНОЙ КОНТЕНТ) — ГЛУБОКИЙ ЧЕРНЫЙ
        # ==============================================================
        self.content_frame = ctk.CTkFrame(self, fg_color="#000000", corner_radius=0)
        self.content_frame.grid(row=0, column=1, sticky="nsew", padx=0, pady=0)
        self.content_frame.grid_rowconfigure(2, weight=1)
        self.content_frame.grid_columnconfigure(0, weight=1)

        # 1. Шапка с вкладками и общим прогрессом
        top_header = ctk.CTkFrame(self.content_frame, fg_color="#050505", corner_radius=0, height=65, border_width=1, border_color="#141414")
        top_header.grid(row=0, column=0, sticky="ew")
        top_header.grid_columnconfigure(1, weight=1)

        # Прогресс-бар
        prog_box = ctk.CTkFrame(top_header, fg_color="transparent")
        prog_box.pack(side="right", padx=20, pady=12)

        self.lbl_progress_text = ctk.CTkLabel(
            prog_box,
            text="Сдано: 0%",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#34d399",
        )
        self.lbl_progress_text.pack(anchor="e")

        self.progress_bar = ctk.CTkProgressBar(prog_box, width=180, height=8, corner_radius=4, progress_color="#34d399")
        self.progress_bar.set(0.0)
        self.progress_bar.pack(pady=4)

        # Вкладки фильтрации
        tabs_box = ctk.CTkFrame(top_header, fg_color="transparent")
        tabs_box.pack(side="left", padx=15, pady=12)

        self.tab_buttons: Dict[str, ctk.CTkButton] = {}
        tab_defs = [
            ("all", "Все предметы"),
            ("todo", "Не сделано"),
            ("ready_local", "Готово на ПК"),
            ("done", "Сдано"),
            ("settings", "Настройки"),
        ]

        for tab_id, tab_title in tab_defs:
            is_active = (tab_id == "all")
            btn = ctk.CTkButton(
                tabs_box,
                text=tab_title,
                command=lambda t=tab_id: self.switch_tab(t),
                font=ctk.CTkFont(size=12, weight="bold"),
                fg_color="#1f1f1f" if is_active else "#0a0a0a",
                hover_color="#181818",
                border_color="#1c1c1c",
                border_width=1,
                text_color="#ffffff" if is_active else "#a1a1aa",
                height=32,
                corner_radius=6,
            )
            btn.pack(side="left", padx=4)
            self.tab_buttons[tab_id] = btn

        # 2. Панель поиска
        search_bar = ctk.CTkFrame(self.content_frame, fg_color="#050505", height=45, border_width=1, border_color="#141414")
        search_bar.grid(row=1, column=0, sticky="ew", padx=15, pady=(10, 5))

        lbl_search_icon = ctk.CTkLabel(search_bar, text="Поиск:", font=ctk.CTkFont(size=11, weight="bold"), text_color="#a1a1aa")
        lbl_search_icon.pack(side="left", padx=(12, 6), pady=6)

        self.entry_search = ctk.CTkEntry(
            search_bar,
            placeholder_text="Поиск по названию задания, предмету или преподавателю...",
            font=ctk.CTkFont(size=12),
            fg_color="#000000",
            border_color="#1c1c1c",
            text_color="#f4f4f5",
            height=32,
            corner_radius=6,
        )
        self.entry_search.pack(side="left", fill="x", expand=True, padx=(0, 10), pady=6)
        self.entry_search.bind("<KeyRelease>", self.on_search_changed)

        btn_clear_search = ctk.CTkButton(
            search_bar,
            text="X",
            width=30,
            height=30,
            command=self.clear_search,
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
        )
        btn_clear_search.pack(side="right", padx=(0, 8))

        # 3. Скроллируемая область контента — ЧИСТЫЙ ГЛУБОКИЙ ЧЕРНЫЙ
        self.scroll_frame = ctk.CTkScrollableFrame(
            self.content_frame,
            fg_color="#000000",
            label_text="",
        )
        self.scroll_frame.grid(row=2, column=0, sticky="nsew", padx=15, pady=(5, 15))
        self.scroll_controller = SmoothScrollController(self.scroll_frame)

    def set_status(self, text: str):
        self.lbl_status.configure(text=text)

    def switch_tab(self, tab_id: str):
        self.current_tab = tab_id
        for tid, btn in self.tab_buttons.items():
            is_active = (tid == tab_id)
            btn.configure(
                fg_color="#1f1f1f" if is_active else "#0a0a0a",
                text_color="#ffffff" if is_active else "#a1a1aa",
            )
        self.render_content()

    def on_search_changed(self, event=None):
        if hasattr(self, "_search_timer") and self._search_timer:
            self.after_cancel(self._search_timer)
        self._search_timer = self.after(250, self._apply_search)

    def _apply_search(self):
        self.search_query = self.entry_search.get().strip().lower()
        self.render_content()

    def clear_search(self):
        self.entry_search.delete(0, "end")
        self.search_query = ""
        self.render_content()

    def open_in_explorer(self, path: Union[Path, str]):
        p = Path(path)
        if sys.platform != "win32":
            return
        try:
            if p.is_file():
                os.startfile(p)
            else:
                p.mkdir(parents=True, exist_ok=True)
                os.startfile(p)
        except Exception as e:
            logger.warning("Не удалось открыть путь в проводнике: %s (%s)", p, e)

    def open_url(self, url: str):
        if url:
            webbrowser.open(url)

    def _prompt_first_run_login(self):
        open_login_dialog(
            self,
            on_success_callback=self._on_login_success,
            can_cancel=True,
            prefill=False,
        )

    def open_account_dialog(self):
        open_login_dialog(
            self,
            on_success_callback=self._on_login_success,
            can_cancel=True,
            prefill=True,
        )

    def _on_login_success(self, login: str, password: str):
        import config
        disp_login = login or config.BMSTU_LOGIN or "Студент"
        self.lbl_user.configure(text=f"{disp_login}\nКалужский филиал")
        # Безопасное обновление через унифицированный метод
        if hasattr(self.engine, "update_credentials"):
            self.engine.update_credentials(login, password, getattr(config, "STUDENT_GROUP", ""))
        else:
            self.engine.auth.update_credentials(login, password)
        self.engine.scanner.root_dir = config.MAIN_DIR
        self.backup_mgr.source_dir = config.MAIN_DIR
        self.backup_mgr.target_dir = config.BACKUP_DIR
        self._refresh_folder_buttons()
        self.set_status("Учетные данные сохранены. Запуск синхронизации...")
        if self.current_tab == "settings":
            self.render_content()
        self.start_refresh()

    def _check_semester_rollover_suggestion(self):
        """Проверяет необходимость переключения группы при смене семестра (например, 31Б -> 41Б)."""
        import config

        ctx = get_current_academic_context()
        cur_group = getattr(config, "STUDENT_GROUP", "") or ""

        # Анализируем номер семестра в текущей группе
        m = re.search(r'(\d)(\d)', cur_group)
        if not m:
            return

        current_sem = int(m.group(1))
        # Если календарно идет весенний семестр, а группа все еще нечетная (осенняя)
        if ctx.is_spring_semester and (current_sem % 2 != 0):
            suggested_group = calculate_next_semester_group(cur_group)
            if suggested_group:
                # Проверяем, не отказывался ли пользователь ранее
                already_prompted = vault.get(f"DISMISSED_ROLLOVER_{suggested_group}", "")
                if already_prompted:
                    return

                ask = messagebox.askyesno(
                    "Смена учебного семестра",
                    f"Наступил весенний семестр ({current_sem + 1}-й семестр)!\n\n"
                    f"Ваша текущая группа: {cur_group}\n"
                    f"Рекомендуемая группа: {suggested_group}\n\n"
                    f"Переключить трекер на {suggested_group} и загрузить новое расписание?",
                    parent=self,
                )
                if ask:
                    save_user_credentials(
                        login=config.BMSTU_LOGIN,
                        password=config.BMSTU_PASSWORD,
                        student_group=suggested_group,
                    )
                    self.engine.update_credentials(config.BMSTU_LOGIN, config.BMSTU_PASSWORD, suggested_group)
                    # Очистка старого кэша для загрузки нового расписания
                    if hasattr(config, "SCHEDULE_CACHE_FILE") and config.SCHEDULE_CACHE_FILE.exists():
                        try:
                            config.SCHEDULE_CACHE_FILE.unlink()
                        except Exception as e:
                            logger.warning("Не удалось удалить кэш расписания: %s", e)
                    self.set_status(f"Группа обновлена на {suggested_group}. Загрузка расписания {current_sem + 1} семестра...")
                else:
                    vault.set(f"DISMISSED_ROLLOVER_{suggested_group}", "1")

    def start_refresh(self):
        if not has_configured_credentials():
            self.set_status("Требуется авторизация в Moodle.")
            self.open_account_dialog()
            return
        self._check_semester_rollover_suggestion()
        self.btn_refresh.configure(state="disabled", text="Загрузка...")
        self.set_status("Опрос Moodle и проверка файлов на ПК...")
        threading.Thread(target=self._async_refresh, daemon=True).start()

    def _refresh_folder_buttons(self):
        if hasattr(self, "btn_main_dir"):
            self.btn_main_dir.configure(text=f"Основная папка ({config.MAIN_DIR.name})")
        if hasattr(self, "btn_backup_dir"):
            self.btn_backup_dir.configure(text=f"Резервная папка ({config.BACKUP_DIR.name})")

    def run_backup_only(self):
        def _bg():
            self.set_status(f"Копирование в резервную папку {self.backup_mgr.target_dir}...")
            stats = self.backup_mgr.sync()
            msg = f"Бэкап: скопировано {stats['copied']} новых файлов, пропущено {stats['skipped']}"
            self.set_status(msg)
            self.after(0, lambda: messagebox.showinfo("Резервное копирование", msg))

        threading.Thread(target=_bg, daemon=True).start()

    def run_snapshot_only(self):
        if hasattr(self, "btn_snapshot"):
            self.btn_snapshot.configure(state="disabled", text="Упаковка...")
        self.set_status(f"Создание ZIP-снимка учебных работ в {self.backup_mgr.target_dir / 'Snapshots'}...")

        def _bg():
            try:
                res = self.backup_mgr.create_snapshot()
                msg = (
                    f"[OK] Снимок успешно сохранен:\n\n"
                    f"• Архив: {res['snapshot_name']}\n"
                    f"• Упаковано файлов: {res['files_packed']}\n"
                    f"• Объем архива: {res['archive_size_mb']} МБ\n"
                    f"• Старых архивов удалено: {res['old_archives_cleaned']}\n"
                    f"• Всего архивов на диске: {res['retained_archives_count']} (макс. 3)\n\n"
                    f"Диск защищён от переполнения ротацией архивов."
                )
                self.after(0, lambda: self._on_snapshot_finished(res, msg))
            except Exception as e:
                self.after(0, lambda: self._on_snapshot_failed(str(e)))

        threading.Thread(target=_bg, daemon=True).start()

    def _on_snapshot_finished(self, res: dict, msg: str):
        if hasattr(self, "btn_snapshot"):
            self.btn_snapshot.configure(state="normal", text="Создать ZIP-снимок")
        self.set_status(f"ZIP-снимок готов ({res['archive_size_mb']} МБ). Ротация: {res['retained_archives_count']}/3")
        self.tray_notify(
            "ZIP-снимок создан",
            f"{res['snapshot_name']} ({res['archive_size_mb']} МБ). Хранятся {res['retained_archives_count']} архива."
        )
        messagebox.showinfo("ZIP-снимок учебных работ", msg)
        if self.current_tab == "settings":
            self.render_content()

    def _on_snapshot_failed(self, err: str):
        if hasattr(self, "btn_snapshot"):
            self.btn_snapshot.configure(state="normal", text="Создать ZIP-снимок")
        self.set_status(f"Ошибка архивации: {err}")
        messagebox.showerror("Ошибка создания снимка", f"Не удалось создать ZIP-снимок:\n{err}")

    def _create_tray_image(self, width: int = 64, height: int = 64) -> Image.Image:
        image = Image.new("RGBA", (width, height), color=(0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        # Синий круг с границей
        draw.ellipse((2, 2, width - 2, height - 2), fill=(2, 132, 199))
        # Верхняя шапка академической конфедератки (ромб)
        pts = [
            (width * 0.50, height * 0.28),
            (width * 0.82, height * 0.44),
            (width * 0.50, height * 0.60),
            (width * 0.18, height * 0.44),
        ]
        draw.polygon(pts, fill=(255, 255, 255))
        # Основание шапки
        draw.polygon(
            [
                (width * 0.32, height * 0.52),
                (width * 0.68, height * 0.52),
                (width * 0.64, height * 0.72),
                (width * 0.36, height * 0.72),
            ],
            fill=(224, 242, 254),
        )
        # Кисточка
        draw.line(
            [
                (width * 0.50, height * 0.44),
                (width * 0.82, height * 0.58),
                (width * 0.82, height * 0.72),
            ],
            fill=(250, 204, 21),
            width=2,
        )
        return image

    def _set_window_icon(self):
        try:
            self._icon_img = self._create_tray_image(64, 64)
            self._photo_icon = ImageTk.PhotoImage(self._icon_img)
            self.iconphoto(False, self._photo_icon)
        except Exception as e:
            logger.debug("Не удалось установить иконку окна: %s", e)

    def _init_tray_icon(self):
        try:
            img = self._create_tray_image(64, 64)
            menu = pystray.Menu(
                tray_item("Открыть трекер", lambda icon, item: self.after(0, self.show_window), default=True),
                tray_item("Проверить задания", lambda icon, item: self.after(0, self.start_refresh)),
                tray_item("Бэкап файлов в D:", lambda icon, item: self.after(0, self.run_backup_only)),
                tray_item("Создать ZIP-снимок", lambda icon, item: self.after(0, self.run_snapshot_only)),
                pystray.Menu.SEPARATOR,
                tray_item("Выход", lambda icon, item: self.after(0, self.quit_app)),
            )
            self.tray_icon = pystray.Icon("kfmgtu_tracker", img, "КФ МГТУ — Трекер работ", menu)
            threading.Thread(target=self.tray_icon.run, daemon=True).start()
        except Exception as e:
            logger.warning("Не удалось запустить системный трей: %s", e)
            self.tray_icon = None

    def show_window(self):
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()

    def hide_to_tray(self, notify: bool = False):
        self.withdraw()
        # Звук и уведомления при сворачивании в трей отключены

    def on_window_close(self):
        if self.minimize_to_tray_on_close:
            self.hide_to_tray(notify=False)
        else:
            self.quit_app()

    def quit_app(self):
        self.is_shutting_down = True
        try:
            if hasattr(self, "tray_icon") and self.tray_icon:
                self.tray_icon.stop()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        # Мягкое и чистое завершение процесса
        sys.exit(0)

    def tray_notify(self, title: str, message: str):
        if hasattr(self, "tray_icon") and self.tray_icon and self.enable_tray_notifications:
            try:
                self.tray_icon.notify(message, title)
            except Exception as e:
                logger.debug("Tray notification error: %s", e)

    def _auto_refresh_tick(self):
        if self.is_shutting_down:
            return
        try:
            if self.btn_refresh.cget("state") != "disabled":
                threading.Thread(target=self._async_background_check, daemon=True).start()
        except Exception:
            pass
        finally:
            if not self.is_shutting_down:
                self.after(30 * 60 * 1000, self._auto_refresh_tick)

    def _async_background_check(self):
        if not self._refresh_lock.acquire(blocking=False):
            logger.debug("Фоновая проверка пропущена: обновление уже выполняется.")
            return
        try:
            if self.is_shutting_down:
                return
            only_sched = True
            if hasattr(self, "switch_schedule") and self.switch_schedule is not None:
                only_sched = (self.switch_schedule.get() == 1)
            report = self.engine.generate_report(filter_by_schedule=only_sched)
            if self.is_shutting_down:
                return
            self.current_report = report
            self.after(0, self._update_stats_ui, report)
            if self.current_tab != "settings":
                self.after(0, self.render_content)
            if report.total_not_done > 0:
                self.tray_notify(
                    "КФ МГТУ — Напоминание",
                    f"У вас {report.total_not_done} несданных заданий по 2 курсу!"
                )
        except Exception as e:
            logger.debug("Auto background check error: %s", e)
        finally:
            self._refresh_lock.release()

    def _async_refresh(self):
        if not self._refresh_lock.acquire(blocking=False):
            logger.info("Обновление данных уже выполняется, повторный запуск пропущен.")
            return
        try:
            if self.is_shutting_down:
                return
            # 1. Получаем отчет с учетом фильтрации по расписанию LKS
            only_sched = True
            if hasattr(self, "switch_schedule") and self.switch_schedule is not None:
                only_sched = (self.switch_schedule.get() == 1)

            report = self.engine.generate_report(filter_by_schedule=only_sched)
            if not report.courses and only_sched:
                logger.info("С фильтром расписания найдено 0 курсов, выполняем повторную попытку без фильтра...")
                report = self.engine.generate_report(filter_by_schedule=False)

            if self.is_shutting_down:
                return

            # Защита от сбоев (VPN / недоступность серверов):
            # Если онлайн-опрос вернул 0 курсов, ни в коем случае не стираем экран!
            if not report.courses:
                cached = self.engine.load_report_cache()
                if cached and cached.courses:
                    logger.warning("Онлайн-обновление вернуло 0 курсов. Сохраняем локальные данные на экране.")
                    self.current_report = cached
                    self.after(0, lambda: self._on_offline_fallback(cached, "Moodle недоступен (сеть/VPN). Показан сохраненный отчет"))
                    return

            self.current_report = report

            # 2. Немедленно отрисовываем данные Moodle
            self.after(0, self._on_data_loaded, report, {})

            # 3. Асинхронно в фоне выполняем синхронизацию резервной копии
            threading.Thread(target=self._run_background_backup, daemon=True).start()
        except Exception as e:
            logger.warning("Ошибка при онлайн-обновлении: %s", e)
            cached = self.engine.load_report_cache()
            if cached and cached.courses:
                self.current_report = cached
                self.after(0, lambda: self._on_offline_fallback(cached, str(e)))
            else:
                self.after(0, lambda: self.set_status(f"Ошибка подключения: {e}"))
        finally:
            self._refresh_lock.release()
            if not self.is_shutting_down:
                self.after(0, lambda: self.btn_refresh.configure(state="normal", text="Обновить всё"))

    def _run_background_backup(self):
        try:
            b_stats = self.backup_mgr.sync()
            copied = b_stats.get("copied", 0)
            if copied > 0:
                self.after(0, lambda: self.set_status(f"Синхронизировано. В бэкап скопировано файлов: {copied}"))
        except Exception as e:
            logger.debug("Background backup error: %s", e)

    def _update_stats_ui(self, report: SystemReport):
        self.lbl_stat_total.configure(text=f"Всего заданий: {report.total_assignments}")
        self.lbl_stat_submitted.configure(text=f"Сдано: {report.total_submitted}")
        self.lbl_stat_local.configure(text=f"Готово на ПК: {report.total_done_not_submitted}")
        self.lbl_stat_todo.configure(text=f"Не сделано: {report.total_not_done}")

        percent = (report.total_submitted / report.total_assignments) if report.total_assignments else 0.0
        self.progress_bar.set(percent)
        self.lbl_progress_text.configure(text=f"Сдано: {int(percent * 100)}% ({report.total_submitted}/{report.total_assignments})")

    def _on_data_loaded(self, report: SystemReport, b_stats: dict):
        self._update_stats_ui(report)
        copied = b_stats.get("copied", 0)
        if copied:
            self.set_status(f"Синхронизировано. В бэкап скопировано: {copied} файлов.")
        else:
            self.set_status(f"Данные обновлены. Предметов: {len(report.courses)}, заданий: {report.total_assignments}.")
        self.render_content()

    def _on_offline_fallback(self, report: SystemReport, err_msg: str):
        self._update_stats_ui(report)
        self.set_status("[Офлайн] Показаны данные последнего сохранения")
        self.render_content()

    def _item_matches_filter(self, course: CourseReport, item: ComparedItem) -> bool:
        if self.current_tab == "todo" and item.status != WorkStatus.NOT_DONE:
            return False
        elif self.current_tab == "ready_local" and item.status != WorkStatus.DONE_NOT_SUBMITTED:
            return False
        elif self.current_tab == "done" and item.status not in (WorkStatus.SUBMITTED, WorkStatus.GRADED):
            return False

        if self.search_query:
            match_search = (
                self.search_query in item.assignment_title.lower()
                or self.search_query in course.course_name.lower()
                or any(self.search_query in t.lower() for t in course.teachers)
                or (item.local_folder_name and self.search_query in item.local_folder_name.lower())
            )
            if not match_search:
                return False
        return True

    def _filter_existing_cards_fast(self):
        """Мгновенная фильтрация уже созданных карточек и строк без пересоздания виджетов (< 5 мс)."""
        visible_courses = 0
        for meta in self._rendered_cards:
            course: CourseReport = meta["course"]
            card: ctk.CTkFrame = meta["card"]
            rows: List[tuple] = meta["rows"]
            empty_row: Optional[ctk.CTkFrame] = meta.get("empty_row")

            shown_items = 0
            for item, row_widget in rows:
                if self._item_matches_filter(course, item):
                    row_widget.pack(fill="x", padx=12, pady=3)
                    shown_items += 1
                else:
                    row_widget.pack_forget()

            show_card = False
            if shown_items > 0:
                show_card = True
            elif self.current_tab == "all" and (not self.search_query or self.search_query in course.course_name.lower()):
                show_card = True

            if show_card:
                if empty_row is not None and not rows:
                    empty_row.pack(fill="x", padx=12, pady=6)
                card.pack(fill="x", expand=True, padx=5, pady=8)
                visible_courses += 1
            else:
                card.pack_forget()

        if self._empty_filter_label is not None:
            if visible_courses == 0:
                self._empty_filter_label.pack(pady=40)
            else:
                self._empty_filter_label.pack_forget()

        try:
            self.scroll_frame._parent_canvas.yview_moveto(0.0)
            self.scroll_frame._parent_canvas.configure(scrollregion=self.scroll_frame._parent_canvas.bbox("all"))
            self.scroll_frame._parent_canvas.update_idletasks()
        except Exception:
            pass

    def render_content(self):
        # Быстрый путь: если карточки текущего отчета уже созданы и мы переключаем таб/поиск
        if (
            self.current_tab != "settings"
            and not self._in_settings_view
            and self.current_report is not None
            and self._rendered_report_id == id(self.current_report)
            and self._rendered_cards
            and getattr(self, "_render_job", None) is None
        ):
            self._filter_existing_cards_fast()
            return

        # Отменяем любую незавершенную пакетную отрисовку
        if hasattr(self, "_render_job") and self._render_job:
            try:
                self.after_cancel(self._render_job)
            except Exception:
                pass
            self._render_job = None

        # Очистить скролл-область
        self._rendered_cards.clear()
        self._empty_filter_label = None
        for w in self.scroll_frame.winfo_children():
            w.destroy()

        if self.current_tab == "settings":
            self._in_settings_view = True
            self.render_settings()
            return

        self._in_settings_view = False

        if not self.current_report:
            lbl_empty = ctk.CTkLabel(
                self.scroll_frame,
                text="Нажмите «Обновить всё» для загрузки списка заданий",
                font=ctk.CTkFont(size=14),
                text_color="#71717a",
            )
            lbl_empty.pack(pady=40)
            return

        self._rendered_report_id = id(self.current_report)
        self._empty_filter_label = ctk.CTkLabel(
            self.scroll_frame,
            text="По выбранному фильтру ничего не найдено",
            font=ctk.CTkFont(size=14),
            text_color="#71717a",
        )

        # Пакетная плавная отрисовка всех курсов отчета с применением текущего фильтра
        self._render_batch(self.current_report.courses, 0, batch_size=3)

    def _render_batch(self, courses_list: List[CourseReport], start_idx: int, batch_size: int = 3):
        self._render_job = None
        end_idx = min(start_idx + batch_size, len(courses_list))
        for i in range(start_idx, end_idx):
            course = courses_list[i]
            self._render_course_card(course, course.items)

        if end_idx < len(courses_list):
            self._render_job = self.after(5, lambda: self._render_batch(courses_list, end_idx, batch_size))
        else:
            self._filter_existing_cards_fast()

    def _render_course_card(self, course: CourseReport, items: List[ComparedItem]):
        card = ctk.CTkFrame(self.scroll_frame, fg_color="#080808", corner_radius=8, border_width=1, border_color="#181818")
        card.pack(fill="x", expand=True, padx=5, pady=8)

        # Шапка карточки предмета
        top = ctk.CTkFrame(card, fg_color="#080808")
        top.pack(fill="x", padx=15, pady=(12, 6))

        lbl_cname = ctk.CTkLabel(
            top,
            text=course.course_name,
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color="#f4f4f5",
            anchor="w",
            cursor="hand2",
        )
        lbl_cname.pack(side="left")
        lbl_cname.bind("<Double-Button-1>", lambda e, c=course: self.open_gradebook_modal(c))
        top.bind("<Double-Button-1>", lambda e, c=course: self.open_gradebook_modal(c))

        # Кнопка скачивания всех методичек и лекций курса
        if course.course_id:
            btn_mats = ctk.CTkButton(
                top,
                text="📥 Методички",
                font=ctk.CTkFont(size=11),
                fg_color="#141414",
                hover_color="#222222",
                text_color="#38bdf8",
                border_width=1,
                border_color="#1f2937",
                height=26,
                width=98,
                command=lambda c=course: self.sync_course_materials_ui(c),
            )
            btn_mats.pack(side="right", padx=4)

        # Кнопка ведомости БРС
        brs_text = (
            f"📊 БРС: {course.current_points:.0f}/{course.max_points:.0f}"
            if getattr(course, "max_points", 0.0) > 0 and getattr(course, "current_points", 0.0) > 0
            else "📊 БРС"
        )
        btn_brs = ctk.CTkButton(
            top,
            text=brs_text,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#08200f" if getattr(course, "current_points", 0.0) > 0 else "#141414",
            hover_color="#0d3319" if getattr(course, "current_points", 0.0) > 0 else "#222222",
            text_color="#34d399" if getattr(course, "current_points", 0.0) > 0 else "#a1a1aa",
            border_width=1,
            border_color="#0d3319" if getattr(course, "current_points", 0.0) > 0 else "#1f1f1f",
            height=26,
            width=86,
            command=lambda c=course: self.open_gradebook_modal(c),
        )
        btn_brs.pack(side="right", padx=4)

        # Папка на ПК (если сопоставлена)
        if course.local_folder_matched:
            btn_folder = ctk.CTkButton(
                top,
                text=f"Папка: {course.local_folder_matched}",
                font=ctk.CTkFont(size=11),
                fg_color="#141414",
                hover_color="#222222",
                text_color="#a1a1aa",
                border_width=1,
                border_color="#1f1f1f",
                height=26,
                command=lambda fname=course.local_folder_matched: self.open_in_explorer(config.MAIN_DIR / fname),
            )
            btn_folder.pack(side="right", padx=4)

        # Преподаватели и прогресс предмета
        sub_info = ctk.CTkFrame(card, fg_color="#080808")
        sub_info.pack(fill="x", padx=15, pady=(0, 8))

        if course.teachers:
            lbl_teachers = ctk.CTkLabel(
                sub_info,
                text=f"Преподаватели: {', '.join(course.teachers)}",
                font=ctk.CTkFont(size=11),
                text_color="#71717a",
            )
            lbl_teachers.pack(side="left")

        lbl_stats = ctk.CTkLabel(
            sub_info,
            text=f"Сдано: {course.submitted_count}/{course.total_assignments}",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#a1a1aa",
        )
        lbl_stats.pack(side="right")

        # Элементы заданий
        rendered_rows = []
        empty_row = None
        if items:
            for item in items:
                rw = self._render_assignment_row(card, item, course)
                rendered_rows.append((item, rw))
        else:
            # Если в Moodle нет заданий по предмету, даем возможность создать отчёт вручную
            empty_row = ctk.CTkFrame(card, fg_color="#0e0e0e", corner_radius=6, border_width=1, border_color="#181818")
            empty_row.pack(fill="x", padx=12, pady=6)

            lbl_empty_task = ctk.CTkLabel(
                empty_row,
                text="Задания не привязаны в Moodle — можно создать титульный лист или отчёт вручную",
                font=ctk.CTkFont(size=12),
                text_color="#71717a",
            )
            lbl_empty_task.pack(side="left", padx=12, pady=8)

            btn_empty_report = ctk.CTkButton(
                empty_row,
                text="Создать отчёт",
                font=ctk.CTkFont(size=11, weight="bold"),
                fg_color="#08200f",
                hover_color="#0d3319",
                text_color="#34d399",
                border_width=1,
                border_color="#0d3319",
                height=26,
                command=lambda c=course: self.open_general_report_dialog(course=c),
            )
            btn_empty_report.pack(side="right", padx=10, pady=6)

        self._rendered_cards.append(
            {
                "course": course,
                "card": card,
                "rows": rendered_rows,
                "empty_row": empty_row,
            }
        )

    def _render_assignment_row(self, parent: ctk.CTkFrame, item: ComparedItem, course: Optional[CourseReport] = None) -> ctk.CTkFrame:
        row = ctk.CTkFrame(parent, fg_color="#0e0e0e", corner_radius=6, border_width=1, border_color="#181818")
        row.pack(fill="x", padx=12, pady=3)

        # Стиль статуса (строго зеленый, красный, желтый)
        if item.status == WorkStatus.GRADED:
            badge_bg = "#08200f"
            badge_fg = "#34d399"
            badge_text = f"Оценено ({item.grade})"
        elif item.status == WorkStatus.SUBMITTED:
            badge_bg = "#08200f"
            badge_fg = "#34d399"
            badge_text = "Сдано"
        elif item.status == WorkStatus.DONE_NOT_SUBMITTED:
            badge_bg = "#261704"
            badge_fg = "#facc15"
            badge_text = "ГОТОВО НА ПК"
        else:
            badge_bg = "#260808"
            badge_fg = "#f87171"
            badge_text = "Не сделано"

        # Левая часть: название задания
        lbl_title = ctk.CTkLabel(
            row,
            text=item.assignment_title,
            font=ctk.CTkFont(size=13),
            text_color="#f4f4f5",
            anchor="w",
            wraplength=440,
            justify="left",
            cursor="hand2",
        )
        lbl_title.pack(side="left", padx=12, pady=10, fill="x", expand=True)

        # Двойной клик на строку или заголовок открывает просмотр условия и комментариев
        row.bind("<Double-Button-1>", lambda e, c=course, it=item: self.open_assignment_viewer(c, it))
        lbl_title.bind("<Double-Button-1>", lambda e, c=course, it=item: self.open_assignment_viewer(c, it))

        # Бейдж статуса
        lbl_badge = ctk.CTkLabel(
            row,
            text=badge_text,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color=badge_bg,
            text_color=badge_fg,
            corner_radius=4,
            padx=8,
            pady=3,
        )
        lbl_badge.pack(side="left", padx=8)

        # Дедлайн
        if item.due_date and item.due_date != "-":
            lbl_due = ctk.CTkLabel(
                row,
                text=f"Срок: {item.due_date}",
                font=ctk.CTkFont(size=11),
                text_color="#71717a",
            )
            lbl_due.pack(side="left", padx=8)

        # Кнопка открытия локальной папки (если есть)
        if item.local_folder_path:
            btn_local = ctk.CTkButton(
                row,
                text="Папка",
                width=60,
                height=26,
                font=ctk.CTkFont(size=11),
                fg_color="#141414",
                hover_color="#222222",
                text_color="#e4e4e7",
                border_width=1,
                border_color="#1f1f1f",
                command=lambda p=item.local_folder_path: self.open_in_explorer(p),
            )
            btn_local.pack(side="right", padx=(2, 8), pady=6)

        # Кнопка перехода на сайт
        btn_site = ctk.CTkButton(
            row,
            text="Moodle",
            width=60,
            height=26,
            font=ctk.CTkFont(size=11),
            fg_color="#141414",
            hover_color="#222222",
            text_color="#e4e4e7",
            border_width=1,
            border_color="#1f1f1f",
            command=lambda u=item.moodle_url: self.open_url(u),
        )
        btn_site.pack(side="right", padx=2, pady=6)

        # Кнопка просмотра условий и замечаний преподавателя
        btn_cond = ctk.CTkButton(
            row,
            text="Условие",
            width=66,
            height=26,
            font=ctk.CTkFont(size=11),
            fg_color="#141414",
            hover_color="#222222",
            text_color="#38bdf8",
            border_width=1,
            border_color="#1f2937",
            command=lambda c=course, it=item: self.open_assignment_viewer(c, it),
        )
        btn_cond.pack(side="right", padx=2, pady=6)

        # Кнопка генератора титульника и отчета
        btn_report = ctk.CTkButton(
            row,
            text="Отчет",
            width=62,
            height=26,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#08200f",
            hover_color="#0d3319",
            text_color="#34d399",
            border_width=1,
            border_color="#0d3319",
            command=lambda c=course, it=item: self.open_report_dialog(c, it),
        )
        btn_report.pack(side="right", padx=2, pady=6)
        return row

    def sync_course_materials_ui(self, course: CourseReport):
        """В фоне скачивает все методички, лекции и материалы курса в папку «Материалы и методички»."""
        c_folder = (
            config.MAIN_DIR / course.local_folder_matched
            if course.local_folder_matched
            else config.MAIN_DIR / re.sub(r'[\\/*?:"<>|]', "", course.course_name).strip()
        )
        self.set_status(f"Скачивание методичек и лекций по курсу «{course.course_name}»...")

        def _bg():
            try:
                res = self.engine.parser.sync_course_materials(course.course_id, c_folder)
                dl = res.get("downloaded", 0)
                sk = res.get("skipped", 0)
                tot = res.get("total_found", 0)
                t_dir = res.get("target_dir", str(c_folder / "Материалы и методички"))
                self.after(
                    0,
                    lambda: self._on_materials_synced(course.course_name, dl, sk, tot, Path(t_dir)),
                )
            except Exception as e:
                err_msg = str(e)
                self.after(0, lambda: messagebox.showerror("Ошибка скачивания", f"Не удалось скачать материалы курса:\n{err_msg}"))

        threading.Thread(target=_bg, daemon=True).start()

    def _on_materials_synced(self, cname: str, dl: int, sk: int, tot: int, target_dir: Path):
        self.set_status(f"Методички «{cname}»: новых {dl}, уже на диске {sk} (всего {tot}).")
        if messagebox.askyesno(
            "Методички и материалы курса",
            f"Дисциплина: {cname}\n\n"
            f"• Найдено материалов в Moodle: {tot}\n"
            f"• Скачано новых файлов: {dl}\n"
            f"• Уже имелось на ПК: {sk}\n"
            f"• Папка: {target_dir}\n\n"
            f"Открыть папку «Материалы и методички» в Проводнике?",
            parent=self,
        ):
            self.open_in_explorer(target_dir)

    def open_gradebook_modal(self, course: CourseReport):
        GradebookModal(self, course, self.engine.parser)

    def open_assignment_viewer(self, course: Optional[CourseReport], item: ComparedItem):
        AssignmentViewerModal(self, course, item, self.engine.parser, self.open_report_dialog)

    def open_report_dialog(self, course: Optional[CourseReport], item: ComparedItem):
        teachers = course.teachers if course else []
        rep_cls = _get_report_dialog_cls()
        rep_cls(
            self,
            discipline=item.course_name,
            work_title=item.assignment_title,
            teachers=teachers,
            moodle_url=item.moodle_url,
            local_folder=item.local_folder_path,
        )

    def open_general_report_dialog(self, course: Optional[CourseReport] = None):
        cur_disc = "Объектно-ориентированное программирование"
        cur_teachers = []
        local_folder = config.MAIN_DIR
        if course is not None:
            cur_disc = course.course_name
            cur_teachers = course.teachers
            if course.local_folder_matched:
                local_folder = config.MAIN_DIR / course.local_folder_matched
        elif self.current_report and self.current_report.courses:
            first_c = self.current_report.courses[0]
            cur_disc = first_c.course_name
            cur_teachers = first_c.teachers
            if first_c.local_folder_matched:
                local_folder = config.MAIN_DIR / first_c.local_folder_matched
        rep_cls = _get_report_dialog_cls()
        rep_cls(
            self,
            discipline=cur_disc,
            work_title="Лабораторная работа №1",
            teachers=cur_teachers,
            moodle_url="",
            local_folder=local_folder,
        )

    def _on_logout(self):
        if messagebox.askyesno(
            "Выход из аккаунта",
            "Вы действительно хотите выйти из профиля?\n\n"
            "Сохраненные сессии, учетные данные и локальный кэш будут удалены.",
            parent=self,
        ):
            clear_user_credentials()
            if hasattr(self.engine, "auth"):
                self.engine.auth.clear_session()
            if hasattr(self.engine.schedule_client, "session"):
                self.engine.schedule_client.session.cookies.clear()

            # Полное удаление локального кэша для изоляции приватности
            import config
            for cache_path in [config.DATA_DIR / "last_report.json", config.DATA_DIR / "schedule_cache.json"]:
                try:
                    if cache_path.exists():
                        cache_path.unlink()
                except Exception as e:
                    logger.warning("Не удалось удалить файл кэша %s: %s", cache_path, e)

            self.current_report = None
            self.lbl_user.configure(text="Вход в аккаунт\nКалужский филиал")
            self.render_content()
            self.set_status("Выполнен выход из аккаунта.")
            self.open_account_dialog()

    def _on_choose_main_dir(self):
        import config
        chosen = filedialog.askdirectory(
            parent=self,
            title="Выберите основную папку с учебными работами",
            initialdir=str(config.MAIN_DIR) if config.MAIN_DIR.exists() else None,
        )
        if chosen:
            p = Path(chosen).resolve()
            save_user_credentials(
                login="",
                password="",
                main_dir=p,
            )
            self.engine.scanner.root_dir = p
            self.backup_mgr.source_dir = p
            self._refresh_folder_buttons()
            self.render_content()
            self.set_status(f"Основная папка изменена: {p}")
            self.start_refresh()

    def _on_choose_backup_dir(self):
        import config
        chosen = filedialog.askdirectory(
            parent=self,
            title="Выберите папку для резервных копий",
            initialdir=str(config.BACKUP_DIR) if config.BACKUP_DIR.exists() else None,
        )
        if chosen:
            p = Path(chosen).resolve()
            save_user_credentials(
                login="",
                password="",
                backup_dir=p,
            )
            self.backup_mgr.target_dir = p
            self._refresh_folder_buttons()
            self.render_content()
            self.set_status(f"Папка бэкапа изменена: {p}")

    def render_settings(self):
        # 0. Учетная запись студента — ГЛУБОКИЙ ЧЕРНЫЙ
        panel_acc = ctk.CTkFrame(self.scroll_frame, fg_color="#080808", corner_radius=8, border_width=1, border_color="#181818")
        panel_acc.pack(fill="x", padx=10, pady=(10, 8))

        lbl_acc_title = ctk.CTkLabel(
            panel_acc,
            text="Учетная запись студента (SSO / Moodle)",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color="#f4f4f5",
        )
        lbl_acc_title.pack(anchor="w", padx=20, pady=(15, 6))

        import config
        cur_login = config.BMSTU_LOGIN or "Не авторизован"
        cur_name = config.STUDENT_NAME or "Студент"
        cur_group = config.STUDENT_GROUP or "Не указана"
        has_pwd = bool(vault.get("BMSTU_PASSWORD") or config.BMSTU_PASSWORD)
        sec_text = "🔒 Защищено Windows DPAPI (Аппаратное шифрование)" if has_pwd else "⚠️ Пароль не настроен"

        lbl_acc_info = ctk.CTkLabel(
            panel_acc,
            text=f"• Логин SSO: {cur_login}\n"
                 f"• Студент (Ф.И.О.): {cur_name}\n"
                 f"• Учебная группа: {cur_group}\n"
                 f"• Статус защиты: {sec_text}",
            font=ctk.CTkFont(size=12),
            text_color="#a1a1aa",
            justify="left",
        )
        lbl_acc_info.pack(anchor="w", padx=20, pady=(0, 12))

        acc_btn_box = ctk.CTkFrame(panel_acc, fg_color="transparent")
        acc_btn_box.pack(fill="x", padx=20, pady=(0, 15))

        btn_edit_acc = ctk.CTkButton(
            acc_btn_box,
            text="Изменить данные / Пароль",
            command=self.open_account_dialog,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#141414",
            hover_color="#222222",
            border_color="#1f1f1f",
            border_width=1,
            text_color="#f4f4f5",
            height=32,
        )
        btn_edit_acc.pack(side="left", padx=(0, 10))

        btn_logout = ctk.CTkButton(
            acc_btn_box,
            text="Выйти из аккаунта",
            command=self._on_logout,
            font=ctk.CTkFont(size=12),
            fg_color="#1f0a0a",
            hover_color="#301010",
            border_color="#3b1010",
            border_width=1,
            text_color="#f87171",
            height=32,
        )
        btn_logout.pack(side="left")

        # 1. Каталоги — ГЛУБОКИЙ ЧЕРНЫЙ
        panel_paths = ctk.CTkFrame(self.scroll_frame, fg_color="#080808", corner_radius=8, border_width=1, border_color="#181818")
        panel_paths.pack(fill="x", padx=10, pady=(10, 8))

        lbl_s_title = ctk.CTkLabel(
            panel_paths,
            text="Рабочие каталоги и синхронизация",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color="#f4f4f5",
        )
        lbl_s_title.pack(anchor="w", padx=20, pady=(15, 12))

        # Основная папка
        lbl_m = ctk.CTkLabel(panel_paths, text="Основная папка с работами на ПК:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#f4f4f5")
        lbl_m.pack(anchor="w", padx=20, pady=(4, 2))

        box_m = ctk.CTkFrame(panel_paths, fg_color="transparent")
        box_m.pack(fill="x", padx=20, pady=(0, 10))

        entry_main = ctk.CTkEntry(box_m, font=ctk.CTkFont(size=12), fg_color="#000000", border_color="#1f1f1f", text_color="#f4f4f5")
        entry_main.insert(0, str(config.MAIN_DIR))
        entry_main.configure(state="readonly")
        entry_main.pack(side="left", fill="x", expand=True, padx=(0, 10))

        btn_choose_main = ctk.CTkButton(
            box_m,
            text="Выбрать...",
            width=80,
            command=self._on_choose_main_dir,
            fg_color="#141414",
            hover_color="#222222",
            text_color="#f4f4f5",
            border_width=1,
            border_color="#1f1f1f",
        )
        btn_choose_main.pack(side="right", padx=(6, 0))

        btn_ch_main = ctk.CTkButton(
            box_m,
            text="Открыть",
            width=80,
            command=lambda: self.open_in_explorer(config.MAIN_DIR),
            fg_color="#141414",
            hover_color="#222222",
            text_color="#f4f4f5",
            border_width=1,
            border_color="#1f1f1f",
        )
        btn_ch_main.pack(side="right")

        # Резервная папка
        lbl_b = ctk.CTkLabel(panel_paths, text="Резервная папка для авто-бэкапа:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#f4f4f5")
        lbl_b.pack(anchor="w", padx=20, pady=(4, 2))

        box_b = ctk.CTkFrame(panel_paths, fg_color="transparent")
        box_b.pack(fill="x", padx=20, pady=(0, 15))

        entry_back = ctk.CTkEntry(box_b, font=ctk.CTkFont(size=12), fg_color="#000000", border_color="#1f1f1f", text_color="#f4f4f5")
        entry_back.insert(0, str(config.BACKUP_DIR))
        entry_back.configure(state="readonly")
        entry_back.pack(side="left", fill="x", expand=True, padx=(0, 10))

        btn_choose_back = ctk.CTkButton(
            box_b,
            text="Выбрать...",
            width=80,
            command=self._on_choose_backup_dir,
            fg_color="#141414",
            hover_color="#222222",
            text_color="#f4f4f5",
            border_width=1,
            border_color="#1f1f1f",
        )
        btn_choose_back.pack(side="right", padx=(6, 0))

        btn_ch_back = ctk.CTkButton(
            box_b,
            text="Открыть",
            width=80,
            command=lambda: self.open_in_explorer(config.BACKUP_DIR),
            fg_color="#141414",
            hover_color="#222222",
            text_color="#f4f4f5",
            border_width=1,
            border_color="#1f1f1f",
        )
        btn_ch_back.pack(side="right")

        # 2. Управление архивами (Снимки работ в ZIP)
        panel_snaps = ctk.CTkFrame(self.scroll_frame, fg_color="#080808", corner_radius=8, border_width=1, border_color="#181818")
        panel_snaps.pack(fill="x", padx=10, pady=8)

        lbl_snap_title = ctk.CTkLabel(
            panel_snaps,
            text="Автономные ZIP-снимки (резервные копии)",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color="#f4f4f5",
        )
        lbl_snap_title.pack(anchor="w", padx=20, pady=(15, 6))

        snap_dir = BACKUP_DIR / "Snapshots"
        lbl_snap_desc = ctk.CTkLabel(
            panel_snaps,
            text="Защита памяти и диска:\n"
                 "• Автоматическая ротация: на диске хранятся только 3 самых свежих архива (суммарно < 300 МБ).\n"
                 "• Старые снимки удаляются автоматически, память ПК не засоряется.\n"
                 "• Временный мусор сред разработки (.vs, bin, obj, Debug, Release, .tmp) отсекается.",
            font=ctk.CTkFont(size=12),
            text_color="#a1a1aa",
            justify="left",
        )
        lbl_snap_desc.pack(anchor="w", padx=20, pady=(0, 10))

        # Кнопки снимка
        snap_btn_box = ctk.CTkFrame(panel_snaps, fg_color="transparent")
        snap_btn_box.pack(fill="x", padx=20, pady=(0, 12))

        btn_make_snap = ctk.CTkButton(
            snap_btn_box,
            text="Создать ZIP-снимок сейчас",
            command=self.run_snapshot_only,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#141414",
            hover_color="#222222",
            text_color="#f4f4f5",
            border_width=1,
            border_color="#1f1f1f",
            height=32,
        )
        btn_make_snap.pack(side="left", padx=(0, 10))

        btn_open_snaps = ctk.CTkButton(
            snap_btn_box,
            text="Открыть папку снимков",
            command=lambda: self.open_in_explorer(snap_dir),
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            text_color="#a1a1aa",
            border_width=1,
            border_color="#1f1f1f",
            height=32,
        )
        btn_open_snaps.pack(side="left")

        # Список существующих архивов
        snap_list_box = ctk.CTkFrame(panel_snaps, fg_color="#040404", corner_radius=6, border_width=1, border_color="#141414")
        snap_list_box.pack(fill="x", padx=20, pady=(0, 15))

        lbl_cur_snaps = ctk.CTkLabel(
            snap_list_box,
            text="Текущие архивы на диске:",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#f4f4f5",
        )
        lbl_cur_snaps.pack(anchor="w", padx=12, pady=(8, 4))

        try:
            existing_snaps = sorted(
                snap_dir.glob("Snapshot_*.zip"),
                key=lambda p: p.stat().st_mtime,
                reverse=True
            )
            if existing_snaps:
                for s in existing_snaps:
                    mtime = datetime.datetime.fromtimestamp(s.stat().st_mtime).strftime("%d.%m.%Y %H:%M:%S")
                    size_mb = s.stat().st_size / (1024 * 1024)
                    size_str = f"{size_mb:.2f} МБ" if size_mb >= 0.01 else f"{s.stat().st_size / 1024:.1f} КБ"
                    lbl_s_item = ctk.CTkLabel(
                        snap_list_box,
                        text=f"{s.name}  |  {size_str}  |  {mtime}",
                        font=ctk.CTkFont(size=11),
                        text_color="#a1a1aa",
                    )
                    lbl_s_item.pack(anchor="w", padx=16, pady=2)
            else:
                lbl_no_snaps = ctk.CTkLabel(
                    snap_list_box,
                    text="Архивов пока нет. Нажмите «Создать ZIP-снимок сейчас».",
                    font=ctk.CTkFont(size=11),
                    text_color="#71717a",
                )
                lbl_no_snaps.pack(anchor="w", padx=16, pady=(2, 6))
        except Exception as e:
            lbl_err = ctk.CTkLabel(snap_list_box, text=f"Папка снимков еще не создана", font=ctk.CTkFont(size=11), text_color="#71717a")
            lbl_err.pack(anchor="w", padx=16, pady=4)

        # 3. Безопасность и хранилище DPAPI
        panel_sec = ctk.CTkFrame(self.scroll_frame, fg_color="#080808", corner_radius=8, border_width=1, border_color="#181818")
        panel_sec.pack(fill="x", padx=10, pady=8)

        lbl_sec_title = ctk.CTkLabel(
            panel_sec,
            text="Безопасность и хранилище DPAPI (Windows)",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color="#f4f4f5",
        )
        lbl_sec_title.pack(anchor="w", padx=20, pady=(15, 6))

        has_vault_pwd = bool(vault.get("BMSTU_PASSWORD"))
        vault_status = "Пароль Moodle защищен аппаратным шифрованием Windows DPAPI" if has_vault_pwd else "Пароль Moodle в DPAPI не найден"

        lbl_sec_info = ctk.CTkLabel(
            panel_sec,
            text=f"• Статус Moodle: {vault_status}\n"
                 f"• Защита DPAPI: Пароли учетной записи и сессии шифруются аппаратным ключом Windows.\n"
                 f"• Авторизация в Moodle и LKS проходит без повторного запроса пароля через кэш сессии.",
            font=ctk.CTkFont(size=12),
            text_color="#a1a1aa",
            justify="left",
        )
        lbl_sec_info.pack(anchor="w", padx=20, pady=(0, 15))

        # 4. Фоновая работа и системный трей
        panel_tray = ctk.CTkFrame(self.scroll_frame, fg_color="#080808", corner_radius=8, border_width=1, border_color="#181818")
        panel_tray.pack(fill="x", padx=10, pady=(8, 15))

        lbl_tray_title = ctk.CTkLabel(
            panel_tray,
            text="Фоновая работа и системный трей",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color="#f4f4f5",
        )
        lbl_tray_title.pack(anchor="w", padx=20, pady=(15, 6))

        self.switch_tray_close = ctk.CTkSwitch(
            panel_tray,
            text="Сворачивать в системный трей при закрытии (крестик X)",
            command=self._on_toggle_tray_close,
            font=ctk.CTkFont(size=12),
            text_color="#f4f4f5",
            progress_color="#34d399",
        )
        if self.minimize_to_tray_on_close:
            self.switch_tray_close.select()
        self.switch_tray_close.pack(anchor="w", padx=20, pady=6)

        self.switch_tray_notify = ctk.CTkSwitch(
            panel_tray,
            text="Всплывающие системные уведомления Windows о статусе работ",
            command=self._on_toggle_tray_notify,
            font=ctk.CTkFont(size=12),
            text_color="#f4f4f5",
            progress_color="#34d399",
        )
        if self.enable_tray_notifications:
            self.switch_tray_notify.select()
        self.switch_tray_notify.pack(anchor="w", padx=20, pady=6)

        tray_actions_box = ctk.CTkFrame(panel_tray, fg_color="transparent")
        tray_actions_box.pack(fill="x", padx=20, pady=(10, 15))

        btn_hide_now = ctk.CTkButton(
            tray_actions_box,
            text="Свернуть в трей",
            command=lambda: self.hide_to_tray(notify=False),
            font=ctk.CTkFont(size=12),
            fg_color="#141414",
            hover_color="#222222",
            text_color="#a1a1aa",
            border_width=1,
            border_color="#1f1f1f",
            height=32,
        )
        btn_hide_now.pack(side="left", padx=(0, 10))

        btn_quit_now = ctk.CTkButton(
            tray_actions_box,
            text="Выход из программы",
            command=self.quit_app,
            font=ctk.CTkFont(size=12),
            fg_color="#260808",
            hover_color="#3b0c0c",
            text_color="#f87171",
            border_width=1,
            border_color="#3b0c0c",
            height=32,
        )
        btn_quit_now.pack(side="left")

    def _on_toggle_tray_close(self):
        self.minimize_to_tray_on_close = (self.switch_tray_close.get() == 1)

    def _on_toggle_tray_notify(self):
        self.enable_tray_notifications = (self.switch_tray_notify.get() == 1)


# Совместимость с run.py
StudentTrackerApp = ModernStudentTracker


if __name__ == "__main__":
    app = ModernStudentTracker()
    app.mainloop()
