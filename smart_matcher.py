import functools
import json
import logging
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from config import ALIASES_FILE
from local_scanner import LocalCourseFolder, LocalLabWork
from moodle_parser import MoodleAssignment, MoodleCourse

logger = logging.getLogger("smart_matcher")

_CYR_TO_LAT_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"
}


@functools.lru_cache(maxsize=1024)
def _transliterate(text: str) -> str:
    """Транслитерация кириллицы в латиницу для гибкого сопоставления папок."""
    return "".join(_CYR_TO_LAT_MAP.get(c, c) for c in text.lower())


@functools.lru_cache(maxsize=512)
def _extract_words(text: str) -> Tuple[str, ...]:
    """Кэшированное извлечение слов для ускорения сопоставления курсов."""
    return tuple(re.findall(r"\b[а-яa-z0-9]+\b", text.lower()))


# Встроенная база синонимов и сленга предметов
DEFAULT_COURSE_ALIASES = {
    "объектно-ориентированное программирование": [
        "ооп", "oop", "объектное", "c#", "csharp", "шарпы", "дерюгина"
    ],
    "системное программирование": [
        "сп", "sp", "sysprog", "системка", "системное", "ситстемное", "спо", "системное по", "системное программное обеспечение", "ассемблер", "asm", "амеличева", "красавин"
    ],
    "системное программное обеспечение": [
        "сп", "спо", "spo", "sysprog", "системка", "системное", "ситстемное", "ассемблер", "asm", "амеличева", "красавин"
    ],
    "основы электроники": [
        "оэ", "oe", "электроника", "основыэлект", "основы элект", "основы_элект", "основыэлектроники", "электрон", "схемы", "схемотехника", "полпудников", "чухраев"
    ],
    "теоретическая информатика": [
        "ти", "ti", "инфа", "теоринф", "теоретическая", "лавренков"
    ],
    "основы программирования": [
        "оп", "op", "прога", "основы", "антипова", "кондратьева", "си"
    ],
    "программирование на основе классов и шаблонов": [
        "покиш", "pokish", "шаблоны", "классы", "c++"
    ],
    "физика": [
        "физ", "phys", "physics"
    ],
    "философия": [
        "филос", "философ", "philo", "philosophy"
    ],
    "инженерная графика": [
        "инжграф", "черчение", "графика", "начерталка"
    ],
    "история россии": [
        "история", "ист"
    ],
    "интегралы и диф. уравнения": [
        "диффуры", "интегралы", "дифуры"
    ],
    "аналитическая геометрия и линейная алгебра": [
        "ангем", "линал", "агила"
    ],
    "математический анализ": [
        "матан"
    ],
    "иностранный язык": [
        "английский", "инглиш", "eng", "english", "иняз"
    ],
    "дискретная математика": [
        "дм", "dm", "дискретка", "дискрет", "дискретная", "никитенко", "семененко", "гагарин"
    ],
    "использование интерфейсов прикладного программирования операционных систем": [
        "ииппос", "iippos", "иппос", "ippos", "иипос", "вин апи", "winapi", "апи", "api", "интерфейсы", "антипова"
    ],
    "тестирование систем обработки информации": [
        "тсои", "tsoi", "тестсистобр", "тест_сист_обр", "тестирование", "карышев", "тесты"
    ],
}


class SmartMatcher:
    """Intelligently matches Moodle courses and assignments with

    arbitrarily named local folders and files (handling slang, abbreviations,
    teachers' names, and number patterns).
    """

    def __init__(self, aliases_file: Path = ALIASES_FILE):
        self.aliases_file = Path(aliases_file)
        self.user_aliases: Dict[str, List[str]] = self._load_user_aliases()

    def _load_user_aliases(self) -> Dict[str, List[str]]:
        if not self.aliases_file.exists():
            return {}
        try:
            with open(self.aliases_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning("Ошибка чтения aliases.json: %s", e)
            return {}

    def save_user_alias(self, course_canonical_name: str, alias: str):
        """Запоминает новое пользовательское название (алиас) для предмета."""
        canonical = course_canonical_name.lower().strip()
        alias_clean = alias.lower().strip()
        if canonical not in self.user_aliases:
            self.user_aliases[canonical] = []
        if alias_clean not in self.user_aliases[canonical]:
            self.user_aliases[canonical].append(alias_clean)
            try:
                import sys
                if sys.platform == "win32" and self.aliases_file.exists():
                    try:
                        import ctypes
                        ctypes.windll.kernel32.SetFileAttributesW(str(self.aliases_file), 0x80)
                    except Exception:
                        pass
                with open(self.aliases_file, "w", encoding="utf-8") as f:
                    json.dump(self.user_aliases, f, ensure_ascii=False, indent=2)
                if sys.platform == "win32":
                    try:
                        import ctypes
                        ctypes.windll.kernel32.SetFileAttributesW(str(self.aliases_file), 0x02)
                    except Exception:
                        pass
                logger.info("Сохранен новый алиас: '%s' -> '%s'", alias_clean, canonical)
            except Exception as e:
                logger.warning("Не удалось записать aliases.json: %s", e)

    def match_course(
        self,
        moodle_course: MoodleCourse,
        local_folders: Dict[str, LocalCourseFolder]
    ) -> Optional[LocalCourseFolder]:
        """Пытается сопоставить курс Moodle с одной из папок на диске на основе скоринга."""
        c_short = moodle_course.short_name.lower().strip()
        c_full = moodle_course.name.lower().strip()
        c_short_translit = _transliterate(c_short)

        # Выделяем синонимы курса из базы алиасов
        c_words = set(re.findall(r"\b[а-яa-z0-9]+\b", c_short))
        course_alias_syns: List[str] = []
        for key, syns in DEFAULT_COURSE_ALIASES.items():
            if (
                key in c_full
                or c_full in key
                or c_short in syns
                or c_short_translit in syns
                or c_short == key
                or any(w in syns for w in c_words if len(w) >= 2)
            ):
                course_alias_syns.extend(syns)

        best_score = 0
        best_folder = None

        for folder_key, folder_obj in local_folders.items():
            f_key = folder_key.lower().strip()
            f_translit = _transliterate(f_key)
            score = 0

            # 1. Точное совпадение имени папки с именем курса или транслитерацией (Score 100)
            if f_key == c_short or f_key == c_full or f_key == c_short_translit:
                score = 100

            # 2. Проверка по пользовательским алиасам (Score 95)
            elif (
                f_key in self.user_aliases.get(c_short, [])
                or f_key in self.user_aliases.get(c_full, [])
            ):
                score = 95

            # 3. Проверка по встроенной базе синонимов и сленга (Score 90)
            elif (
                f_key in course_alias_syns
                or f_translit in course_alias_syns
                or any(s in f_key or f_key in s for s in course_alias_syns if len(s) >= 4)
            ):
                score = 90

            # 4. Проверка по фамилиям преподавателей (Score 80)
            if score == 0:
                for teacher in moodle_course.teachers:
                    last_name = teacher.split()[0].lower() if teacher else ""
                    if last_name and len(last_name) >= 4:
                        if (
                            last_name in f_key
                            or _transliterate(last_name) in f_key
                            or last_name in f_translit
                        ):
                            score = 80
                            break

            # 5. Проверка по совпадению ключевого корневого слова (Score 60)
            if score == 0:
                # Извлекаем значимые слова длиннее 5 букв из полного имени и краткого
                course_words = [
                    w for w in re.findall(r"\b[а-яa-z]{5,}\b", c_short + " " + c_full)
                    if w not in ["основы", "систем", "информации", "обработки"]
                ]
                for w in course_words:
                    if w in f_key or _transliterate(w) in f_key or w in f_translit:
                        score = 60
                        break

            if score > best_score:
                best_score = score
                best_folder = folder_obj

        # Порог уверенности: минимум 60 баллов
        return best_folder if best_score >= 60 else None

    def _extract_work_tokens(self, text: str) -> Tuple[Optional[str], Optional[str]]:
        """Извлекает категорию (lab, pr, rk, hw) и числовой номер (1, 2, 1.1).

        Корректно разделяет слитные обозначения вроде лр1, лаб2, lab3, рк1.
        Отсекает учебные годы (2024-2026), даты (20.10) и обозначения групп.
        """
        # Вставляем пробел между буквами и цифрами (лр1 -> лр 1, lab2 -> lab 2)
        spaced = re.sub(r"([a-zA-Zа-яА-Я])(\d)", r"\1 \2", text)
        spaced = re.sub(r"(\d)([a-zA-Zа-яА-Я])", r"\1 \2", spaced)
        t = spaced.lower().replace("№", " ").replace("_", " ").replace("-", " ")

        # Удаляем учебные годы (2024, 2025, 2026) и обозначения групп (иук 5 31 б)
        cleaned = re.sub(r"\b20\d\d\b", " ", t)
        cleaned = re.sub(r"\bиук\s*\d+\s*[а-яa-z]?\b", " ", cleaned)
        # Удаляем дедлайны и даты вида "к 20.10", "до 15.10", "15.10.2025"
        cleaned = re.sub(r"(?:к|до|срок|дедлайн)\s*\d{1,2}\.\d{1,2}(?:\.\d{2,4})?\b", " ", cleaned)
        cleaned = re.sub(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b", " ", cleaned)
        # Удаляем даты с двузначными месяцами вида 15.10, 20.12, 05.09 (не трогая номера подпунктов вроде 1.2, 2.3)
        cleaned = re.sub(r"\b(?:[0-2]?\d|3[01])\.(?:0[1-9]|1[0-2])\b", " ", cleaned)
        cleaned = re.sub(r"\b(?:1[3-9]|[23]\d)\.[1-9]\b", " ", cleaned)

        words = set(re.findall(r"[a-zа-я0-9\.]+", cleaned))

        # 1. Определение типа работы
        work_type = None
        if any(w in cleaned for w in ["лаб", "lab", "лабораторн"]) or any(w in words for w in ["лр", "lr"]):
            work_type = "lab"
        elif any(w in cleaned for w in ["практик", "практич", "practice", "task"]) or any(w in words for w in ["пр", "пз"]):
            work_type = "pr"
        elif any(w in cleaned for w in ["рубеж", "контр", "модул"]) or any(w in words for w in ["рк", "rk", "кр"]):
            work_type = "rk"
        elif any(w in cleaned for w in ["дом"]) or any(w in words for w in ["др", "дз", "hw"]):
            work_type = "hw"
        elif any(w in cleaned for w in ["экзамен", "зачет", "exam"]):
            work_type = "exam"

        # 2. Извлечение номера: сначала ищем число строго после маркеров
        num_match = re.search(r"(?:№|работа|задание|лаб|лр|рк|дз|пр|пз|task|lab)\s*(\d+(?:\.\d+)?)", cleaned)
        if num_match:
            number = num_match.group(1)
        else:
            # Запасной вариант: первое оставшееся число
            m_any = re.search(r"\b(\d+(?:\.\d+)?)\b", cleaned)
            number = m_any.group(1) if m_any else None

        return work_type, number

    def match_assignment(
        self,
        moodle_assign: MoodleAssignment,
        local_works: List[LocalLabWork]
    ) -> Optional[LocalLabWork]:
        """Ищет подходящую локальную папку работы для конкретного задания Moodle."""
        a_title = moodle_assign.title
        m_type, m_num = self._extract_work_tokens(a_title)

        if m_num is not None:
            # Сначала ищем точное совпадение типа и номера
            for work in local_works:
                w_type, w_num = self._extract_work_tokens(work.folder_name)
                if w_num == m_num and (w_type == m_type or m_type is None or w_type is None):
                    return work

            # Если тип не был строго указан (например, папка названа просто "1" или "work 1"), допускаем сопоставление по номеру
            for work in local_works:
                w_type, w_num = self._extract_work_tokens(work.folder_name)
                if w_num == m_num and (w_type is None or m_type is None):
                    return work

        # Прямое или подстрочное совпадение очищенных названий
        clean_title = re.sub(r"[^\w\s]", " ", a_title.lower())
        clean_title_str = " ".join(clean_title.split())
        for work in local_works:
            f_name = " ".join(re.sub(r"[^\w\s]", " ", work.folder_name.lower()).split())
            if f_name == clean_title_str or f_name in clean_title_str or clean_title_str in f_name:
                return work

        # Нечеткое совпадение по ключевым словам из названия
        keywords = [
            w for w in clean_title.split()
            if len(w) > 3 and w not in ["работа", "задание", "модуль", "реферат", "доклад", "эссе"]
        ]
        for work in local_works:
            f_name = work.folder_name.lower()
            matching_keywords = sum(1 for kw in keywords if kw in f_name)
            if matching_keywords >= 1 and (len(keywords) == 1 or matching_keywords >= 2):
                return work

        return None
