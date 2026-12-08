import json
import logging
import re
import sys
from datetime import datetime
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Set

import config
from config import BASE_DIR, get_data_path
from local_scanner import LocalCourseFolder, LocalLabWork, LocalScanner
from lks_schedule import LKSScheduleClient, ScheduleDiscipline
from moodle_parser import MoodleAssignment, MoodleCourse, MoodleParser
from smart_matcher import SmartMatcher

logger = logging.getLogger("diff_engine")
REPORT_CACHE_FILE = get_data_path("last_report.json")


class WorkStatus(str, Enum):
    GRADED = "GRADED"                          # Сдано и оценено
    SUBMITTED = "SUBMITTED"                    # Сдано (на проверке)
    DONE_NOT_SUBMITTED = "DONE_NOT_SUBMITTED"  # Сделано на ПК, но НЕ отправлено на сайт!
    NOT_DONE = "NOT_DONE"                      # Не сделано и не сдано
    LOCAL_ONLY = "LOCAL_ONLY"                  # Только на ПК (нет задания в Moodle)


@dataclass
class ComparedItem:
    course_name: str
    assignment_title: str
    status: WorkStatus
    status_label: str
    due_date: str
    grade: str
    moodle_url: str
    local_folder_name: Optional[str] = None
    local_folder_path: Optional[str] = None
    has_report: bool = False
    has_code: bool = False


@dataclass
class CourseReport:
    course_name: str
    course_id: int
    teachers: List[str]
    local_folder_matched: Optional[str]
    items: List[ComparedItem] = field(default_factory=list)
    total_assignments: int = 0
    submitted_count: int = 0
    done_not_submitted_count: int = 0
    not_done_count: int = 0
    current_points: float = 0.0
    max_points: float = 100.0
    grade_rows: List[Dict[str, str]] = field(default_factory=list)


@dataclass
class SystemReport:
    courses: List[CourseReport] = field(default_factory=list)
    total_courses: int = 0
    total_assignments: int = 0
    total_submitted: int = 0
    total_done_not_submitted: int = 0
    total_not_done: int = 0
    local_orphan_folders: List[str] = field(default_factory=list)


class DiffEngine:
    """Compares Moodle online data with local computer data and builds a full report."""

    def __init__(
        self,
        parser: Optional[MoodleParser] = None,
        scanner: Optional[LocalScanner] = None,
        matcher: Optional[SmartMatcher] = None,
        schedule_client: Optional[LKSScheduleClient] = None,
    ):
        self.parser = parser or MoodleParser()
        self.scanner = scanner or LocalScanner()
        self.matcher = matcher or SmartMatcher()
        self.schedule_client = schedule_client or LKSScheduleClient()

    @property
    def auth(self):
        """Прямой доступ к сессии аутентификации MoodleParser для обратной совместимости."""
        return self.parser.auth

    @property
    def moodle_parser(self):
        """Псевдоним для self.parser для обратной совместимости."""
        return self.parser

    def update_credentials(self, login: str, password: str, group: Optional[str] = None):
        """Централизованно обновляет учетные данные в Moodle и LKS клиентах."""
        self.parser.auth.update_credentials(login, password)
        if hasattr(self.schedule_client, "update_credentials"):
            self.schedule_client.update_credentials(login, password, group)

    def is_course_in_schedule(self, course: MoodleCourse, disciplines: List[ScheduleDiscipline]) -> bool:
        """Проверяет, входит ли курс Moodle в реальное расписание текущего семестра студента.

        Динамически адаптируется под группу студента (1-4 курс).
        """
        if not disciplines:
            return True

        c_name_lower = course.name.lower().strip()
        c_short_lower = course.short_name.lower().strip()

        # 1. Динамический анализ группы студента (например, ИУК5-31Б -> семестр 3, номер 1)
        raw_group = getattr(self.schedule_client, "group", "")
        if not isinstance(raw_group, str) or not raw_group:
            cfg_group = getattr(config, "STUDENT_GROUP", "")
            raw_group = cfg_group if isinstance(cfg_group, str) else ""
        user_group = str(raw_group).strip()
        group_match = re.search(r'(\d)(\d)\s*[а-я]?', user_group.lower()) if user_group else None
        current_sem_digit = int(group_match.group(1)) if group_match else 3

        # Отсекаем курсы с явным указанием более ранних семестров этой же кафедры
        # Например, если студент на 3 семестре (31Б), отсекаем 11Б, 12Б, 21Б, 22Б
        past_sems = [str(s) for s in range(1, current_sem_digit)]
        if past_sems:
            past_pattern = r'\b(?:иук\s*\d\s*[-–]?)?(?:' + "|".join(f"{s}[1-9]" for s in past_sems) + r')\s*[ба-я]?\b'
            if re.search(past_pattern, c_name_lower):
                curr_pattern = r'\b(?:иук\s*\d\s*[-–]?)?' + f"{current_sem_digit}[1-9]" + r'\s*[ба-я]?\b'
                if not re.search(curr_pattern, c_name_lower):
                    return False

        # 2. Исключаем архивные учебные годы старше текущего учебного цикла:
        current_year = datetime.now().year
        past_years = [str(y) for y in range(2020, current_year - 1)]
        if any(f"({y})" in c_name_lower or f" {y}" in c_name_lower for y in past_years):
            if not re.search(r'20\d\d\s*[-–/]\s*(?:20)?\d\d', c_name_lower):
                return False

        # 3. Проверка на семестровые метки
        is_explicit_current_group = False
        if user_group:
            is_explicit_current_group = user_group.lower() in c_name_lower
        if group_match and not is_explicit_current_group:
            sem_grp = f"{group_match.group(1)}{group_match.group(2)}"
            is_explicit_current_group = bool(re.search(r'\b' + sem_grp + r'\s*[ба-я]?\b', c_name_lower))

        is_autumn_sem = (current_sem_digit % 2 != 0)
        if is_autumn_sem and "весенний семестр" in c_name_lower and not is_explicit_current_group:
            return False
        if not is_autumn_sem and "осенний семестр" in c_name_lower and not is_explicit_current_group:
            return False

        # 4. Проверка на соответствие дисциплинам из LKS расписания:
        for d in disciplines:
            d_name_lower = d.full_name.lower().strip()
            d_abbr_lower = d.abbr.lower().strip() if d.abbr else ""

            if d_name_lower == c_short_lower or d_name_lower == c_name_lower:
                return True

            if d_name_lower in c_name_lower or d_name_lower in c_short_lower:
                return True

            if d_abbr_lower and len(d_abbr_lower) >= 2:
                if re.search(r'\b' + re.escape(d_abbr_lower) + r'\b', c_name_lower) or re.search(r'\b' + re.escape(d_abbr_lower) + r'\b', c_short_lower):
                    return True

            d_words = [w for w in re.findall(r'[а-яa-z0-9]+', d_name_lower) if len(w) > 3 and w not in ["основы", "систем", "прикладного"]]
            if d_words:
                c_words = set(re.findall(r'[а-яa-z0-9]+', c_name_lower))
                matched_cnt = sum(1 for w in d_words if w in c_words)
                if matched_cnt / len(d_words) >= 0.6:
                    return True

        return False

    def generate_report(self, filter_by_schedule: bool = True) -> SystemReport:
        import concurrent.futures

        def _fetch_lks():
            if not filter_by_schedule:
                return []
            try:
                return self.schedule_client.get_schedule_disciplines()
            except Exception as e:
                logger.warning("Не удалось получить расписание LKS, показываем все курсы: %s", e)
                return []

        def _fetch_moodle_courses():
            try:
                return self.parser.get_courses()
            except Exception as e:
                logger.warning("Сетевая ошибка при получении курсов Moodle: %s", e)
                return []

        def _scan_local_disk():
            try:
                return self.scanner.scan()
            except Exception as e:
                logger.warning("Ошибка сканирования локального диска: %s", e)
                return {}

        # 1. Параллельный запуск 3 независимых I/O задач: LKS, курсы Moodle и локальный сканер диска
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as io_pool:
            fut_lks = io_pool.submit(_fetch_lks)
            fut_courses = io_pool.submit(_fetch_moodle_courses)
            fut_local = io_pool.submit(_scan_local_disk)

            schedule_disciplines = fut_lks.result()
            moodle_courses = fut_courses.result()
            local_folders = fut_local.result()

        # Защита от сбоев (VPN, обрыв связи, таймаут):
        if not moodle_courses:
            logger.warning("Moodle вернул 0 курсов (сбой сети/VPN/сессии). Переключаемся на сохраненный локальный отчет.")
            cached = self.load_report_cache()
            if cached and cached.courses:
                return cached

        # 2. Фильтрация по реальному расписанию (только актуальные предметы)
        if filter_by_schedule and schedule_disciplines:
            filtered_courses = [
                c for c in moodle_courses
                if self.is_course_in_schedule(c, schedule_disciplines)
            ]
            logger.info("Отфильтровано по расписанию: %d курсов из %d", len(filtered_courses), len(moodle_courses))
            if filtered_courses:
                moodle_courses = filtered_courses
            else:
                logger.warning("Фильтр расписания не оставил курсов. Оставляем курсы Moodle без фильтра.")

        matched_local_keys = set()
        report = SystemReport()

        # 3. Параллельный сбор всех заданий по отобранным курсам
        course_assigns_map = self.parser.get_multiple_courses_assignments(moodle_courses)

        for course in moodle_courses:
            assigns = course_assigns_map.get(course.id, [])
            if not assigns:
                continue

            local_folder = self.matcher.match_course(course, local_folders)
            matched_folder_name = local_folder.folder_name if local_folder else None

            if local_folder:
                matched_local_keys.add(local_folder.folder_name.lower())

            course_rep = CourseReport(
                course_name=course.short_name,
                course_id=course.id,
                teachers=course.teachers,
                local_folder_matched=matched_folder_name,
            )

            local_works = local_folder.works if local_folder else []
            course_points_sum = 0.0

            for a in assigns:
                course_rep.total_assignments += 1
                matched_work = self.matcher.match_assignment(a, local_works) if local_works else None

                # Подсчет баллов БРС из оценок заданий
                if a.grade and a.grade != "-":
                    gm = re.search(r"(\d+(?:[.,]\d+)?)", str(a.grade))
                    if gm:
                        try:
                            course_points_sum += float(gm.group(1).replace(",", "."))
                        except ValueError:
                            pass

                # Вычисление статуса
                if a.is_graded:
                    status = WorkStatus.GRADED
                    label = f"Оценено ({a.grade})"
                    course_rep.submitted_count += 1
                elif a.is_submitted:
                    status = WorkStatus.SUBMITTED
                    label = "Сдано (на проверке)"
                    course_rep.submitted_count += 1
                elif matched_work and matched_work.is_done:
                    status = WorkStatus.DONE_NOT_SUBMITTED
                    label = "Готово на ПК (НЕ СДАНО!)"
                    course_rep.done_not_submitted_count += 1
                else:
                    status = WorkStatus.NOT_DONE
                    label = "Не сделано"
                    course_rep.not_done_count += 1

                item = ComparedItem(
                    course_name=course.short_name,
                    assignment_title=a.title,
                    status=status,
                    status_label=label,
                    due_date=a.due_date_str,
                    grade=a.grade,
                    moodle_url=a.url,
                    local_folder_name=matched_work.folder_name if matched_work else None,
                    local_folder_path=matched_work.folder_path if matched_work else None,
                    has_report=matched_work.has_report if matched_work else False,
                    has_code=matched_work.has_code if matched_work else False,
                )
                course_rep.items.append(item)

            course_rep.current_points = round(course_points_sum, 2)
            report.courses.append(course_rep)
            report.total_assignments += course_rep.total_assignments
            report.total_submitted += course_rep.submitted_count
            report.total_done_not_submitted += course_rep.done_not_submitted_count
            report.total_not_done += course_rep.not_done_count

        report.total_courses = len(report.courses)

        # Выявляем папки на диске, для которых нет активного курса
        for key, folder in local_folders.items():
            if key not in matched_local_keys:
                report.local_orphan_folders.append(folder.folder_name)

        # Сохраняем свежий отчет в локальный кеш только если есть найденные курсы
        if report.courses:
            self.save_report_cache(report)
        else:
            logger.warning("Сгенерированный отчет пуст — блокируем сохранение пустого кеша.")
            cached = self.load_report_cache()
            if cached and cached.courses:
                return cached

        return report

    def save_report_cache(self, report: SystemReport):
        """Сохраняет отчет в локальный JSON-кеш для мгновенной загрузки при старте приложения."""
        if not report:
            return
        if report.total_courses == 0 and REPORT_CACHE_FILE.exists():
            try:
                cached = self.load_report_cache()
                if cached and cached.total_courses > 0:
                    logger.warning("Отклонена попытка перезаписать валидный кеш отчета пустыми данными!")
                    return
            except Exception:
                pass
        try:
            data = {
                "total_courses": report.total_courses,
                "total_assignments": report.total_assignments,
                "total_submitted": report.total_submitted,
                "total_done_not_submitted": report.total_done_not_submitted,
                "total_not_done": report.total_not_done,
                "local_orphan_folders": report.local_orphan_folders,
                "courses": [
                    {
                        "course_name": c.course_name,
                        "course_id": c.course_id,
                        "teachers": c.teachers,
                        "local_folder_matched": c.local_folder_matched,
                        "total_assignments": c.total_assignments,
                        "submitted_count": c.submitted_count,
                        "done_not_submitted_count": c.done_not_submitted_count,
                        "not_done_count": c.not_done_count,
                        "current_points": c.current_points,
                        "max_points": c.max_points,
                        "grade_rows": c.grade_rows,
                        "items": [
                            {
                                "course_name": it.course_name,
                                "assignment_title": it.assignment_title,
                                "status": it.status.value,
                                "status_label": it.status_label,
                                "due_date": it.due_date,
                                "grade": it.grade,
                                "moodle_url": it.moodle_url,
                                "local_folder_name": it.local_folder_name,
                                "local_folder_path": it.local_folder_path,
                                "has_report": it.has_report,
                                "has_code": it.has_code,
                            }
                            for it in c.items
                        ]
                    }
                    for c in report.courses
                ]
            }
            if sys.platform == "win32" and REPORT_CACHE_FILE.exists():
                try:
                    import ctypes
                    ctypes.windll.kernel32.SetFileAttributesW(str(REPORT_CACHE_FILE), 0x80)
                except Exception:
                    pass
            with open(REPORT_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            if sys.platform == "win32":
                try:
                    import ctypes
                    ctypes.windll.kernel32.SetFileAttributesW(str(REPORT_CACHE_FILE), 0x02)
                except Exception:
                    pass
            logger.info("Отчет сохранен в локальный кеш: %s", REPORT_CACHE_FILE)
        except Exception as e:
            logger.warning("Не удалось сохранить кеш отчета: %s", e)

    def load_report_cache(self) -> Optional[SystemReport]:
        """Загружает отчет из локального кеша (работает офлайн или для быстрого старта)."""
        if not REPORT_CACHE_FILE.exists():
            return None
        try:
            with open(REPORT_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)

            courses = []
            for cd in data.get("courses", []):
                items = []
                for it in cd.get("items", []):
                    items.append(
                        ComparedItem(
                            course_name=it["course_name"],
                            assignment_title=it["assignment_title"],
                            status=WorkStatus(it["status"]),
                            status_label=it["status_label"],
                            due_date=it.get("due_date", "-"),
                            grade=it.get("grade", "-"),
                            moodle_url=it.get("moodle_url", ""),
                            local_folder_name=it.get("local_folder_name"),
                            local_folder_path=it.get("local_folder_path"),
                            has_report=it.get("has_report", False),
                            has_code=it.get("has_code", False),
                        )
                    )
                courses.append(
                    CourseReport(
                        course_name=cd["course_name"],
                        course_id=cd["course_id"],
                        teachers=cd.get("teachers", []),
                        local_folder_matched=cd.get("local_folder_matched"),
                        items=items,
                        total_assignments=cd.get("total_assignments", len(items)),
                        submitted_count=cd.get("submitted_count", 0),
                        done_not_submitted_count=cd.get("done_not_submitted_count", 0),
                        not_done_count=cd.get("not_done_count", 0),
                        current_points=float(cd.get("current_points", 0.0)),
                        max_points=float(cd.get("max_points", 100.0)),
                        grade_rows=cd.get("grade_rows", []),
                    )
                )

            return SystemReport(
                courses=courses,
                total_courses=data.get("total_courses", len(courses)),
                total_assignments=data.get("total_assignments", 0),
                total_submitted=data.get("total_submitted", 0),
                total_done_not_submitted=data.get("total_done_not_submitted", 0),
                total_not_done=data.get("total_not_done", 0),
                local_orphan_folders=data.get("local_orphan_folders", []),
            )
        except Exception as e:
            logger.warning("Ошибка чтения кеша отчета: %s", e)
            return None
