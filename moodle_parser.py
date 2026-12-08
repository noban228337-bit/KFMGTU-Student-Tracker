import logging
import os
from pathlib import Path
import re
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
import bs4
from bs4 import SoupStrainer

from bmstu_auth import BMSTUAuthSession
from config import MOODLE_BASE_URL

logger = logging.getLogger("moodle_parser")

_TABLE_STRAINER = SoupStrainer(
    ["table", "div"],
    class_=lambda c: c and any(k in c for k in ("generaltable", "course-content", "box", "intro", "feedback")),
)


@dataclass
class MoodleCourse:
    id: int
    name: str
    short_name: str
    url: str
    teachers: List[str] = field(default_factory=list)


@dataclass
class MoodleAssignment:
    id: int
    course_id: int
    course_name: str
    section: str
    title: str
    due_date_str: str
    submission_status: str  # raw text from moodle
    grade: str  # e.g. '-', '13,00', '4,00'
    url: str
    is_submitted: bool = False
    is_graded: bool = False


@dataclass
class MoodleMaterial:
    title: str
    url: str
    section: str = ""
    file_type: str = "resource"  # 'resource', 'folder_file', 'pluginfile'


@dataclass
class GradeRow:
    item_name: str
    grade_value: str
    grade_range: str
    feedback: str = ""
    is_total: bool = False

    @property
    def grade_raw(self) -> str:
        return self.grade_value

    @property
    def range_raw(self) -> str:
        return self.grade_range


@dataclass
class CourseGradebook:
    course_id: int
    total_score: float = 0.0
    max_score: float = 100.0
    rows: List[GradeRow] = field(default_factory=list)

    @property
    def current_points(self) -> float:
        return self.total_score

    @property
    def max_points(self) -> float:
        return self.max_score


class MoodleParser:
    """Fetches and parses courses, assignments, deadlines, and grades from BMSTU Moodle."""

    def __init__(self, auth_session: Optional[BMSTUAuthSession] = None):
        self.auth = auth_session or BMSTUAuthSession()

    def ensure_auth(self):
        """Гарантирует, что сессия активна перед выполнением парсинга."""
        if not self.auth.verify_session():
            logger.info("Сессия не активна или устарела, выполняем авторизацию...")
            self.auth.login(force=True)

    def _normalize_course_name(self, raw_name: str) -> str:
        """Очищает название курса от номеров групп, годов и лишних знаков."""
        name = raw_name
        # Убираем годы: (2025-2026), 2026-27, 2025 и т.д.
        name = re.sub(r"\(?\b20\d\d\s*[-–/]?\s*(?:20)?\d\d\b\)?", "", name)
        name = re.sub(r"\b20\d\d\b", "", name)
        # Убираем группы вида ИУК5-11Б, 12Б, 13Б, ИУК5 -21Б и т.д.
        name = re.sub(r"ИУК\s*\d+[-–]\w+(?:,\s*\w+)*", "", name, flags=re.IGNORECASE)
        # Убираем семестры вида: (1 семестр), ( 2 семестр )
        name = re.sub(r"\(?\s*\d+\s+семестр\s*\)?", "", name, flags=re.IGNORECASE)
        # Убираем лишние знаки препинания и пробелы
        name = re.sub(r"[,\.]$", "", name.strip())
        name = re.sub(r"\s+", " ", name).strip(" ,.-–()")
        return name if name else raw_name

    def get_courses(self) -> List[MoodleCourse]:
        """Парсит список всех курсов пользователя с главной страницы или личного кабинета."""
        self.ensure_auth()
        resp = self.auth.get(MOODLE_BASE_URL)
        soup = bs4.BeautifulSoup(resp.text, "html.parser")

        courses: List[MoodleCourse] = []
        seen_ids = set()

        # Ищем карточки курсов class="coursebox"
        boxes = soup.find_all("div", class_="coursebox")

        # Если карточки не найдены, проверяем, не сбросилась ли сессия
        if not boxes:
            if not self.auth.verify_session():
                logger.warning("Сессия Moodle не активна при запросе курсов. Повторный вход...")
                if self.auth.login(force=True):
                    resp = self.auth.get(MOODLE_BASE_URL)
                    soup = bs4.BeautifulSoup(resp.text, "html.parser")
                    boxes = soup.find_all("div", class_="coursebox")

        for box in boxes:
            cn = box.find("h3", class_="coursename")
            a_tag = cn.find("a") if cn else None
            if not a_tag:
                continue

            href = a_tag.get("href", "")
            match = re.search(r"[?&]id=(\d+)", href)
            if not match:
                continue

            course_id = int(match.group(1))
            if course_id in seen_ids:
                continue
            seen_ids.add(course_id)

            full_name = a_tag.get_text(strip=True)
            short_name = self._normalize_course_name(full_name)

            # Извлечение преподавателей
            teachers: List[str] = []
            teachers_ul = box.find("ul", class_="teachers")
            if teachers_ul:
                for li in teachers_ul.find_all("li"):
                    t_text = li.get_text(strip=True)
                    t_text = re.sub(r"^Преподаватель:\s*", "", t_text)
                    if t_text:
                        teachers.append(t_text)
            else:
                for a_prof in box.find_all("a", href=lambda h: h and "/user/profile.php" in h):
                    t_text = a_prof.get_text(strip=True)
                    if t_text and t_text not in teachers:
                        teachers.append(t_text)

            courses.append(
                MoodleCourse(
                    id=course_id,
                    name=full_name,
                    short_name=short_name,
                    url=urllib.parse.urljoin(MOODLE_BASE_URL, href),
                    teachers=teachers,
                )
            )

        # Резервный поиск, если карточки class="coursebox" не использовались в теме
        if not courses:
            for a_tag in soup.find_all("a", href=re.compile(r"/course/view\.php\?id=\d+")):
                href = a_tag.get("href", "")
                m = re.search(r"[?&]id=(\d+)", href)
                if not m:
                    continue
                cid = int(m.group(1))
                if cid in seen_ids:
                    continue
                cname = a_tag.get_text(strip=True)
                if not cname or len(cname) < 3:
                    continue
                seen_ids.add(cid)
                short_name = self._normalize_course_name(cname)
                courses.append(
                    MoodleCourse(
                        id=cid,
                        name=cname,
                        short_name=short_name,
                        url=urllib.parse.urljoin(MOODLE_BASE_URL, href),
                        teachers=[],
                    )
                )

        logger.info("Найдено курсов Moodle: %d", len(courses))
        return courses

    def get_course_assignments(self, course: MoodleCourse) -> List[MoodleAssignment]:
        """Парсит все задания курса со страницы mod/assign/index.php?id=<course_id>

        с резервным поиском на главной странице курса course/view.php.
        """
        url = urllib.parse.urljoin(MOODLE_BASE_URL, f"mod/assign/index.php?id={course.id}")
        resp = self.auth.get(url)
        soup = bs4.BeautifulSoup(resp.text, "html.parser", parse_only=_TABLE_STRAINER)

        assignments: List[MoodleAssignment] = []
        table = soup.find("table", class_="generaltable")
        if table:
            rows = table.find_all("tr")
            current_section = ""

            for row in rows[1:]:  # пропускаем заголовок
                cells = row.find_all(["td", "th"])
                if not cells:
                    continue

                if len(cells) >= 5:
                    sec_text = cells[0].get_text(strip=True)
                    if sec_text:
                        current_section = sec_text
                    assign_cell = cells[1]
                    due_cell = cells[2]
                    status_cell = cells[3]
                    grade_cell = cells[4]
                elif len(cells) == 4:
                    assign_cell = cells[0]
                    due_cell = cells[1]
                    status_cell = cells[2]
                    grade_cell = cells[3]
                else:
                    continue

                a_tag = assign_cell.find("a")
                if not a_tag:
                    continue

                title = a_tag.get_text(strip=True)
                href = a_tag.get("href", "")
                match = re.search(r"[?&]id=(\d+)", href)
                assign_id = int(match.group(1)) if match else 0

                due_date_str = due_cell.get_text(strip=True)
                status_str = status_cell.get_text(strip=True)
                grade_str = grade_cell.get_text(strip=True)

                s_lower = status_str.lower()
                if any(neg in s_lower for neg in ["не представлен", "нет ответа", "не сдано", "черновик"]):
                    is_submitted = False
                elif any(pos in s_lower for pos in ["отправлено", "сдано", "ответ представлен", "оценено"]):
                    is_submitted = True
                else:
                    is_submitted = False

                is_graded = grade_str != "-" and bool(grade_str)

                assignments.append(
                    MoodleAssignment(
                        id=assign_id,
                        course_id=course.id,
                        course_name=course.short_name,
                        section=current_section,
                        title=title,
                        due_date_str=due_date_str,
                        submission_status=status_str,
                        grade=grade_str,
                        url=urllib.parse.urljoin(MOODLE_BASE_URL, href),
                        is_submitted=is_submitted,
                        is_graded=is_graded,
                    )
                )

        # Резервный поиск: если через index.php не найдено ни одного задания,
        # проверяем саму страницу курса course/view.php?id=<course_id>
        if not assignments:
            course_view_url = urllib.parse.urljoin(MOODLE_BASE_URL, f"course/view.php?id={course.id}")
            resp_cv = self.auth.get(course_view_url)
            soup_cv = bs4.BeautifulSoup(resp_cv.text, "html.parser")
            seen_assign_ids = set()

            for a_tag in soup_cv.find_all("a", href=lambda h: h and "/mod/assign/view.php?id=" in h):
                href = a_tag.get("href", "")
                m = re.search(r"[?&]id=(\d+)", href)
                if not m:
                    continue
                aid = int(m.group(1))
                if aid in seen_assign_ids:
                    continue
                seen_assign_ids.add(aid)

                title = a_tag.get_text(strip=True)
                if not title or len(title) < 2:
                    continue

                assignments.append(
                    MoodleAssignment(
                        id=aid,
                        course_id=course.id,
                        course_name=course.short_name,
                        section="",
                        title=title,
                        due_date_str="-",
                        submission_status="Нет ответа на задание",
                        grade="-",
                        url=urllib.parse.urljoin(MOODLE_BASE_URL, href),
                        is_submitted=False,
                        is_graded=False,
                    )
                )

        return assignments

    def get_multiple_courses_assignments(self, courses: List[MoodleCourse], max_workers: int = 6) -> Dict[int, List[MoodleAssignment]]:
        """Параллельно собирает задания для списка курсов через ThreadPoolExecutor."""
        import concurrent.futures
        results: Dict[int, List[MoodleAssignment]] = {}
        if not courses:
            return results

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(courses))) as executor:
            future_to_course = {executor.submit(self.get_course_assignments, c): c for c in courses}
            for future in concurrent.futures.as_completed(future_to_course):
                c = future_to_course[future]
                try:
                    results[c.id] = future.result()
                except Exception as e:
                    logger.error("Ошибка при параллельном парсинге заданий курса %s: %s", c.short_name, e)
                    results[c.id] = []
        return results

    def get_all_data(self, filter_active: bool = True) -> Dict[str, Any]:
        """Собирает полные данные по всем курсам и заданиям."""
        courses = self.get_courses()
        all_assignments: List[MoodleAssignment] = []
        course_map = {}

        for c in courses:
            assigns = self.get_course_assignments(c)
            # Если в курсе есть задания, добавляем
            if assigns or not filter_active:
                all_assignments.extend(assigns)
                course_map[c.id] = {
                    "course": asdict(c),
                    "assignments": [asdict(a) for a in assigns],
                }

        logger.info(
            "Сбор завершен: %d активных курсов с заданиями, всего заданий: %d",
            len(course_map),
            len(all_assignments),
        )
        return {
            "courses": [asdict(c) for c in courses],
            "course_map": course_map,
            "assignments": [asdict(a) for a in all_assignments],
        }

    def get_assignment_instructions_and_files(self, assignment_url: str) -> Dict[str, Any]:
        """Парсит подробную страницу задания Moodle: извлекает описание, тему, цель,

        задачи, комментарии преподавателя, а также ссылки на методические указания.
        """
        try:
            self.ensure_auth()
            resp = self.auth.get(assignment_url)
            soup = bs4.BeautifulSoup(resp.text, "html.parser")

            intro_box = (
                soup.find("div", id="intro")
                or soup.find("div", class_="intro")
                or soup.find("div", class_="box py-3 generalbox")
            )
            intro_text = intro_box.get_text(separator="\n", strip=True) if intro_box else ""

            # Извлечение темы, цели и задач через регулярные выражения
            theme = ""
            objective = ""
            tasks = ""

            theme_m = re.search(r"Тема:\s*(.+?)(?:\n|Цель|$)", intro_text, re.IGNORECASE)
            if theme_m:
                theme = theme_m.group(1).strip()

            obj_m = re.search(
                r"Цель(?:ю)?(?:\s+работы|\s+выполнения)?(?:\s+является)?[:\s]*(.+?)(?:\n\s*Задач|\n\s*Отчет|$)",
                intro_text,
                re.IGNORECASE | re.DOTALL,
            )
            if obj_m:
                objective = obj_m.group(1).strip()

            tasks_m = re.search(
                r"Задачи(?:\s+выполнения|\s+работы)?[:\s]*(.+?)(?:\n\s*Отчет|\n\s*Требован|$)",
                intro_text,
                re.IGNORECASE | re.DOTALL,
            )
            if tasks_m:
                tasks = tasks_m.group(1).strip()

            # Извлечение статуса сдачи, оценки и комментария преподавателя (Feedback)
            teacher_feedback = ""
            submission_status = ""
            grading_status = ""
            grade_val = ""
            graded_by = ""
            graded_date = ""
            feedback_files: List[Dict[str, str]] = []

            for tr in soup.find_all("tr"):
                cells = tr.find_all(["th", "td"])
                if len(cells) >= 2:
                    header_txt = cells[0].get_text(" ", strip=True).lower()
                    val_txt = cells[1].get_text(separator="\n", strip=True)
                    if any(k in header_txt for k in ("статус ответа", "submission status")):
                        submission_status = val_txt
                    elif any(k in header_txt for k in ("статус оценивания", "grading status")):
                        grading_status = val_txt
                    elif header_txt in ("оценка", "grade"):
                        grade_val = val_txt
                    elif any(k in header_txt for k in ("комментар", "отзыв", "comment", "feedback")):
                        if val_txt and "комментарии" not in val_txt.lower()[:15]:
                            teacher_feedback = val_txt
                    elif any(k in header_txt for k in ("оценено", "дата оценивания", "graded on")):
                        graded_date = val_txt
                    elif any(k in header_txt for k in ("оценил", "проверяющ", "graded by")):
                        graded_by = val_txt

            feedback_box = soup.find("div", class_="feedback")
            if feedback_box:
                if not teacher_feedback:
                    comment_cell = (
                        feedback_box.find("div", class_=lambda c: c and ("submissionfeedback" in c or "felement" in c))
                        or feedback_box.find("div", class_="box")
                    )
                    if comment_cell:
                        teacher_feedback = comment_cell.get_text(separator="\n", strip=True)

                for fa in feedback_box.find_all("a", href=True):
                    f_href = fa["href"]
                    if "pluginfile.php" in f_href.lower():
                        feedback_files.append({
                            "name": fa.get_text(strip=True) or "Файл отзыва",
                            "url": urllib.parse.urljoin(MOODLE_BASE_URL, f_href),
                        })

            # Поиск прикрепленных файлов (методички, бланки, шаблоны)
            attachments = []
            for a in soup.find_all("a"):
                href = a.get("href", "")
                text = a.get_text(strip=True)
                if not href or not text:
                    continue
                lower_href = href.lower()
                is_doc = any(
                    ext in lower_href
                    for ext in [".docx", ".doc", ".pdf", ".zip", ".rar", "forcedownload=1"]
                )
                if is_doc and (
                    "pluginfile.php" in lower_href
                    or "/introattachment/" in lower_href
                    or "forcedownload" in lower_href
                ):
                    full_url = urllib.parse.urljoin(MOODLE_BASE_URL, href)
                    attachments.append({
                        "name": text,
                        "url": full_url,
                        "is_docx": ".docx" in lower_href or ".docx" in text.lower(),
                        "is_doc": ".doc" in lower_href or ".doc" in text.lower(),
                        "is_pdf": ".pdf" in lower_href or ".pdf" in text.lower(),
                    })

            return {
                "intro_text": intro_text,
                "theme": theme,
                "objective": objective,
                "tasks": tasks,
                "attachments": attachments,
                "submission_status": submission_status,
                "grading_status": grading_status,
                "grade": grade_val,
                "teacher_feedback": teacher_feedback,
                "feedback_comment": teacher_feedback,
                "graded_by": graded_by,
                "graded_date": graded_date,
                "feedback_files": feedback_files,
            }
        except Exception as e:
            logger.warning("Ошибка при получении инструкций задания %s: %s", assignment_url, e)
            return {
                "intro_text": "",
                "theme": "",
                "objective": "",
                "tasks": "",
                "attachments": [],
                "submission_status": "",
                "grading_status": "",
                "grade": "",
                "teacher_feedback": "",
                "feedback_comment": "",
                "graded_by": "",
                "graded_date": "",
                "feedback_files": [],
            }

    def download_attachment(self, attachment_url: str, target_path: Path) -> bool:
        """Скачивает прикрепленный методический файл преподавателя на локальный диск."""
        try:
            resp = self.auth.get(attachment_url, stream=True)
            if resp.status_code == 200:
                p = Path(target_path)
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)
                logger.info("Файл успешно скачан: %s (%d байт)", p, p.stat().st_size)
                return True
            return False
        except Exception as e:
            logger.error("Ошибка скачивания файла %s: %s", attachment_url, e)
            return False

    def get_course_materials(self, course_id: int) -> List[Dict[str, str]]:
        """Извлекает все методички, лекции и файлы со страницы курса и вложенных папок Moodle."""
        self.ensure_auth()
        url = urllib.parse.urljoin(MOODLE_BASE_URL, f"course/view.php?id={course_id}")
        resp = self.auth.get(url)
        soup = bs4.BeautifulSoup(resp.text, "html.parser")

        materials: List[Dict[str, str]] = []
        seen_urls = set()

        for a_tag in soup.find_all("a", href=True):
            href = a_tag["href"]
            raw_title = a_tag.get_text(" ", strip=True)
            for hidden in a_tag.find_all("span", class_="accesshide"):
                h_txt = hidden.get_text(strip=True)
                if raw_title.endswith(h_txt):
                    raw_title = raw_title[:-len(h_txt)].strip()

            full_url = urllib.parse.urljoin(MOODLE_BASE_URL, href)
            lower_url = full_url.lower()

            if "/mod/resource/view.php?id=" in lower_url:
                dl_url = full_url + ("&redirect=1" if "?" in full_url else "?redirect=1")
                if dl_url not in seen_urls:
                    seen_urls.add(dl_url)
                    materials.append({"title": raw_title or "Материал курса", "url": dl_url})

            elif "/pluginfile.php/" in lower_url and any(
                ext in lower_url for ext in (".pdf", ".docx", ".doc", ".pptx", ".zip", ".rar")
            ):
                if full_url not in seen_urls:
                    seen_urls.add(full_url)
                    materials.append({"title": raw_title or "Файл курса", "url": full_url})

            elif "/mod/folder/view.php?id=" in lower_url and full_url not in seen_urls:
                seen_urls.add(full_url)
                try:
                    f_resp = self.auth.get(full_url)
                    f_soup = bs4.BeautifulSoup(f_resp.text, "html.parser")
                    for fa in f_soup.find_all("a", href=lambda h: h and "pluginfile.php" in h):
                        f_url = urllib.parse.urljoin(MOODLE_BASE_URL, fa["href"])
                        f_name = fa.get_text(strip=True) or "Файл"
                        if f_url not in seen_urls:
                            seen_urls.add(f_url)
                            materials.append({"title": f_name, "url": f_url})
                except Exception as e:
                    logger.warning("Не удалось прочитать папку курса %s: %s", full_url, e)

        return materials

    def sync_course_materials(self, course_id: int, course_folder: Path, progress_callback=None) -> Dict[str, Any]:
        """Скачивает все методички курса в подпапку 'Материалы и методички'."""
        materials = self.get_course_materials(course_id)
        target_dir = Path(course_folder) / "Материалы и методички"
        target_dir.mkdir(parents=True, exist_ok=True)

        stats = {
            "total": len(materials),
            "total_found": len(materials),
            "downloaded": 0,
            "skipped": 0,
            "errors": 0,
            "target_dir": str(target_dir),
        }
        for idx, mat in enumerate(materials, 1):
            if progress_callback:
                progress_callback(idx, len(materials), mat["title"])
            try:
                resp = self.auth.get(mat["url"], stream=True)
                if resp.status_code != 200:
                    stats["errors"] += 1
                    continue

                final_url_path = urllib.parse.unquote(urllib.parse.urlparse(getattr(resp, "url", mat["url"])).path)
                url_filename = os.path.basename(final_url_path)
                _, ext = os.path.splitext(url_filename)

                cd_header = resp.headers.get("Content-Disposition", "") if hasattr(resp, "headers") else ""
                if cd_header and not ext:
                    m_cd = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', cd_header, re.IGNORECASE)
                    if m_cd:
                        _, ext = os.path.splitext(urllib.parse.unquote(m_cd.group(1)))

                if not ext and hasattr(resp, "headers"):
                    ct = resp.headers.get("Content-Type", "").lower()
                    if "pdf" in ct:
                        ext = ".pdf"
                    elif "wordprocessingml" in ct:
                        ext = ".docx"
                    elif "msword" in ct:
                        ext = ".doc"
                    elif "presentationml" in ct:
                        ext = ".pptx"
                    elif "zip" in ct:
                        ext = ".zip"

                safe_title = re.sub(r'[<>:"/\\|?*]', "_", mat["title"]).strip(" .")
                if not safe_title:
                    safe_title = f"Материал_{idx}"
                if ext and not safe_title.lower().endswith(ext.lower()):
                    safe_title += ext

                dest_path = target_dir / safe_title
                if dest_path.exists() and dest_path.stat().st_size > 0:
                    stats["skipped"] += 1
                    if hasattr(resp, "close"):
                        resp.close()
                    continue

                with open(dest_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=16384):
                        if chunk:
                            f.write(chunk)
                stats["downloaded"] += 1
            except Exception as e:
                logger.warning("Ошибка скачивания методички %s: %s", mat["title"], e)
                stats["errors"] += 1

        return stats

    def get_course_gradebook(self, course_id: int, course_name: str = "") -> CourseGradebook:
        """Парсит полную ведомость БРС и оценок по курсу (grade/report/user/index.php?id=<course_id>)."""
        gradebook = CourseGradebook(course_id=course_id)
        try:
            self.ensure_auth()
            url = urllib.parse.urljoin(MOODLE_BASE_URL, f"grade/report/user/index.php?id={course_id}")
            resp = self.auth.get(url)
            soup = bs4.BeautifulSoup(resp.text, "html.parser")

            table = soup.find("table", class_=lambda c: c and ("user-grade" in c or "generaltable" in c))
            if not table:
                return gradebook

            sum_points = 0.0
            explicit_course_total: Optional[float] = None

            for tr in table.find_all("tr"):
                cells = tr.find_all(["th", "td"])
                if len(cells) < 2:
                    continue

                item_name = cells[0].get_text(" ", strip=True)
                if not item_name or item_name.lower() in ("элемент оценивания", "название", "grade item"):
                    continue

                # Ищем ячейки оценки, диапазона и отзыва
                grade_cell = tr.find(class_=lambda c: c and "column-grade" in c)
                range_cell = tr.find(class_=lambda c: c and "column-range" in c)
                feedback_cell = tr.find(class_=lambda c: c and "column-feedback" in c)

                if grade_cell is None and len(cells) >= 2:
                    grade_cell = cells[1]
                if range_cell is None and len(cells) >= 3:
                    range_cell = cells[2]
                if feedback_cell is None and len(cells) >= 4:
                    feedback_cell = cells[-1]

                grade_val = grade_cell.get_text(" ", strip=True) if grade_cell else "-"
                range_val = range_cell.get_text(" ", strip=True) if range_cell else "0–100"
                feedback_val = feedback_cell.get_text(" ", strip=True) if feedback_cell else ""
                lower_item = item_name.lower()
                is_total_row = any(k in lower_item for k in ("итоговая оценка за курс", "итого за курс", "course total", "итого"))

                gradebook.rows.append(
                    GradeRow(
                        item_name=item_name,
                        grade_value=grade_val,
                        grade_range=range_val,
                        feedback=feedback_val,
                        is_total=is_total_row,
                    )
                )

                # Парсим числовой балл
                num_m = re.search(r"(\d+(?:[.,]\d+)?)", grade_val)
                if num_m:
                    val = float(num_m.group(1).replace(",", "."))
                    if any(k in lower_item for k in ("итоговая оценка за курс", "итого за курс", "course total")):
                        explicit_course_total = val
                        rm = re.search(r"(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)", range_val)
                        if rm:
                            gradebook.max_score = float(rm.group(2).replace(",", "."))
                    elif not any(k in lower_item for k in ("итого", "категория", "total")):
                        sum_points += val

            gradebook.total_score = explicit_course_total if explicit_course_total is not None else round(sum_points, 2)
        except Exception as e:
            logger.warning("Не удалось получить ведомость БРС для курса %d: %s", course_id, e)

        return gradebook


if __name__ == "__main__":
    parser = MoodleParser()
    courses = parser.get_courses()
    print(f"Найдено {len(courses)} курсов.")
    for c in courses[:5]:
        print(f"[{c.id}] {c.short_name} (Преподаватели: {', '.join(c.teachers)})")
        assigns = parser.get_course_assignments(c)
        print(f"  Заданий: {len(assigns)}")
        for a in assigns[:3]:
            print(f"   • {a.title} | Срок: {a.due_date_str} | Статус: {a.submission_status} | Оценка: {a.grade}")
