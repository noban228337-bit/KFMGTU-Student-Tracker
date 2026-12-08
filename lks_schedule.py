import json
import logging
import os
import time
import urllib.parse
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set
import bs4
import requests

import config
from config import get_data_path

logger = logging.getLogger("lks_schedule")

SCHEDULE_CACHE_FILE = get_data_path("schedule_cache.json")


@dataclass
class ScheduleDiscipline:
    full_name: str
    abbr: str
    teachers: List[str]


class LKSScheduleClient:
    """Authenticates with LKS BMSTU (https://lks.bmstu.ru/) via SSO

    and retrieves the student's real, active schedule disciplines.
    """

    def __init__(
        self,
        login: Optional[str] = None,
        password: Optional[str] = None,
        group: Optional[str] = None,
        cache_file: Optional[Path] = None,
    ):
        self.login = config.BMSTU_LOGIN if login is None else login
        self.password = config.BMSTU_PASSWORD if password is None else password
        self.group = config.STUDENT_GROUP if group is None else group
        self.cache_file = Path(SCHEDULE_CACHE_FILE if cache_file is None else cache_file)
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        })

    def update_credentials(self, login: str, password: str, group: Optional[str] = None):
        """Обновляет учетные данные LKS и сбрасывает закэшированные cookie-сессии."""
        self.login = login
        self.password = password
        if group:
            self.group = group
        self.session.cookies.clear()

    def login_lks(self) -> bool:
        """Авторизуется на lks.bmstu.ru через SSO."""
        login_url = "https://lks.bmstu.ru/portal4/cookie/login"
        try:
            r1 = self.session.get(login_url, allow_redirects=True, timeout=15)
        except Exception as e:
            logger.warning("Сетевая ошибка при подключении к LKS (%s). Пробуем прямое подключение в обход прокси...", e)
            orig_trust = self.session.trust_env
            try:
                self.session.trust_env = False
                r1 = self.session.get(login_url, allow_redirects=True, timeout=15)
            except Exception as e2:
                logger.error("Ошибка подключения к LKS: %s", e2)
                return False
            finally:
                self.session.trust_env = orig_trust

        if "sso.bmstu.ru" not in r1.url:
            # Возможно, уже авторизованы
            return True

        soup = bs4.BeautifulSoup(r1.text, "html.parser")
        form = soup.find("form")
        if not form:
            logger.error("Форма авторизации SSO для LKS не найдена! URL: %s", r1.url)
            return False

        action = urllib.parse.urljoin(r1.url, form.get("action"))
        data = {
            inp.get("name"): inp.get("value", "")
            for inp in form.find_all("input")
            if inp.get("name")
        }
        data["username"] = self.login
        data["login"] = self.login
        data["password"] = self.password

        try:
            r2 = self.session.post(action, data=data, allow_redirects=True, timeout=20)
        except Exception as e:
            logger.warning("Сетевая ошибка при отправке в LKS (%s). Пробуем прямое подключение...", e)
            orig_trust = self.session.trust_env
            try:
                self.session.trust_env = False
                r2 = self.session.post(action, data=data, allow_redirects=True, timeout=20)
            except Exception as e2:
                logger.error("Ошибка входа в LKS: %s", e2)
                return False
            finally:
                self.session.trust_env = orig_trust

        if "lks.bmstu.ru" in r2.url:
            logger.info("Успешный вход в LKS!")
            return True
        logger.warning("После SSO POST URL: %s", r2.url)
        return "lks.bmstu.ru" in r2.url

    def get_schedule_disciplines(self, force: bool = False, max_age_hours: float = 12.0) -> List[ScheduleDiscipline]:
        """Возвращает список предметов текущего семестра из реального расписания.

        Использует локальный кеш, если он свежее max_age_hours (по умолчанию 12 часов).
        """
        # Проверяем свежесть локального кеша
        if not force and self.cache_file.exists():
            try:
                import time
                age_hours = (time.time() - self.cache_file.stat().st_mtime) / 3600.0
                if age_hours < max_age_hours:
                    cached = self._load_cache()
                    if cached:
                        logger.info("Расписание LKS загружено из локального кеша (возраст: %.1f ч., предметов: %d)", age_hours, len(cached))
                        return cached
            except Exception as e:
                logger.warning("Ошибка проверки возраста кеша: %s", e)

        disciplines: Dict[str, ScheduleDiscipline] = {}

        if not self.login_lks():
            logger.warning("Не удалось войти в LKS. Пытаемся использовать кеш...")
            return self._load_cache()

        try:
            # 1. Поиск группы студента
            group_query = urllib.parse.quote(self.group)
            r_search = self.session.get(
                f"https://lks.bmstu.ru/lks-back/api/v1/schedules/search?s={group_query}",
                timeout=15,
            )
            groups = r_search.json() if r_search.status_code == 200 else []
            # Опциональный fallback UUID из переменной окружения LKS_FALLBACK_GROUP_UUID
            fallback_uuid = os.environ.get("LKS_FALLBACK_GROUP_UUID", "").strip() or None
            group_uuid = groups[-1].get("uuid") if groups else fallback_uuid
            if not group_uuid:
                logger.warning("Группа %s не найдена в LKS API. Загрузка из кэша...", self.group)
                return self._load_cache()

            # 2. Получение расписания группы
            url_sched = f"https://lks.bmstu.ru/lks-back/api/v1/schedules/groups/{group_uuid}/public"
            r_sched = self.session.get(url_sched, timeout=15)
            if r_sched.status_code != 200:
                logger.error("Ошибка получения расписания: HTTP %s", r_sched.status_code)
                return self._load_cache()

            sched_data = r_sched.json()
            items = sched_data.get("data", {}).get("schedule", [])

            for it in items:
                disc = it.get("discipline", {})
                full_name = disc.get("fullName", "").strip()
                abbr = disc.get("abbr", "").strip()
                teachers = [
                    f"{t.get('lastName', '')} {t.get('firstName', '')}".strip()
                    for t in it.get("teachers", [])
                ]

                if not full_name:
                    continue

                if full_name not in disciplines:
                    disciplines[full_name] = ScheduleDiscipline(
                        full_name=full_name,
                        abbr=abbr,
                        teachers=teachers,
                    )
                else:
                    for tch in teachers:
                        if tch and tch not in disciplines[full_name].teachers:
                            disciplines[full_name].teachers.append(tch)

            result = list(disciplines.values())
            self._save_cache(result)
            logger.info("Из расписания LKS загружено предметов: %d", len(result))
            return result

        except Exception as e:
            logger.error("Исключение при парсинге расписания LKS: %s", e)
            return self._load_cache()

    def _save_cache(self, disciplines: List[ScheduleDiscipline]):
        try:
            payload = {
                "group": self.group,
                "saved_at": time.time(),
                "disciplines": [asdict(d) for d in disciplines],
            }
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            logger.info("Кэш расписания для группы %s успешно сохранен (%d предм.)", self.group, len(disciplines))
        except Exception as e:
            logger.warning("Не удалось сохранить кеш расписания: %s", e)

    def _load_cache(self) -> List[ScheduleDiscipline]:
        if not self.cache_file.exists():
            return []
        try:
            with open(self.cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)

            # Поддержка как нового формата с метаданными, так и старого сырого списка
            if isinstance(data, dict) and "disciplines" in data:
                cached_group = data.get("group", "")
                # Если кэш сохранен для другой группы — инвалидируем
                if cached_group and cached_group.strip().lower() != (self.group or "").strip().lower():
                    logger.info("Кэш расписания устарел: сохранен для %s, текущая группа %s", cached_group, self.group)
                    return []
                items = data.get("disciplines", [])
            elif isinstance(data, list):
                items = data
            else:
                return []

            result = []
            for item in items:
                result.append(ScheduleDiscipline(
                    full_name=item.get("full_name", ""),
                    abbr=item.get("abbr", ""),
                    teachers=item.get("teachers", []),
                ))
            return result
        except Exception as e:
            logger.warning("Ошибка чтения кеша расписания: %s", e)
            return []


if __name__ == "__main__":
    client = LKSScheduleClient()
    items = client.get_schedule_disciplines()
    print(f"Предметов в реальном расписании: {len(items)}")
    for d in items:
        print(f"• {d.full_name} ({d.abbr}) | Преподаватели: {', '.join(d.teachers)}")
