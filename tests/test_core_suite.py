"""Универсальный модульный тестовый комплекс для проекта КФ МГТУ им. Н.Э. Баумана.

Проверяет ключевые компоненты:
1. DiffEngine и SmartMatcher: сопоставление предметов, определение статусов
   (Ready / DONE_NOT_SUBMITTED, In Progress / NOT_DONE, Submitted, Graded).
2. BackupManager: создание инкрементальных копий и ZIP-снимков,
   ротация архивов с ограничением хранения не более 3 снимков.
3. WindowsVault: шифрование и дешифрование данных через DPAPI и кроссплатформенный fallback.
4. MoodleParser, LKSScheduleClient, ReportGenerator (DOCX/PDF) и Telegram-бот.

Все тесты изолированы от внешней сети и выполняются во временных каталогах.
"""

import asyncio
import datetime
import inspect
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from academic_calendar import (
    AcademicContext,
    calculate_next_semester_group,
    get_current_academic_context,
)
from backup_manager import BackupManager
from bmstu_auth import BMSTUAuthSession
from diff_engine import (
    ComparedItem,
    CourseReport,
    DiffEngine,
    SystemReport,
    WorkStatus,
)
from lks_schedule import LKSScheduleClient, ScheduleDiscipline
from local_scanner import LocalCourseFolder, LocalFile, LocalLabWork
from moodle_parser import MoodleAssignment, MoodleCourse, MoodleParser
from smart_matcher import DEFAULT_COURSE_ALIASES, SmartMatcher
from vault import IS_DPAPI_AVAILABLE, WindowsVault, get_secure_password


# ============================================================================
# 1. ТЕСТЫ: SmartMatcher и DiffEngine
# ============================================================================

class TestSmartMatcher(unittest.TestCase):
    """Модульные тесты эвристического сопоставителя SmartMatcher."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.aliases_file = Path(self.temp_dir.name) / "test_aliases.json"
        self.matcher = SmartMatcher(aliases_file=self.aliases_file)

    def test_match_course_exact_match(self):
        """Проверка точного совпадения имени курса и локальной папки (100 баллов)."""
        course = MoodleCourse(
            id=101,
            name="Объектно-ориентированное программирование",
            short_name="ООП",
            url="http://test/101",
        )
        folder_exact_short = LocalCourseFolder(
            folder_name="ООП",
            folder_path="/fake/ООП",
        )
        folder_other = LocalCourseFolder(
            folder_name="Философия",
            folder_path="/fake/Философия",
        )
        local_folders = {
            "ооп": folder_exact_short,
            "философия": folder_other,
        }

        matched = self.matcher.match_course(course, local_folders)
        self.assertIsNotNone(matched)
        self.assertEqual(matched.folder_name, "ООП")

    def test_match_course_user_aliases(self):
        """Проверка сопоставления по сохраненным пользовательским алиасам (95 баллов)."""
        course = MoodleCourse(
            id=102,
            name="Системное программное обеспечение",
            short_name="СПО",
            url="http://test/102",
        )
        folder_custom = LocalCourseFolder(
            folder_name="Мой_Сиспрог",
            folder_path="/fake/Мой_Сиспрог",
        )
        local_folders = {"мой_сиспрог": folder_custom}

        # До добавления алиаса - совпадений нет
        self.assertIsNone(self.matcher.match_course(course, local_folders))

        # Добавляем алиас и проверяем сохранение
        self.matcher.save_user_alias("спо", "мой_сиспрог")
        self.assertTrue(self.aliases_file.exists())

        matched = self.matcher.match_course(course, local_folders)
        self.assertIsNotNone(matched)
        self.assertEqual(matched.folder_name, "Мой_Сиспрог")

    def test_match_course_builtin_slang(self):
        """Проверка встроенных синонимов и студенческого сленга (90 баллов)."""
        course_oop = MoodleCourse(
            id=103,
            name="Объектно-ориентированное программирование",
            short_name="Объектно-ориентированное программирование",
            url="http://test/103",
        )
        course_math = MoodleCourse(
            id=104,
            name="Математический анализ",
            short_name="Математический анализ",
            url="http://test/104",
        )

        local_folders = {
            "шарпы": LocalCourseFolder(folder_name="шарпы", folder_path="/fake/шарпы"),
            "матан": LocalCourseFolder(folder_name="матан", folder_path="/fake/матан"),
        }

        matched_oop = self.matcher.match_course(course_oop, local_folders)
        self.assertIsNotNone(matched_oop)
        self.assertEqual(matched_oop.folder_name, "шарпы")

        matched_math = self.matcher.match_course(course_math, local_folders)
        self.assertIsNotNone(matched_math)
        self.assertEqual(matched_math.folder_name, "матан")

    def test_match_course_teacher_name(self):
        """Проверка сопоставления по фамилии преподавателя (80 баллов)."""
        course = MoodleCourse(
            id=105,
            name="Специальный курс по ИТ",
            short_name="СпецИТ",
            url="http://test/105",
            teachers=["Дерюгина Ольга Михайловна"],
        )
        local_folders = {
            "папка_дерюгина": LocalCourseFolder(
                folder_name="папка_дерюгина", folder_path="/fake/папка_дерюгина"
            )
        }

        matched = self.matcher.match_course(course, local_folders)
        self.assertIsNotNone(matched)
        self.assertEqual(matched.folder_name, "папка_дерюгина")

    def test_match_course_below_threshold(self):
        """Проверка отсечения папок при скоринге ниже порога уверенности."""
        course = MoodleCourse(
            id=106,
            name="Физика",
            short_name="Физика",
            url="http://test/106",
        )
        local_folders = {
            "кулинария": LocalCourseFolder(folder_name="кулинария", folder_path="/fake/cook"),
            "танцы": LocalCourseFolder(folder_name="танцы", folder_path="/fake/dance"),
        }
        self.assertIsNone(self.matcher.match_course(course, local_folders))

    def test_extract_work_tokens(self):
        """Проверка разделения типа и номера задания из различных строковых шаблонов."""
        cases = [
            ("Лабораторная работа 1", ("lab", "1")),
            ("лр1", ("lab", "1")),
            ("лаб 2", ("lab", "2")),
            ("lab3", ("lab", "3")),
            ("Практическое занятие 4", ("pr", "4")),
            ("пр 5", ("pr", "5")),
            ("РК 1", ("rk", "1")),
            ("рк2", ("rk", "2")),
            ("ДЗ №3", ("hw", "3")),
            ("hw4", ("hw", "4")),
            ("Экзамен 1", ("exam", "1")),
            ("Лабораторная работа 1.2", ("lab", "1.2")),
            ("Неопределенное задание", (None, None)),
        ]
        for input_text, expected in cases:
            with self.subTest(input_text=input_text):
                actual = self.matcher._extract_work_tokens(input_text)
                self.assertEqual(actual, expected)

    def test_match_assignment_exact_and_number_fallback(self):
        """Проверка сопоставления заданий Moodle с локальными папками работ."""
        assign = MoodleAssignment(
            id=501,
            course_id=101,
            course_name="ООП",
            section="Лабораторные",
            title="Лабораторная работа №2",
            due_date_str="01.10.2026",
            submission_status="Не сдано",
            grade="-",
            url="http://test/assign/501",
        )

        work1 = LocalLabWork(folder_name="ЛР 1", folder_path="/p/1", is_done=True)
        work2 = LocalLabWork(folder_name="лаб2", folder_path="/p/2", is_done=True)
        work3 = LocalLabWork(folder_name="ЛР 3", folder_path="/p/3", is_done=False)

        matched = self.matcher.match_assignment(assign, [work1, work2, work3])
        self.assertIsNotNone(matched)
        self.assertEqual(matched.folder_name, "лаб2")

        # Fallback по чистому номеру, когда тип не указан в названии папки
        work_num_only = LocalLabWork(folder_name="2", folder_path="/p/num2", is_done=True)
        matched_num = self.matcher.match_assignment(assign, [work1, work_num_only, work3])
        self.assertIsNotNone(matched_num)
        self.assertEqual(matched_num.folder_name, "2")

    def test_match_assignment_multiple_keywords(self):
        """Проверка нечеткого сопоставления задания по нескольким ключевым словам."""
        assign = MoodleAssignment(
            id=502,
            course_id=101,
            course_name="ТОЭ",
            section="РГР",
            title="Расчет переходных процессов в линейных электрических цепях",
            due_date_str="20.10.2026",
            submission_status="Не сдано",
            grade="-",
            url="http://test/502",
        )
        work = LocalLabWork(
            folder_name="переходных процессов цепях",
            folder_path="/p/toe",
            is_done=True,
        )
        matched = self.matcher.match_assignment(assign, [work])
        self.assertIsNotNone(matched)
        self.assertEqual(matched.folder_name, "переходных процессов цепях")

    def test_match_assignment_no_match(self):
        """Проверка возврата None при отсутствии подходящих локальных работ."""
        assign = MoodleAssignment(
            id=503,
            course_id=101,
            course_name="ООП",
            section="ЛР",
            title="Лабораторная работа 10",
            due_date_str="01.12.2026",
            submission_status="Не сдано",
            grade="-",
            url="http://test/503",
        )
        work = LocalLabWork(folder_name="ЛР 1", folder_path="/p/1", is_done=True)
        self.assertIsNone(self.matcher.match_assignment(assign, [work]))

    def test_match_real_student_courses_and_assignments(self):
        """Проверка 100% распознавания реальных папок 2 курса (сленг, опечатки, транслит)."""
        courses = [
            MoodleCourse(1, "Использование интерфейсов прикладного программирования операционных систем", "ИИППОС", "http://m/1"),
            MoodleCourse(2, "Дискретная математика", "ДМ", "http://m/2"),
            MoodleCourse(3, "Основы электроники", "ОЭ", "http://m/3"),
            MoodleCourse(4, "Системное программное обеспечение", "СПО", "http://m/4"),
            MoodleCourse(5, "Тестирование систем обработки информации", "ТСОИ", "http://m/5"),
            MoodleCourse(6, "Физика", "Физика", "http://m/6"),
            MoodleCourse(7, "Философия", "Философия", "http://m/7"),
        ]

        local_folders = {
            "iippos": LocalCourseFolder("IIPPOS", "/p/IIPPOS"),
            "дискретка": LocalCourseFolder("Дискретка", "/p/Дискретка"),
            "основыэлект": LocalCourseFolder("ОсновыЭлект", "/p/ОсновыЭлект"),
            "ситстемное": LocalCourseFolder("Ситстемное", "/p/Ситстемное"),
            "тестсистобр": LocalCourseFolder("ТестСистОбр", "/p/ТестСистОбр"),
            "физика": LocalCourseFolder("Физика", "/p/Физика"),
            "философия": LocalCourseFolder("Философия", "/p/Философия"),
            "записи лекций": LocalCourseFolder("Записи лекций", "/p/Записи"),
        }

        expected_matches = {
            1: "IIPPOS",
            2: "Дискретка",
            3: "ОсновыЭлект",
            4: "Ситстемное",
            5: "ТестСистОбр",
            6: "Физика",
            7: "Философия",
        }

        for c in courses:
            matched = self.matcher.match_course(c, local_folders)
            self.assertIsNotNone(matched, f"Курс {c.short_name} ({c.name}) должен быть распознан")
            self.assertEqual(matched.folder_name, expected_matches[c.id])

        # Записи лекций не должны ложно сопоставляться с предметами
        unknown_course = MoodleCourse(99, "Неизвестный спецкурс", "НСК", "http://m/99")
        self.assertIsNone(self.matcher.match_course(unknown_course, local_folders))

        # Проверка заданий: практика, пз, лабы с транслитом и рефераты
        works = [
            LocalLabWork("лаб1", "/p/l1", is_done=True),
            LocalLabWork("лаб2", "/p/l2", is_done=True),
            LocalLabWork("пр1", "/p/p1", is_done=True),
            LocalLabWork("пр2", "/p/p2", is_done=True),
            LocalLabWork("Философия Галилео Галилея", "/p/phil1", is_done=True),
        ]
        a1 = MoodleAssignment(1, 1, "ИИППОС", "ЛР", "Лабораторная работа 1. WinAPI", "", "", "", "")
        a2 = MoodleAssignment(2, 1, "ИИППОС", "Практика", "Практика №2", "", "", "", "")
        a3 = MoodleAssignment(3, 7, "Философия", "Рефераты", "Реферат: Философия Галилео Галилея", "", "", "", "")

        self.assertEqual(self.matcher.match_assignment(a1, works).folder_name, "лаб1")
        self.assertEqual(self.matcher.match_assignment(a2, works).folder_name, "пр2")
        self.assertEqual(self.matcher.match_assignment(a3, works).folder_name, "Философия Галилео Галилея")



class TestDiffEngine(unittest.TestCase):
    """Модульные тесты движка дифференциального анализа статусов DiffEngine."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.cache_file = Path(self.temp_dir.name) / "test_report.json"

        self.cache_patcher = patch("diff_engine.REPORT_CACHE_FILE", self.cache_file)
        self.cache_patcher.start()
        self.addCleanup(self.cache_patcher.stop)

        # Создаем изолированные мок-объекты зависимостей
        self.mock_parser = MagicMock()
        self.mock_scanner = MagicMock()
        self.mock_matcher = SmartMatcher(aliases_file=Path(self.temp_dir.name) / "aliases.json")
        self.mock_schedule = MagicMock()

        self.engine = DiffEngine(
            parser=self.mock_parser,
            scanner=self.mock_scanner,
            matcher=self.mock_matcher,
            schedule_client=self.mock_schedule,
        )

    def test_status_determination_lifecycle(self):
        """Проверка всех четырех статусов: Graded, Submitted, Ready (Done not submitted), In Progress."""
        course = MoodleCourse(id=201, name="ООП C#", short_name="ООП", url="http://moodle/201")
        self.mock_parser.get_courses.return_value = [course]

        # 4 задания, моделирующие все жизненные циклы:
        # 1. Graded: сдано и оценено
        a_graded = MoodleAssignment(
            id=1, course_id=201, course_name="ООП", section="ЛР",
            title="Лабораторная работа 1", due_date_str="01.10.2026",
            submission_status="Оценено", grade="5", url="http://moodle/a/1",
            is_submitted=True, is_graded=True
        )
        # 2. Submitted: отправлено, ожидает проверки
        a_submitted = MoodleAssignment(
            id=2, course_id=201, course_name="ООП", section="ЛР",
            title="Лабораторная работа 2", due_date_str="08.10.2026",
            submission_status="Сдано", grade="-", url="http://moodle/a/2",
            is_submitted=True, is_graded=False
        )
        # 3. Ready (Done not submitted): выполнено локально (код/отчет), но не загружено
        a_ready = MoodleAssignment(
            id=3, course_id=201, course_name="ООП", section="ЛР",
            title="Лабораторная работа 3", due_date_str="15.10.2026",
            submission_status="Не сдано", grade="-", url="http://moodle/a/3",
            is_submitted=False, is_graded=False
        )
        # 4. In Progress / Not done: не выполнено на ПК и не загружено
        a_not_done = MoodleAssignment(
            id=4, course_id=201, course_name="ООП", section="ЛР",
            title="Лабораторная работа 4", due_date_str="22.10.2026",
            submission_status="Не сдано", grade="-", url="http://moodle/a/4",
            is_submitted=False, is_graded=False
        )

        self.mock_parser.get_multiple_courses_assignments.return_value = {
            201: [a_graded, a_submitted, a_ready, a_not_done]
        }

        # Локальные папки
        local_work3 = LocalLabWork(
            folder_name="ЛР 3", folder_path="/local/oop/lr3",
            is_done=True, has_code=True, has_report=True
        )
        local_work4 = LocalLabWork(
            folder_name="ЛР 4", folder_path="/local/oop/lr4",
            is_done=False, has_code=False, has_report=False
        )
        local_folder = LocalCourseFolder(
            folder_name="ООП", folder_path="/local/oop",
            works=[local_work3, local_work4]
        )
        self.mock_scanner.scan.return_value = {"ооп": local_folder}

        # Отключаем фильтрацию расписания в данном тесте
        report = self.engine.generate_report(filter_by_schedule=False)

        self.assertEqual(report.total_courses, 1)
        self.assertEqual(report.total_assignments, 4)
        self.assertEqual(report.total_submitted, 2)            # graded + submitted
        self.assertEqual(report.total_done_not_submitted, 1)   # ready
        self.assertEqual(report.total_not_done, 1)             # in progress / not done

        items = report.courses[0].items
        # 1. Graded
        self.assertEqual(items[0].status, WorkStatus.GRADED)
        self.assertIn("Оценено (5)", items[0].status_label)

        # 2. Submitted
        self.assertEqual(items[1].status, WorkStatus.SUBMITTED)
        self.assertIn("Сдано (на проверке)", items[1].status_label)

        # 3. Ready (DONE_NOT_SUBMITTED)
        self.assertEqual(items[2].status, WorkStatus.DONE_NOT_SUBMITTED)
        self.assertIn("Готово на ПК", items[2].status_label)
        self.assertTrue(items[2].has_code)
        self.assertTrue(items[2].has_report)

        # 4. In Progress (NOT_DONE)
        self.assertEqual(items[3].status, WorkStatus.NOT_DONE)
        self.assertIn("Не сделано", items[3].status_label)

    def test_schedule_filtering_rules(self):
        """Проверка отсечения архивных курсов прошлых групп и сопоставления расписания."""
        schedule = [
            ScheduleDiscipline(
                full_name="Объектно-ориентированное программирование",
                abbr="ООП",
                teachers=["Дерюгина О.М."]
            )
        ]

        # 1. Курс текущего семестра
        course_active = MoodleCourse(
            id=301,
            name="Объектно-ориентированное программирование (ИУК5-31Б)",
            short_name="ООП",
            url="http://moodle/301",
            teachers=["Дерюгина О.М."]
        )
        self.assertTrue(self.engine.is_course_in_schedule(course_active, schedule))

        # 2. Архивный курс 1 курса (группа 11Б), не должен быть включен
        course_old = MoodleCourse(
            id=302,
            name="Программирование на C++ (ИУК5-11Б 2025)",
            short_name="Информатика 11Б",
            url="http://moodle/302",
        )
        self.assertFalse(self.engine.is_course_in_schedule(course_old, schedule))

        # 3. «Основы программирования (2026)» (1 курс, Антипова) не должен ошибочно матчиться на 2 курс!
        course_osnovy = MoodleCourse(
            id=11945,
            name="Основы программирования (2026)",
            short_name="Основы программирования",
            url="http://moodle/11945",
            teachers=["Антипова Ольга Викторовна"],
        )
        schedule_with_iippos = [
            ScheduleDiscipline(
                full_name="Использование интерфейсов прикладного программирования операционных систем",
                abbr="ИИППОС",
                teachers=["Антипова Ольга"],
            )
        ]
        self.assertFalse(self.engine.is_course_in_schedule(course_osnovy, schedule_with_iippos))

        # 4. Актуальный курс 2 курса «ИИППОС» того же преподавателя должен успешно проходить
        course_iippos = MoodleCourse(
            id=13105,
            name="Использование интерфейсов прикладного программирования операционных систем",
            short_name="Использование интерфейсов прикладного программирования операционных систем",
            url="http://moodle/13105",
            teachers=["Антипова Ольга Викторовна", "Фадеев Вячеслав Олегович"],
        )
        self.assertTrue(self.engine.is_course_in_schedule(course_iippos, schedule_with_iippos))

    def test_report_cache_save_and_load_roundtrip(self):
        """Проверка сериализации отчета в JSON-кеш и его корректного восстановления."""
        item = ComparedItem(
            course_name="ООП",
            assignment_title="ЛР 1",
            status=WorkStatus.DONE_NOT_SUBMITTED,
            status_label="Готово на ПК (НЕ СДАНО!)",
            due_date="15.10.2026",
            grade="-",
            moodle_url="http://moodle/item/1",
            local_folder_name="ЛР 1",
            local_folder_path="/path/lr1",
            has_report=True,
            has_code=True,
        )
        c_report = CourseReport(
            course_name="ООП",
            course_id=201,
            teachers=["Дерюгина О.М."],
            local_folder_matched="ООП",
            items=[item],
            total_assignments=1,
            submitted_count=0,
            done_not_submitted_count=1,
            not_done_count=0,
        )
        orig_report = SystemReport(
            courses=[c_report],
            total_courses=1,
            total_assignments=1,
            total_submitted=0,
            total_done_not_submitted=1,
            total_not_done=0,
            local_orphan_folders=["Лишняя_папка"],
        )

        # Сохранение
        self.engine.save_report_cache(orig_report)
        self.assertTrue(self.cache_file.exists())

        # Загрузка
        loaded_report = self.engine.load_report_cache()
        self.assertIsNotNone(loaded_report)
        self.assertEqual(loaded_report.total_courses, 1)
        self.assertEqual(loaded_report.total_done_not_submitted, 1)
        self.assertEqual(loaded_report.local_orphan_folders, ["Лишняя_папка"])

        loaded_item = loaded_report.courses[0].items[0]
        self.assertEqual(loaded_item.status, WorkStatus.DONE_NOT_SUBMITTED)
        self.assertEqual(loaded_item.has_report, True)
        self.assertEqual(loaded_item.has_code, True)

    def test_report_cache_missing_and_corrupt(self):
        """Проверка устойчивости load_report_cache к отсутствующим и поврежденным файлам."""
        # Файл не существует
        if self.cache_file.exists():
            self.cache_file.unlink()
        self.assertIsNone(self.engine.load_report_cache())

        # Файл содержит невалидный JSON
        self.cache_file.write_text("{невалидный: json syntax...", encoding="utf-8")
        self.assertIsNone(self.engine.load_report_cache())

    def test_generate_report_local_orphan_folders(self):
        """Проверка выявления локальных папок на диске, не привязанных к курсам Moodle."""
        course = MoodleCourse(id=202, name="Физика", short_name="Физика", url="http://moodle/202")
        assign = MoodleAssignment(
            id=10, course_id=202, course_name="Физика", section="ЛР",
            title="Лабораторная 1", due_date_str="-", submission_status="Сдано",
            grade="4", url="http://moodle/10", is_submitted=True, is_graded=True
        )
        self.mock_parser.get_courses.return_value = [course]
        self.mock_parser.get_multiple_courses_assignments.return_value = {202: [assign]}

        folder_matched = LocalCourseFolder(folder_name="Физика", folder_path="/local/phys")
        folder_orphan = LocalCourseFolder(folder_name="Архив_2024_Неактуально", folder_path="/local/archive")
        self.mock_scanner.scan.return_value = {
            "физика": folder_matched,
            "архив_2024_неактуально": folder_orphan,
        }

        report = self.engine.generate_report(filter_by_schedule=False)
        self.assertIn("Архив_2024_Неактуально", report.local_orphan_folders)

    def test_diff_engine_auth_property_and_update_credentials(self):
        """Проверка @property auth и метода update_credentials в DiffEngine."""
        self.mock_parser.auth = MagicMock()
        self.assertEqual(self.engine.auth, self.mock_parser.auth)

        self.engine.update_credentials("new_user", "new_pass", "ИУК5-11Б")
        self.mock_parser.auth.update_credentials.assert_called_once_with("new_user", "new_pass")
        self.mock_schedule.update_credentials.assert_called_once_with("new_user", "new_pass", "ИУК5-11Б")

    def test_dynamic_schedule_filtering_different_grades(self):
        """Проверка динамической фильтрации дисциплин по семестрам для 1-го и 2-го курсов."""
        schedule_dummy = [ScheduleDiscipline(full_name="Программирование", abbr="Прог", teachers=[])]

        course_sem1 = MoodleCourse(
            id=401,
            name="Программирование на C++ (ИУК5-11Б 2026-2027)",
            short_name="Прог",
            url="http://moodle/401",
        )
        course_sem3 = MoodleCourse(
            id=402,
            name="Объектно-ориентированное программирование (ИУК5-31Б 2026-2027)",
            short_name="ООП",
            url="http://moodle/402",
        )

        # Студент 1-го курса (группа ИУК5-11Б) -> курс 1-го семестра НЕ должен отсекаться как старый
        self.mock_schedule.group = "ИУК5-11Б"
        self.assertTrue(self.engine.is_course_in_schedule(course_sem1, schedule_dummy))

        # Студент 2-го курса (группа ИУК5-31Б) -> курс 1-го семестра ДОЛЖЕН отсекаться как пройденный
        self.mock_schedule.group = "ИУК5-31Б"
        self.assertFalse(self.engine.is_course_in_schedule(course_sem1, schedule_dummy))
        self.assertTrue(self.engine.is_course_in_schedule(course_sem3, schedule_dummy))

    def test_lks_schedule_client_update_credentials_and_fallback(self):
        """Проверка обновления учетных данных и логики fallback UUID в LKSScheduleClient."""
        client = LKSScheduleClient(login="old_l", password="old_p", group="ИУК5-31Б")
        client.session.cookies.set("dummy", "val")
        self.assertEqual(len(client.session.cookies), 1)

        # Обновление
        client.update_credentials("new_l", "new_p", "ИУК5-11Б")
        self.assertEqual(client.login, "new_l")
        self.assertEqual(client.password, "new_p")
        self.assertEqual(client.group, "ИУК5-11Б")
        self.assertEqual(len(client.session.cookies), 0)

        # Без LKS_FALLBACK_GROUP_UUID при пустом поиске должен использоваться кэш
        with patch.dict(os.environ, {"LKS_FALLBACK_GROUP_UUID": ""}, clear=False):
            with patch.object(client, "login_lks", return_value=True):
                with patch.object(client.session, "get") as mock_get:
                    mock_resp = MagicMock()
                    mock_resp.status_code = 200
                    mock_resp.json.return_value = []
                    mock_get.return_value = mock_resp
                    with patch.object(client, "_load_cache", return_value=[]) as mock_cache:
                        res = client.get_schedule_disciplines(force=True)
                        mock_cache.assert_called_once()
                        self.assertEqual(res, [])

        # При явно заданном LKS_FALLBACK_GROUP_UUID в env используется fallback UUID
        custom_uuid = "11111111-2222-3333-4444-555555555555"
        client_env = LKSScheduleClient(login="u", password="p", group="ИУК5-31Б")
        with patch.dict(os.environ, {"LKS_FALLBACK_GROUP_UUID": custom_uuid}, clear=False):
            with patch.object(client_env, "login_lks", return_value=True):
                with patch.object(client_env.session, "get") as mock_get:
                    r_search = MagicMock()
                    r_search.status_code = 200
                    r_search.json.return_value = []
                    r_sched = MagicMock()
                    r_sched.status_code = 200
                    r_sched.json.return_value = {"data": {"schedule": []}}
                    mock_get.side_effect = [r_search, r_sched]
                    with patch.object(client_env, "_save_cache"):
                        client_env.get_schedule_disciplines(force=True)
                        self.assertIn(custom_uuid, mock_get.call_args_list[1][0][0])

    def test_lks_cache_group_metadata_and_invalidation(self):
        """Проверка сохранения метаданных группы в кэше LKS и инвалидации при смене группы."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_cache = Path(tmp_dir) / "test_sched.json"
            client = LKSScheduleClient(login="u", password="p", group="ИУК5-31Б")
            client.cache_file = test_cache
            disc = ScheduleDiscipline(full_name="ООП", abbr="ООП", teachers=["Дерюгина О.М."])

            # Сохранение кэша для группы 31Б
            client._save_cache([disc])
            self.assertTrue(client.cache_file.exists())

            # Чтение тем же клиентом (31Б) — данные успешно возвращаются
            loaded_same = client._load_cache()
            self.assertEqual(len(loaded_same), 1)
            self.assertEqual(loaded_same[0].abbr, "ООП")

            # Чтение клиентом с новой группой (41Б) — кэш инвалидируется
            client_new = LKSScheduleClient(login="u", password="p", group="ИУК5-41Б")
            client_new.cache_file = test_cache
            loaded_new = client_new._load_cache()
            self.assertEqual(loaded_new, [])


class TestAcademicCalendar(unittest.TestCase):
    """Тесты модуля расчета академического календаря и автоадаптации к семестрам."""

    def test_academic_context_fall_and_spring(self):
        """Проверка определения осеннего и весеннего семестров."""
        import datetime as dt_module
        # Осенний семестр: октябрь 2026
        dt_fall = dt_module.datetime(2026, 10, 9)
        ctx_fall = get_current_academic_context(dt_fall)
        self.assertFalse(ctx_fall.is_spring_semester)
        self.assertEqual(ctx_fall.academic_year, "2026-2027")
        self.assertEqual(ctx_fall.semester_parity, 1)

        # Весенний семестр: февраль 2027 (наступление 4-го семестра для группы 31Б)
        dt_spring = dt_module.datetime(2027, 2, 15)
        ctx_spring = get_current_academic_context(dt_spring)
        self.assertTrue(ctx_spring.is_spring_semester)
        self.assertEqual(ctx_spring.academic_year, "2026-2027")
        self.assertEqual(ctx_spring.semester_parity, 2)

        # Зимняя сессия: январь 2027
        dt_jan = dt_module.datetime(2027, 1, 15)
        ctx_jan = get_current_academic_context(dt_jan)
        self.assertFalse(ctx_jan.is_spring_semester)
        self.assertEqual(ctx_jan.academic_year, "2026-2027")

    def test_calculate_next_semester_group(self):
        """Проверка расчета группы следующего семестра (31Б -> 41Б, 11Б -> 21Б и т.д.)."""
        self.assertEqual(calculate_next_semester_group("ИУК5-31Б"), "ИУК5-41Б")
        self.assertEqual(calculate_next_semester_group("ИУК5-11Б"), "ИУК5-21Б")
        self.assertEqual(calculate_next_semester_group("ИУК5-71Б"), "ИУК5-81Б")
        self.assertEqual(calculate_next_semester_group("иук5-32б"), "ИУК5-42Б")
        # 8 семестр — последний бакалавриата, переход возвращает None
        self.assertIsNone(calculate_next_semester_group("ИУК5-81Б"))
        self.assertIsNone(calculate_next_semester_group(""))
        self.assertIsNone(calculate_next_semester_group("СлучайныйТекст"))




# ============================================================================
# 3. ТЕСТЫ: BackupManager, инкрементальный бэкап и ротация снимков
# ============================================================================

class TestBackupManager(unittest.TestCase):
    """Модульные тесты системы резервного копирования и ротации снимков."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.base_path = Path(self.temp_dir.name)

        self.source_dir = self.base_path / "StudyDir"
        self.backup_dir = self.base_path / "BackupDir"
        self.source_dir.mkdir(parents=True)
        self.backup_dir.mkdir(parents=True)

        self.bm = BackupManager(source_dir=self.source_dir, target_dir=self.backup_dir)

    def test_sync_incremental(self):
        """Проверка инкрементальной синхронизации (копирование только новых/измененных файлов)."""
        file1 = self.source_dir / "lab1.docx"
        file1.write_text("Отчет по работе 1", encoding="utf-8")

        # 1-я синхронизация: файл должен скопироваться
        stats1 = self.bm.sync()
        self.assertEqual(stats1["scanned"], 1)
        self.assertEqual(stats1["copied"], 1)
        self.assertEqual(stats1["skipped"], 0)
        self.assertTrue((self.backup_dir / "lab1.docx").exists())

        # 2-я синхронизация без изменений: файл пропускается
        stats2 = self.bm.sync()
        self.assertEqual(stats2["scanned"], 1)
        self.assertEqual(stats2["copied"], 0)
        self.assertEqual(stats2["skipped"], 1)

        # Модифицируем файл (меняем время и содержимое)
        time.sleep(0.05)
        file1.write_text("Отчет по работе 1 (дополненный)", encoding="utf-8")
        stats3 = self.bm.sync()
        self.assertEqual(stats3["copied"], 1)
        self.assertEqual(stats3["skipped"], 0)

    def test_create_snapshot_filters_temp_files(self):
        """Проверка исключения временных файлов и каталогов сборки из архива."""
        # Создаем полезный файл
        (self.source_dir / "Program.cs").write_text("class Program {}", encoding="utf-8")

        # Создаем артефакты сборки, которые должны быть проигнорированы
        bin_dir = self.source_dir / "bin" / "Debug"
        bin_dir.mkdir(parents=True)
        (bin_dir / "App.exe").write_text("binary", encoding="utf-8")
        (self.source_dir / "temp.tmp").write_text("temp", encoding="utf-8")
        (self.source_dir / "build.log").write_text("log", encoding="utf-8")

        res = self.bm.create_snapshot(max_archives=3)
        self.assertTrue(Path(res["snapshot_path"]).exists())

        with zipfile.ZipFile(res["snapshot_path"], "r") as zf:
            namelist = zf.namelist()
            self.assertIn("Program.cs", namelist)
            # Временные файлы отсутствуют в архиве
            self.assertNotIn("bin/Debug/App.exe", namelist)
            self.assertNotIn("temp.tmp", namelist)
            self.assertNotIn("build.log", namelist)

    def test_create_snapshot_retention_policy_limit_3(self):
        """Проверка ротации снимков: сохранение строго не более 3 архивов."""
        (self.source_dir / "code.py").write_text("print('test')", encoding="utf-8")

        snapshots_dir = self.backup_dir / "Snapshots"
        snapshots_dir.mkdir(parents=True, exist_ok=True)

        # Имитируем создание 5 последовательных архивов с разным mtime
        created_archives = []
        base_time = 1700000000.0

        for i in range(1, 6):
            archive_path = snapshots_dir / f"Snapshot_2026-09-23_10-00-0{i}.zip"
            with zipfile.ZipFile(archive_path, "w") as zf:
                zf.writestr(f"file_{i}.txt", f"content {i}")
            # Устанавливаем возрастающий mtime
            mtime = base_time + (i * 60)
            os.utime(archive_path, (mtime, mtime))
            created_archives.append(archive_path)

        self.assertEqual(len(list(snapshots_dir.glob("Snapshot_*.zip"))), 5)

        # Вызываем создание нового снимка с политикой max_archives=3
        res = self.bm.create_snapshot(max_archives=3)

        current_archives = sorted(
            snapshots_dir.glob("Snapshot_*.zip"),
            key=lambda p: p.stat().st_mtime,
            reverse=True
        )

        # Проверяем, что на диске осталось ровно 3 самых свежих архива
        self.assertEqual(len(current_archives), 3)
        self.assertEqual(res["retained_archives_count"], 3)
        # Старые архивы (1, 2, 3) удалены
        self.assertFalse(created_archives[0].exists())
        self.assertFalse(created_archives[1].exists())

    def test_sync_missing_source_directory(self):
        """Проверка корректной обработки несуществующего исходного каталога."""
        non_existent = self.base_path / "NonExistent"
        bm_broken = BackupManager(source_dir=non_existent, target_dir=self.backup_dir)
        stats = bm_broken.sync()
        self.assertIn("error_message", stats)
        self.assertEqual(stats["copied"], 0)

    def test_create_snapshot_max_total_mb_pruning(self):
        """Проверка очистки архивов при превышении лимита суммарного объема max_total_mb."""
        (self.source_dir / "large.txt").write_text("A" * 50000, encoding="utf-8")
        snapshots_dir = self.backup_dir / "Snapshots"
        snapshots_dir.mkdir(parents=True, exist_ok=True)

        base_time = 1700000000.0
        for i in range(1, 4):
            p = snapshots_dir / f"Snapshot_2026-09-23_11-00-0{i}.zip"
            with zipfile.ZipFile(p, "w") as zf:
                zf.writestr(f"file_{i}.txt", "X" * 100000)
            mtime = base_time + (i * 60)
            os.utime(p, (mtime, mtime))

        res = self.bm.create_snapshot(max_archives=10, max_total_mb=0.05)
        self.assertGreater(res["old_archives_cleaned"], 0)
        self.assertGreaterEqual(res["retained_archives_count"], 1)

    def test_create_snapshot_missing_source_directory(self):
        """Проверка исключения FileNotFoundError при попытке создать снимок несуществующей папки."""
        missing_src = self.base_path / "DoesNotExist"
        bm_missing = BackupManager(source_dir=missing_src, target_dir=self.backup_dir)
        with self.assertRaises(FileNotFoundError):
            bm_missing.create_snapshot()


# ============================================================================
# 4. ТЕСТЫ: WindowsVault, DPAPI шифрование и обработка fallback
# ============================================================================

class TestWindowsVault(unittest.TestCase):
    """Модульные тесты безопасного хранилища учетных данных WindowsVault."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.vault_file = Path(self.temp_dir.name) / "vault.bin"
        self.vault = WindowsVault(vault_file=self.vault_file)

    def test_vault_set_get_roundtrip_dpapi(self):
        """Проверка полного цикла шифрования и расшифровки через DPAPI."""
        key = "TEST_API_KEY"
        secret_value = "super_secret_token_12345!@#"

        self.vault.set(key, secret_value)
        self.assertTrue(self.vault_file.exists())

        # Проверяем, что файл на диске зашифрован (не содержит открытого текста)
        with open(self.vault_file, "rb") as f:
            raw_bytes = f.read()
        self.assertNotIn(secret_value.encode("utf-8"), raw_bytes)

        # Расшифровываем через интерфейс хранилища
        recovered = self.vault.get(key)
        self.assertEqual(recovered, secret_value)

    def test_vault_multiple_keys(self):
        """Проверка сохранения и извлечения нескольких учетных записей."""
        credentials = {
            "BMSTU_LOGIN": "student_bauman",
            "BMSTU_PASSWORD": "SecretPassword2026",
            "TELEGRAM_CHAT_ID": "123456789",
        }
        for k, v in credentials.items():
            self.vault.set(k, v)

        for k, expected_v in credentials.items():
            self.assertEqual(self.vault.get(k), expected_v)

    def test_vault_missing_key_and_fallback(self):
        """Проверка возврата значений по умолчанию при отсутствии ключа."""
        self.assertEqual(self.vault.get("UNKNOWN_KEY"), "")
        self.assertEqual(self.vault.get("UNKNOWN_KEY", default="fallback_val"), "fallback_val")

    def test_vault_corrupted_file_handling(self):
        """Проверка устойчивости к поврежденным байтам в файле хранилища."""
        # Записываем мусорные байты, не являющиеся валидным DPAPI-блоком
        self.vault_file.write_bytes(b"\x00\x01\x02\xFF\xFE\xFDcorrupted")
        data = self.vault._read_vault()
        self.assertEqual(data, {})
        self.assertEqual(self.vault.get("ANY_KEY", "safe"), "safe")

    def test_get_secure_password_workflow(self):
        """Проверка функции get_secure_password с сохранением резервного пароля."""
        # Подменяем глобальный vault на тестовый экземпляр
        with patch("vault.vault", self.vault):
            # 1. Первый запуск: пароля нет, сохраняется fallback
            pwd = get_secure_password(default_fallback="initial_password_123")
            self.assertEqual(pwd, "initial_password_123")
            self.assertEqual(self.vault.get("BMSTU_PASSWORD"), "initial_password_123")

            # 2. Второй запуск: возвращается уже сохраненный из хранилища
            pwd_cached = get_secure_password(default_fallback="other_password")
            self.assertEqual(pwd_cached, "initial_password_123")

    @unittest.skipUnless(IS_DPAPI_AVAILABLE, "Windows DPAPI required")
    def test_vault_dpapi_exception_on_write(self):
        """Проверка перехвата исключения при сбое DPAPI на записи без краша."""
        with patch("vault.win32crypt.CryptProtectData", side_effect=Exception("DPAPI access denied")):
            self.vault.set("FAIL_KEY", "value")

    @unittest.skipUnless(IS_DPAPI_AVAILABLE, "Windows DPAPI required")
    def test_vault_dpapi_exception_on_read(self):
        """Проверка возврата пустого словаря при ошибке дешифрования DPAPI."""
        self.vault_file.write_bytes(b"some_encrypted_bytes")
        with patch("vault.win32crypt.CryptUnprotectData", side_effect=Exception("Decryption failure")):
            self.assertEqual(self.vault._read_vault(), {})

    def test_vault_cross_platform_fallback(self):
        """Проверка работы локального fallback-хранилища без win32crypt (для Linux/macOS CI)."""
        with patch("vault.win32crypt", None):
            fallback_file = Path(self.temp_dir.name) / "fallback_vault.bin"
            v = WindowsVault(vault_file=fallback_file)
            v.set("BMSTU_LOGIN", "linux_user")
            self.assertEqual(v.get("BMSTU_LOGIN"), "linux_user")
            fallback_file.write_bytes(b"\xFF\xFEnot_valid_base64")
            self.assertEqual(v._read_vault(), {})

    def test_get_secure_password_ignore_placeholder(self):
        """Проверка игнорирования плейсхолдера stored_in_windows_vault."""
        with patch("vault.vault", self.vault):
            pwd = get_secure_password(default_fallback="stored_in_windows_vault")
            self.assertEqual(pwd, "")
            self.assertEqual(self.vault.get("BMSTU_PASSWORD"), "")


# ============================================================================
# 5. ТЕСТЫ: Структурная целостность и контроль ресурсов (tracemalloc, py_compile)
# ============================================================================

class TestCodeIntegrityAndPerformance(unittest.TestCase):
    """Тесты структурной целостности исходного кода и контроля утечек памяти."""

    def test_py_compile_all_core_modules(self):
        """Проверка отсутствия синтаксических ошибок во всех модулях ядра через py_compile."""
        import py_compile
        workspace = Path(__file__).resolve().parent.parent
        core_files = [
            "academic_calendar.py",
            "auth_dialog.py",
            "backup_manager.py",
            "bmstu_auth.py",
            "bot.py",
            "cli_report.py",
            "config.py",
            "create_distribution.py",
            "desktop_app.py",
            "diff_engine.py",
            "execution_capture.py",
            "lks_schedule.py",
            "local_scanner.py",
            "moodle_parser.py",
            "report_dialog.py",
            "report_generator.py",
            "report_schemas.py",
            "run.py",
            "smart_matcher.py",
            "vault.py",
        ]
        for fname in core_files:
            target = workspace / fname
            with self.subTest(file=fname):
                self.assertTrue(target.exists(), f"Файл {fname} не найден")
                compiled_path = py_compile.compile(str(target), doraise=True)
                self.assertIsNotNone(compiled_path)

    def test_memory_stability_tracemalloc(self):
        """Проверка отсутствия утечек памяти при многократном сопоставлении курсов."""
        import tracemalloc
        tracemalloc.start()
        snapshot_before = tracemalloc.take_snapshot()

        matcher = SmartMatcher()
        for i in range(100):
            course = MoodleCourse(id=i, name=f"Курс {i}", short_name=f"К{i}", url="http://test")
            folder = LocalCourseFolder(folder_name=f"К{i}", folder_path=f"/path/{i}")
            matcher.match_course(course, {f"к{i}": folder})

        snapshot_after = tracemalloc.take_snapshot()
        tracemalloc.stop()

        top_stats = snapshot_after.compare_to(snapshot_before, "lineno")
        total_growth_kb = sum(stat.size_diff for stat in top_stats) / 1024
        # Рост памяти за 100 циклов не должен превышать порог допустимого рабочего фрейма
        self.assertLess(total_growth_kb, 4096, f"Подозрение на утечку памяти: прирост {total_growth_kb:.2f} KB")


# ============================================================================
# 8. ТЕСТЫ: BMSTUAuthSession и MoodleParser
# ============================================================================

class TestMoodleParserAndAuth(unittest.TestCase):
    """Тестирование механизмов верификации сессии и извлечения курсов/заданий Moodle."""

    def test_verify_session_detection_authenticated_vs_anonymous(self):
        """Проверка, что verify_session различает авторизованный профиль и страницу гостя."""
        auth = BMSTUAuthSession(login="test_user", password="test_password")

        # 1. Ответ анонимного пользователя (ссылка Вход, нет userbutton)
        mock_resp_anon = MagicMock()
        mock_resp_anon.status_code = 200
        mock_resp_anon.url = "https://e-learning.bmstu.ru/kaluga/"
        mock_resp_anon.text = "<html><body><div class='usermenu'><a href='login/index.php'>Вход</a></div>Калужский филиал</body></html>"

        with patch.object(auth.session, "get", return_value=mock_resp_anon):
            self.assertFalse(auth.verify_session(), "Анонимная страница не должна считаться авторизованной сессией!")

        # 2. Ответ авторизованного пользователя (есть userbutton и logout)
        mock_resp_auth = MagicMock()
        mock_resp_auth.status_code = 200
        mock_resp_auth.url = "https://e-learning.bmstu.ru/kaluga/"
        mock_resp_auth.text = "<html><body><div class='userbutton'><span class='userinitials'>СИ</span></div><a href='login/logout.php'>Выход</a></body></html>"

        with patch.object(auth.session, "get", return_value=mock_resp_auth):
            self.assertTrue(auth.verify_session(), "Авторизованная страница с userbutton должна подтверждать сессию!")

        # 3. Ответ с кодом 404/500 или редиректом на login
        mock_resp_err = MagicMock()
        mock_resp_err.status_code = 404
        mock_resp_err.url = "https://e-learning.bmstu.ru/kaluga/auth/oauth2bmstu/login.php"
        mock_resp_err.text = "404 Not Found"

        with patch.object(auth.session, "get", return_value=mock_resp_err):
            self.assertFalse(auth.verify_session())

    def test_moodle_parser_get_courses_coursebox(self):
        """Проверка корректного извлечения курсов из блоков div.coursebox."""
        mock_auth = MagicMock()
        mock_auth.verify_session.return_value = True

        mock_resp = MagicMock()
        mock_resp.text = """
        <div class="courses frontpage-course-list-enrolled">
            <div class="coursebox">
                <h3 class="coursename"><a href="https://e-learning.bmstu.ru/kaluga/course/view.php?id=13067">Основы электроники, ИУК5-31Б (2026-2027)</a></h3>
                <ul class="teachers">
                    <li>Преподаватель: Полпудников Сергей Викторович</li>
                </ul>
            </div>
            <div class="coursebox">
                <h3 class="coursename"><a href="https://e-learning.bmstu.ru/kaluga/course/view.php?id=13445">Системное программирование. ИУК5-31Б. (2026-27)</a></h3>
                <a href="https://e-learning.bmstu.ru/kaluga/user/profile.php?id=999">Красавин Евгений Васильевич</a>
            </div>
        </div>
        """
        mock_auth.get.return_value = mock_resp

        parser = MoodleParser(auth_session=mock_auth)
        courses = parser.get_courses()

        self.assertEqual(len(courses), 2)
        c1 = courses[0]
        self.assertEqual(c1.id, 13067)
        self.assertEqual(c1.short_name, "Основы электроники")
        self.assertIn("Полпудников Сергей Викторович", c1.teachers)

        c2 = courses[1]
        self.assertEqual(c2.id, 13445)
        self.assertEqual(c2.short_name, "Системное программирование")
        self.assertIn("Красавин Евгений Васильевич", c2.teachers)

    def test_moodle_parser_get_course_assignments_and_statuses(self):
        """Проверка разбора таблицы заданий и точного распознавания статусов сдачи."""
        mock_auth = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = """
        <table class="generaltable">
            <tr><th>Секция</th><th>Задание</th><th>Срок сдачи</th><th>Ответ</th><th>Оценка</th></tr>
            <tr>
                <td>Тема 1</td>
                <td><a href="view.php?id=216483">Лабораторная работа №1</a></td>
                <td>-</td>
                <td>Ответ не представлен</td>
                <td>-</td>
            </tr>
            <tr>
                <td>Тема 2</td>
                <td><a href="view.php?id=216484">Лабораторная работа №2</a></td>
                <td>-</td>
                <td>Отправлено для оценивания</td>
                <td>4,00</td>
            </tr>
        </table>
        """
        mock_auth.get.return_value = mock_resp

        parser = MoodleParser(auth_session=mock_auth)
        course = MoodleCourse(id=13067, name="Основы электроники", short_name="Основы электроники", url="")
        assigns = parser.get_course_assignments(course)

        self.assertEqual(len(assigns), 2)
        # 1. "Ответ не представлен" -> НЕ сдано
        self.assertEqual(assigns[0].id, 216483)
        self.assertFalse(assigns[0].is_submitted)
        self.assertFalse(assigns[0].is_graded)

        # 2. "Отправлено для оценивания" + 4,00 -> сдано и оценено
        self.assertEqual(assigns[1].id, 216484)
        self.assertTrue(assigns[1].is_submitted)
        self.assertTrue(assigns[1].is_graded)
        self.assertEqual(assigns[1].grade, "4,00")

    def test_diff_engine_cache_protection_on_empty_report(self):
        """Проверка, что случайный пустой отчет не затирает существующий валидный кеш."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_file = Path(tmp_dir) / "last_report.json"
            with patch("diff_engine.REPORT_CACHE_FILE", cache_file):
                engine = DiffEngine()

                # Сохраняем валидный отчет
                valid_course = CourseReport(
                    course_name="ООП", course_id=10, teachers=[], local_folder_matched="ооп",
                    items=[], total_assignments=5
                )
                valid_report = SystemReport(courses=[valid_course], total_courses=1, total_assignments=5)
                engine.save_report_cache(valid_report)
                self.assertTrue(cache_file.exists())

                # Пытаемся сохранить пустой отчет (0 курсов)
                empty_report = SystemReport(courses=[], total_courses=0, total_assignments=0)
                engine.save_report_cache(empty_report)

                # Кеш должен сохранить предыдущий валидный отчет!
                restored = engine.load_report_cache()
                self.assertIsNotNone(restored)
                self.assertEqual(restored.total_courses, 1)
                self.assertEqual(restored.total_assignments, 5)


class TestModernizationAndPerformanceFeatures(unittest.TestCase):
    """Тесты функций БРС, методичек, отчётов ГОСТ, экспорта PDF и ZIP-упаковки."""

    def test_report_generator_multifile_code_and_zip_packaging(self):
        """Проверка рендеринга многофайлового листинга в ГОСТ-отчете и упаковки отчета + кода в .zip."""
        from report_generator import GostReportBuilder, ReportMetadata, package_code_and_report_zip

        with tempfile.TemporaryDirectory() as tmp_dir:
            wdir = Path(tmp_dir) / "lab1"
            wdir.mkdir(parents=True)
            (wdir / "Domain.cs").write_text("public class Domain {}", encoding="utf-8")
            (wdir / "Program.cs").write_text("class Program { static void Main() {} }", encoding="utf-8")

            multi_code = (
                "// === FILE: Domain.cs ===\npublic class Domain {}\n\n"
                "// === FILE: Program.cs ===\nclass Program { static void Main() {} }"
            )
            meta = ReportMetadata(
                discipline="ООП",
                work_type="Лабораторная работа",
                work_number="1",
                variant="1",
                code_content=multi_code,
                output_text="OK",
            )
            docx_path = wdir / "Отчет_Лаб1.docx"
            builder = GostReportBuilder(meta)
            builder.build(docx_path)
            self.assertTrue(docx_path.exists())

            zip_path = package_code_and_report_zip(docx_path, wdir)
            self.assertTrue(zip_path.exists())
            import zipfile
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = zf.namelist()
                self.assertIn("Отчет_Лаб1.docx", names)
                self.assertIn("Domain.cs", names)
                self.assertIn("Program.cs", names)

    def test_moodle_gradebook_materials_and_feedback_parsing(self):
        """Проверка парсинга БРС ведомости, методичек курса и комментария преподавателя из Moodle."""
        mock_auth = MagicMock()
        parser = MoodleParser(auth_session=mock_auth)

        # 1. Тест БРС ведомости
        grade_html = MagicMock()
        grade_html.status_code = 200
        grade_html.text = """
        <table class="user-grade">
            <tr>
                <th class="column-itemname">Лабораторная работа №1</th>
                <td class="column-grade">15,00</td>
                <td class="column-range">0–15</td>
                <td class="column-feedback">Отлично выполнено</td>
            </tr>
            <tr>
                <th class="column-itemname">Итоговая оценка за курс</th>
                <td class="column-grade">45,50</td>
                <td class="column-range">0–100</td>
            </tr>
        </table>
        """
        mock_auth.get.return_value = grade_html
        gb = parser.get_course_gradebook(101, "ООП")
        self.assertEqual(gb.current_points, 45.5)
        self.assertEqual(gb.max_points, 100.0)
        self.assertEqual(len(gb.rows), 2)

        # 2. Тест комментария преподавателя в задании
        assign_html = MagicMock()
        assign_html.status_code = 200
        assign_html.text = """
        <div id="intro" class="box generalbox">Тема: Списки. Цель работы: Изучить списки.</div>
        <div class="submissionstatustable">
            <table class="generaltable">
                <tr><th>Статус ответа</th><td>Отправлено для оценивания</td></tr>
                <tr><th>Статус оценивания</th><td>Оценено</td></tr>
                <tr><th>Оценка</th><td>12,00 / 15,00</td></tr>
                <tr><th>Комментарий к ответу</th><td>Добавьте обработку пустого списка в метод Remove</td></tr>
            </table>
        </div>
        """
        mock_auth.get.return_value = assign_html
        info = parser.get_assignment_instructions_and_files("https://e-learning.bmstu.ru/kaluga/mod/assign/view.php?id=555")
        self.assertEqual(info["submission_status"], "Отправлено для оценивания")
        self.assertEqual(info["grade"], "12,00 / 15,00")
        self.assertIn("Добавьте обработку пустого списка", info["feedback_comment"])

    def test_bmstu_report_generator_skill_compliance(self):
        """Проверка строгого соответствия генерируемых отчетов скиллу bmstu-report-generator (SKILL.md)."""
        import docx as _docx
        from report_generator import (
            GostReportBuilder,
            ReportMetadata,
            get_teacher_from_subject_dir,
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            subj_dir = Path(tmp_dir) / "IIPPOS"
            work_dir = subj_dir / "пр2"
            work_dir.mkdir(parents=True)
            (subj_dir / "Общее.txt").write_text("Преподаватель: Антипова Ольга Викторовна\n", encoding="utf-8")

            self.assertEqual(get_teacher_from_subject_dir(work_dir), "Антипова О. В.")

            meta = ReportMetadata(
                discipline="ИИППОС",
                work_type="Практическая работа",
                work_number="2",
                theme="Порождение дочерних процессов в ОС Linux",
                group="ИУК5-31Б",
                student_fio="Иванов И. И.",
                variant="9",
                objective="получить навыки разработки многозадачных приложений на языке C.",
                task_description="Разработать программу порождения дочерних процессов.",
                code_content="#include <stdio.h>\nint main() { return 0; }",
                code_filename="main.c",
                output_text="Тест №1. Штатный запуск: OK",
                control_questions=[
                    {"question": "Что возвращает системный вызов fork()?", "answer": "В дочернем процессе 0, в родительском PID потомка."}
                ],
                conclusions="В ходе выполнения практической работы освоены системные вызовы fork и waitpid.",
                subject_dir=work_dir,
            )
            out_docx = work_dir / "Отчет_ПР2.docx"
            GostReportBuilder(meta).build(out_docx)
            self.assertTrue(out_docx.exists())

            doc = _docx.Document(str(out_docx))
            all_p_texts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
            joined_text = "\n".join(all_p_texts)

            # 1. Титульный лист: заголовок ПРАКТИЧЕСКАЯ РАБОТА №2, Вариант №9, ТЕМА: ..., без слова ОТЧЕТ
            self.assertIn("ПРАКТИЧЕСКАЯ РАБОТА №2", all_p_texts)
            self.assertIn("Вариант №9", all_p_texts)
            self.assertIn("ТЕМА: Порождение дочерних процессов в ОС Linux", all_p_texts)
            self.assertNotIn("О Т Ч Е Т", joined_text)

            # 2. Таблица исполнителя: группа ИУК5-31Б, студент Иванов И. И., преподаватель Антипова О. В.
            t1_text = " | ".join(c.text.strip() for r in doc.tables[1].rows for c in r.cells)
            self.assertIn("ИУК5-31Б", t1_text)
            self.assertIn("Иванов И. И.", t1_text)
            self.assertIn("Антипова О. В.", t1_text)

            # 3. Строго 6 разделов тела отчета и отсутствие запрещённых разделов
            self.assertIn("Цель работы:", joined_text)
            self.assertIn("Вариант задания (Вариант 9):", joined_text)
            self.assertIn("Листинг программы (main.c):", joined_text)
            self.assertIn("Результаты работы программы:", joined_text)
            self.assertIn("Контрольные вопросы:", joined_text)
            self.assertIn("Что возвращает системный вызов fork()?", joined_text)
            self.assertIn("Вывод:", joined_text)
            self.assertNotIn("Описание алгоритма программы", joined_text)
            self.assertNotIn("Инструкция по сборке и запуску", joined_text)
            self.assertNotIn("Ход выполнения задания", joined_text)

            # 4. Листинг и результаты оформлены в таблицах (Consolas 9.5pt)
            self.assertGreaterEqual(len(doc.tables), 4)
            code_run = doc.tables[2].cell(0, 0).paragraphs[0].runs[0]
            self.assertEqual(code_run.font.name, "Consolas")
            self.assertAlmostEqual(code_run.font.size.pt, 9.5)

    def test_export_docx_to_pdf_uses_creationflags_and_escapes_quotes(self):
        """Регрессионный тест: export_docx_to_pdf передаёт creationflags (без опечатки) и экранирует апострофы."""
        from report_generator import export_docx_to_pdf

        with tempfile.TemporaryDirectory() as tmp_dir:
            src_docx = Path(tmp_dir) / "student's_report.docx"
            dst_pdf = Path(tmp_dir) / "student's_report.pdf"
            src_docx.write_bytes(b"PK\x03\x04dummy")

            def _fake_run(cmd, **kwargs):
                self.assertNotIn("creation_flags", kwargs)
                if os.name == "nt":
                    self.assertIn("creationflags", kwargs)
                # Проверка экранирования одинарной кавычки для PowerShell
                ps_code = cmd[-1]
                self.assertIn("student''s_report.docx", ps_code)
                dst_pdf.write_bytes(b"%PDF-1.4")
                res = MagicMock()
                res.returncode = 0
                return res

            with patch("report_generator.subprocess.run", side_effect=_fake_run) as mock_run:
                out = export_docx_to_pdf(src_docx, dst_pdf)
                mock_run.assert_called_once()
                self.assertEqual(out, dst_pdf.resolve())


class TestTelegramBot(unittest.TestCase):
    """Модульные тесты Telegram-бота: форматирование, нарезка HTML и декоратор авторизации."""

    def test_formatters_and_html_splitting(self):
        from bot import (
            format_done_not_uploaded,
            format_telegram_summary,
            format_unsubmitted_works,
            split_telegram_message,
        )

        course = CourseReport(
            course_name="Алгоритмы <C++>",
            course_id=10,
            teachers=[],
            local_folder_matched="Alg",
            total_assignments=2,
            submitted_count=0,
            done_not_submitted_count=1,
            not_done_count=1,
            items=[
                ComparedItem(
                    course_name="Алгоритмы <C++>",
                    assignment_title="ЛР 1",
                    status=WorkStatus.DONE_NOT_SUBMITTED,
                    status_label="Готово на ПК",
                    due_date="2026-10-10",
                    grade="-",
                    moodle_url="https://test/1",
                    local_folder_name="lab1",
                ),
                ComparedItem(
                    course_name="Алгоритмы <C++>",
                    assignment_title="ЛР 2",
                    status=WorkStatus.NOT_DONE,
                    status_label="Не сделано",
                    due_date="-",
                    grade="-",
                    moodle_url="https://test/2",
                ),
            ],
        )
        rep = SystemReport(
            courses=[course],
            total_courses=1,
            total_assignments=2,
            total_submitted=0,
            total_done_not_submitted=1,
            total_not_done=1,
        )

        summary = format_telegram_summary(rep)
        self.assertIn("Активных курсов: <b>1</b>", summary)

        unsub = format_unsubmitted_works(rep)
        self.assertIn("Алгоритмы &lt;C++&gt;", unsub)
        self.assertIn("[ГОТОВО НА ПК]", unsub)
        self.assertIn("[НЕ СДАНО]", unsub)

        done_local = format_done_not_uploaded(rep)
        self.assertIn("<code>lab1</code>", done_local)

        # Проверка разбиения длинного HTML строго по границам строк без разрыва тегов
        long_html = "\n".join(f"<b>Строка {i}</b>: <code>item_{i}</code>" for i in range(200))
        parts = split_telegram_message(long_html, limit=500)
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertLessEqual(len(p), 500)
            self.assertEqual(p.count("<b>"), p.count("</b>"))
            self.assertEqual(p.count("<code>"), p.count("</code>"))

    def test_auth_required_decorator_aiogram3_compatibility(self):
        from bot import make_auth_decorator

        auth_required = make_auth_decorator(lambda: "777")
        called = []

        @auth_required
        async def cmd_test(message):
            called.append(message.from_user.id)
            return "ok"

        # Точная 1-аргументная сигнатура (без *args/**kwargs), чтобы aiogram 3 DI не падал с TypeError
        sig = inspect.signature(cmd_test)
        self.assertEqual(list(sig.parameters.keys()), ["message"])

        # Чужой пользователь отклоняется
        msg_stranger = MagicMock()
        msg_stranger.from_user.id = 999
        msg_stranger.from_user.username = "stranger"
        msg_stranger.answer = AsyncMock()
        res_denied = asyncio.run(cmd_test(msg_stranger))
        self.assertIsNone(res_denied)
        msg_stranger.answer.assert_awaited_once()
        self.assertEqual(called, [])

        # Владелец допускается
        msg_owner = MagicMock()
        msg_owner.from_user.id = 777
        msg_owner.answer = AsyncMock()
        res_ok = asyncio.run(cmd_test(msg_owner))
        self.assertEqual(res_ok, "ok")
        self.assertEqual(called, [777])


if __name__ == "__main__":
    unittest.main()


