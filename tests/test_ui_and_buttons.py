"""Автоматизированный комплекс тестирования пользовательского интерфейса и кликабельности кнопок.

Проверяет:
1. Инициализацию и кликабельность модального окна выбора работы WorkSelectorModal.
2. Инициализацию, валидаторы и генерацию в диалоге отчетов ReportGeneratorDialog.
3. Переключение всех табов, фильтрацию поиска и обработчики кнопок главного окна ModernStudentTracker.
4. Изолированный жизненный цикл учетных данных и модальные окна БРС / просмотра задания.
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import customtkinter as ctk

from diff_engine import ComparedItem, CourseReport, SystemReport, WorkStatus
from local_scanner import LocalCourseFolder


class TestUIAndButtons(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            ctk.set_appearance_mode("Dark")
            cls.root = ctk.CTk()
            cls.root.withdraw()
        except Exception as e:
            raise unittest.SkipTest(f"GUI display unavailable: {e}")

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except Exception:
            pass

    def setUp(self):
        self.sample_course = CourseReport(
            course_name="Объектно-ориентированное программирование",
            course_id=101,
            teachers=["Лавренков Ю.Н."],
            local_folder_matched="ООП",
            total_assignments=2,
            submitted_count=1,
            done_not_submitted_count=0,
            not_done_count=1,
            items=[
                ComparedItem(
                    course_name="Объектно-ориентированное программирование",
                    assignment_title="Лабораторная работа №1",
                    status=WorkStatus.GRADED,
                    status_label="Оценено (5)",
                    due_date="-",
                    grade="5",
                    moodle_url="https://test/1",
                ),
                ComparedItem(
                    course_name="Объектно-ориентированное программирование",
                    assignment_title="Лабораторная работа №2",
                    status=WorkStatus.NOT_DONE,
                    status_label="Не сделано",
                    due_date="2026-10-01",
                    grade="-",
                    moodle_url="https://test/2",
                ),
            ],
        )
        self.sample_report = SystemReport(
            courses=[self.sample_course],
            total_assignments=2,
            total_submitted=1,
            total_done_not_submitted=0,
            total_not_done=1,
        )

    def test_work_selector_modal(self):
        """Проверка работы модального селектора дисциплин и работ."""
        from desktop_app import WorkSelectorModal

        selected = {}
        def callback(c, cname, wtitle):
            selected["course"] = c
            selected["cname"] = cname
            selected["wtitle"] = wtitle

        modal = WorkSelectorModal(self.root, [self.sample_course], callback)
        self.assertIsNotNone(modal)
        self.assertEqual(len(modal.courses), 1)

        # Проверка клика подтверждения
        modal._on_confirm()
        self.assertIn("course", selected)
        self.assertEqual(selected["cname"], "Объектно-ориентированное программирование")
        modal.destroy()

    def test_report_dialog_controls(self):
        """Проверка полей и генератора в диалоге отчетов."""
        from report_dialog import ReportGeneratorDialog

        dlg = ReportGeneratorDialog(
            self.root,
            discipline="Системное программирование",
            work_title="Лабораторная работа №1",
            teachers=["Амеличева К.А."],
            local_folder=Path.cwd(),
        )

        self.assertIsNotNone(dlg)
        self.assertEqual(dlg.work_num, "1")
        self.assertEqual(dlg.work_type, "Лабораторная работа")

        # Проверка смены типа работы
        dlg.combo_work_type.set("Домашняя работа")
        self.assertEqual(dlg.combo_work_type.get(), "Домашняя работа")

        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as tmp:
            tmp.write(b"dummy docx content")
            tmp_path = Path(tmp.name)
        try:
            # Проверка безопасного вызова генератора титульника с mock messagebox
            with patch("tkinter.messagebox.showinfo"):
                with patch("report_dialog.generate_title_page_only", return_value=tmp_path):
                    dlg._generate(full=False)
                    self.assertIsNotNone(dlg.last_generated_file)
                    self.assertEqual(dlg.last_generated_file, tmp_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink()

        dlg.destroy()

    def test_desktop_app_tab_switching_and_search(self):
        """Проверка переключения вкладок и поиска главного окна."""
        from desktop_app import ModernStudentTracker

        # Мокируем тяжелые сетевые/системные вызовы при инициализации
        with patch.object(ModernStudentTracker, "_init_tray_icon"), \
             patch.object(ModernStudentTracker, "_set_window_icon"), \
             patch.object(ModernStudentTracker, "start_refresh"), \
             patch.object(ModernStudentTracker, "_auto_refresh_tick"):
            app = ModernStudentTracker()
            app.current_report = self.sample_report

            # Проверяем все вкладки
            for tab in ["all", "todo", "ready_local", "done", "settings"]:
                app.switch_tab(tab)
                self.assertEqual(app.current_tab, tab)

            # Проверяем поиск
            app.entry_search.insert(0, "лабораторная")
            app._apply_search()
            self.assertEqual(app.search_query, "лабораторная")

            app.clear_search()
            self.assertEqual(app.search_query, "")

            app.update_idletasks()
            app.destroy()

    def test_login_dialog_ui_and_submit(self):
        """Проверка диалога входа и защищенного сохранения учетных данных."""
        from auth_dialog import LoginDialog

        cb_mock = MagicMock()
        dlg = LoginDialog(self.root, on_success_callback=cb_mock, can_cancel=True, prefill=False)
        self.assertIsNotNone(dlg)

        dlg.entry_login.insert(0, "stud_test_user")
        dlg.entry_pwd.insert(0, "SuperSecret123!")
        dlg.entry_name.insert(0, "Иванов И.И.")
        dlg.entry_group.insert(0, "ИУК5-31Б")

        # Проверка переключения видимости пароля
        self.assertEqual(dlg.entry_pwd.cget("show"), "*")
        dlg._toggle_pwd_visibility()
        self.assertEqual(dlg.entry_pwd.cget("show"), "")
        dlg._toggle_pwd_visibility()
        self.assertEqual(dlg.entry_pwd.cget("show"), "*")

        with patch("auth_dialog.BMSTUAuthSession.login", return_value=True):
            with patch("auth_dialog.save_user_credentials") as mock_save:
                dlg._on_submit()
                # Даем потоку завершиться
                import time
                time.sleep(0.1)
                self.root.update()
                mock_save.assert_called_with(
                    login="stud_test_user",
                    password="SuperSecret123!",
                    student_name="Иванов И.И.",
                    student_group="ИУК5-31Б",
                    main_dir=dlg.entry_main_dir.get().strip(),
                )

        dlg.destroy()

    def test_config_credentials_lifecycle(self):
        """Проверка сохранения и очистки учетных данных студента в изолированном временном vault."""
        import config
        import vault as vault_mod
        from vault import WindowsVault

        orig_login = config.BMSTU_LOGIN
        orig_pwd = config.BMSTU_PASSWORD
        orig_name = config.STUDENT_NAME
        orig_group = config.STUDENT_GROUP
        orig_main = config.MAIN_DIR
        orig_backup = config.BACKUP_DIR

        with tempfile.TemporaryDirectory() as tmp_dir:
            isolated_vault = WindowsVault(vault_file=Path(tmp_dir) / "test_vault.bin")
            with patch.object(config, "vault", isolated_vault), patch.object(vault_mod, "vault", isolated_vault):
                try:
                    config.save_user_credentials(
                        login="test_stud_sso",
                        password="TestPassword456!",
                        student_name="Петров П.П.",
                        student_group="ИУК5-32Б",
                    )
                    self.assertTrue(config.has_configured_credentials())
                    self.assertEqual(config.BMSTU_LOGIN, "test_stud_sso")
                    self.assertEqual(config.BMSTU_PASSWORD, "TestPassword456!")
                    self.assertEqual(config.STUDENT_NAME, "Петров П.П.")
                    self.assertEqual(config.STUDENT_GROUP, "ИУК5-32Б")

                    config.clear_user_credentials()
                    self.assertFalse(config.has_configured_credentials())
                    self.assertEqual(config.BMSTU_LOGIN, "")
                    self.assertEqual(config.BMSTU_PASSWORD, "")
                finally:
                    config.BMSTU_LOGIN = orig_login
                    config.BMSTU_PASSWORD = orig_pwd
                    config.STUDENT_NAME = orig_name
                    config.STUDENT_GROUP = orig_group
                    config.MAIN_DIR = orig_main
                    config.BACKUP_DIR = orig_backup

    def test_smooth_scroll_controller_functionality(self):
        """Проверка контроллера плавного скроллинга: троттлинг, сброс и колесико."""
        from desktop_app import SmoothScrollController

        frame = ctk.CTkFrame(self.root)
        sf = ctk.CTkScrollableFrame(frame)
        sf.pack()
        self.root.update_idletasks()

        controller = SmoothScrollController(sf)
        self.assertIsNotNone(controller)

        # Проверка запроса положения yview
        yview_res = controller._on_scrollbar_command()
        self.assertIsInstance(yview_res, tuple)

        # Проверка троттлинга команд moveto
        controller._on_scrollbar_command("moveto", "0.5")
        # Мгновенная фиксация при отпускании мыши
        controller._on_release()
        self.assertIsNone(controller._pending_moveto)

        # Проверка кастомного обработчика колесика
        event_mock = MagicMock()
        event_mock.widget = sf._parent_canvas
        event_mock.delta = 120
        controller._custom_mouse_wheel(event_mock)

        frame.destroy()

    def test_desktop_app_logout_cache_cleanup(self):
        """Проверка очистки кэша сессии и файлов last_report/schedule_cache при выходе из профиля."""
        from desktop_app import ModernStudentTracker
        import config
        import tempfile

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_data = Path(tmp_dir)
            with patch.object(ModernStudentTracker, "_init_tray_icon"), \
                 patch.object(ModernStudentTracker, "_set_window_icon"), \
                 patch.object(ModernStudentTracker, "start_refresh"), \
                 patch.object(ModernStudentTracker, "_prompt_first_run_login"), \
                 patch.object(ModernStudentTracker, "_auto_refresh_tick"), \
                 patch("config.DATA_DIR", tmp_data):
                app = ModernStudentTracker()
                app.current_report = self.sample_report

                test_report_file = tmp_data / "last_report.json"
                test_schedule_file = tmp_data / "schedule_cache.json"
                test_report_file.write_text("{}", encoding="utf-8")
                test_schedule_file.write_text("{}", encoding="utf-8")
                self.assertTrue(test_report_file.exists())
                self.assertTrue(test_schedule_file.exists())

                with patch("tkinter.messagebox.askyesno", return_value=True), \
                     patch("desktop_app.clear_user_credentials") as mock_clear, \
                     patch.object(app.engine.auth, "clear_session") as mock_clear_session, \
                     patch.object(app, "open_account_dialog") as mock_open_dlg:
                    app._on_logout()
                    mock_clear.assert_called_once()
                    mock_clear_session.assert_called_once()
                    mock_open_dlg.assert_called_once()
                    self.assertIsNone(app.current_report)
                    self.assertFalse(test_report_file.exists())
                    self.assertFalse(test_schedule_file.exists())

                app.update_idletasks()
                app.destroy()

    def test_desktop_app_semester_rollover_suggestion(self):
        """Проверка умного предложения смены группы при наступлении весеннего семестра (31Б -> 41Б)."""
        from desktop_app import ModernStudentTracker
        from academic_calendar import AcademicContext
        import config
        import tempfile

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_data = Path(tmp_dir)
            with patch.object(ModernStudentTracker, "_init_tray_icon"), \
                 patch.object(ModernStudentTracker, "_set_window_icon"), \
                 patch.object(ModernStudentTracker, "start_refresh"), \
                 patch.object(ModernStudentTracker, "_prompt_first_run_login"), \
                 patch.object(ModernStudentTracker, "_auto_refresh_tick"), \
                 patch("config.DATA_DIR", tmp_data):
                app = ModernStudentTracker()

                spring_ctx = AcademicContext(
                    calendar_year=2027,
                    academic_year="2026-2027",
                    is_spring_semester=True,
                    semester_parity=2,
                )

                sched_cache = tmp_data / "schedule_cache.json"
                sched_cache.write_text("{}", encoding="utf-8")
                self.assertTrue(sched_cache.exists())

                with patch("desktop_app.get_current_academic_context", return_value=spring_ctx), \
                     patch("config.STUDENT_GROUP", "ИУК5-31Б"), \
                     patch("desktop_app.vault.get", return_value=""), \
                     patch("desktop_app.save_user_credentials") as mock_save, \
                     patch.object(app.engine, "update_credentials") as mock_engine_upd, \
                     patch("config.SCHEDULE_CACHE_FILE", sched_cache), \
                     patch("tkinter.messagebox.askyesno", return_value=True):
                    app._check_semester_rollover_suggestion()
                    mock_save.assert_called_once()
                    self.assertEqual(mock_save.call_args[1].get("student_group"), "ИУК5-41Б")
                    mock_engine_upd.assert_called_once()
                    self.assertFalse(sched_cache.exists())

                app.destroy()

    def test_gradebook_and_assignment_viewer_modals(self):
        """Проверка инициализации модальных окон ведомости БРС и просмотра условий/замечаний."""
        from desktop_app import AssignmentViewerModal, GradebookModal

        self.sample_course.current_points = 42.0
        self.sample_course.max_points = 100.0
        self.sample_course.grade_rows = [
            {"item_name": "ЛР 1", "grade_raw": "15,00", "range_raw": "0–15", "feedback": "Зачтено", "is_total": False},
            {"item_name": "Итого", "grade_raw": "42,00", "range_raw": "0–100", "feedback": "", "is_total": True},
        ]
        mock_parser = MagicMock()
        gb_modal = GradebookModal(self.root, self.sample_course, mock_parser)
        self.assertIsNotNone(gb_modal)
        gb_modal.destroy()

        mock_parser.get_assignment_instructions_and_files.return_value = {
            "theme": "Динамические структуры",
            "intro_text": "Реализовать двусвязный список",
            "objective": "Изучить указатели",
            "tasks": "Вариант 1",
            "attachments": [{"name": "metodichka.pdf", "url": "https://test/m.pdf"}],
            "submission_status": "Отправлено",
            "grading_status": "Не оценено",
            "grade": "-",
            "feedback_comment": "Исправьте утечку памяти в деструкторе",
        }
        av_modal = AssignmentViewerModal(
            self.root,
            self.sample_course,
            self.sample_course.items[0],
            mock_parser,
            lambda c, it: None,
        )
        av_modal._render_info(mock_parser.get_assignment_instructions_and_files.return_value)
        content = av_modal.txt_view.get("1.0", "end")
        self.assertIn("Исправьте утечку памяти", content)
        av_modal.destroy()

        # Регрессионный тест: вызов через ModernStudentTracker использует self.engine.parser без AttributeError
        from desktop_app import ModernStudentTracker
        with patch.object(ModernStudentTracker, "_init_tray_icon"), \
             patch.object(ModernStudentTracker, "_set_window_icon"), \
             patch.object(ModernStudentTracker, "start_refresh"), \
             patch.object(ModernStudentTracker, "_prompt_first_run_login"), \
             patch.object(ModernStudentTracker, "_auto_refresh_tick"), \
             patch("desktop_app.GradebookModal") as mock_gb_cls, \
             patch("desktop_app.AssignmentViewerModal") as mock_av_cls:
            app = ModernStudentTracker()
            app.open_gradebook_modal(self.sample_course)
            mock_gb_cls.assert_called_once_with(app, self.sample_course, app.engine.parser)
            app.open_assignment_viewer(self.sample_course, self.sample_course.items[0])
            mock_av_cls.assert_called_once_with(
                app, self.sample_course, self.sample_course.items[0], app.engine.parser, app.open_report_dialog
            )
            app.destroy()


if __name__ == "__main__":
    unittest.main()


