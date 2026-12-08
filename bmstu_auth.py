import json
import logging
import os
import threading
import urllib.parse
from pathlib import Path
from typing import Optional
import bs4
import requests
from requests.adapters import HTTPAdapter

import config
from vault import vault
from config import (
    MOODLE_BASE_URL,
    SSO_LOGIN_URL,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("bmstu_auth")

# Защита от VPN-прокси: гарантируем, что запросы к доменам МГТУ идут напрямую
_NO_PROXY_DOMAINS = "localhost,127.0.0.1,.bmstu.ru,bmstu.ru,e-learning.bmstu.ru,lks.bmstu.ru,sso.bmstu.ru"
if "NO_PROXY" in os.environ:
    if ".bmstu.ru" not in os.environ["NO_PROXY"]:
        os.environ["NO_PROXY"] += f",{_NO_PROXY_DOMAINS}"
else:
    os.environ["NO_PROXY"] = _NO_PROXY_DOMAINS


class BMSTUAuthSession:
    """Manages authentication with BMSTU Kaluga Moodle via SSO,

    including cookie caching and automatic session renewal.
    """

    def __init__(
        self,
        login: Optional[str] = None,
        password: Optional[str] = None,
        session_file: Optional[Path] = None,
    ):
        self.login_user = config.BMSTU_LOGIN if login is None else login
        self.password_user = config.BMSTU_PASSWORD if password is None else password
        self.session_file = config.SESSION_FILE if session_file is None else Path(session_file)
        self._lock = threading.Lock()
        self.session = requests.Session()
        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=15, max_retries=2)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        })
        self._load_session_from_file()

    def update_credentials(self, login: str, password: str):
        """Обновляет учетные данные пользователя и сбрасывает текущую сессию."""
        with self._lock:
            self.login_user = login.strip()
            self.password_user = password.strip()
            self.session.cookies.clear()
            vault.set("BMSTU_MOODLE_SESSION", "")

    def clear_session(self):
        """Очищает cookies сессии в памяти и хранилище DPAPI."""
        with self._lock:
            self.session.cookies.clear()
            vault.set("BMSTU_MOODLE_SESSION", "")
            if self.session_file and self.session_file.exists():
                try:
                    self.session_file.unlink()
                except Exception:
                    pass

    def _save_session_to_file(self):
        cookies_dict = self.session.cookies.get_dict()
        try:
            serialized = json.dumps(cookies_dict, indent=2)
            vault.set("BMSTU_MOODLE_SESSION", serialized)
            logger.info("Сессия успешно зашифрована и сохранена в Windows DPAPI Vault")
            if self.session_file and self.session_file.exists():
                try:
                    self.session_file.unlink()
                except Exception:
                    pass
        except Exception as e:
            logger.warning("Не удалось сохранить сессию в DPAPI Vault: %s", e)

    def _load_session_from_file(self) -> bool:
        try:
            serialized = vault.get("BMSTU_MOODLE_SESSION", "")
            if not serialized and self.session_file and self.session_file.exists():
                try:
                    with open(self.session_file, "r", encoding="utf-8") as f:
                        serialized = f.read()
                    if serialized:
                        vault.set("BMSTU_MOODLE_SESSION", serialized)
                        self.session_file.unlink()
                except Exception:
                    pass
            if not serialized:
                return False
            cookies_dict = json.loads(serialized)
            self.session.cookies.clear()
            self.session.cookies.update(cookies_dict)
            return True
        except Exception as e:
            logger.warning("Ошибка чтения сессии из DPAPI Vault: %s", e)
            return False

    def verify_session(self) -> bool:
        """Проверяет, авторизована ли текущая сессия на портале Moodle."""
        try:
            r = self.session.get(
                MOODLE_BASE_URL,
                allow_redirects=True,
                timeout=15,
            )
            if r.status_code != 200:
                return False
            # Если редиректнуло на форму логина или в тексте нет признаков профиля
            if "login/index.php" in r.url or "sso.bmstu.ru" in r.url:
                return False
            # Проверяем реальные признаки авторизованного пользователя Moodle
            if "login/logout.php" in r.text or "userbutton" in r.text or "userinitials" in r.text:
                return True
            # Если присутствует ссылка на вход при отсутствии признаков профиля
            if "login/index.php" in r.text:
                return False
            return False
        except Exception as e:
            logger.warning("Ошибка проверки сессии: %s", e)
            return False

    def login(self, force: bool = False) -> bool:
        """Выполняет вход через SSO. При force=False пытается использовать кешированную сессию."""
        with self._lock:
            # Double-checked locking для предотвращения Thundering Herd
            if not force and self._load_session_from_file():
                logger.info("Проверка сохраненной сессии Moodle...")
                if self.verify_session():
                    logger.info("Сохраненная сессия активна!")
                    return True
                logger.info("Сохраненная сессия истекла или недействительна. Выполняем новый вход через SSO...")
            elif force and self.verify_session():
                logger.info("Сессия уже была обновлена параллельным потоком.")
                return True

            if not self.login_user or not self.password_user:
                import config
                if not self.login_user:
                    self.login_user = config.BMSTU_LOGIN or vault.get("BMSTU_LOGIN", "")
                if not self.password_user:
                    self.password_user = config.BMSTU_PASSWORD or vault.get("BMSTU_PASSWORD", "")

            if not self.login_user or not self.password_user:
                raise ValueError("Логин или пароль МГТУ не указаны в конфигурации!")

            logger.info("Авторизация на sso.bmstu.ru для пользователя %s...", self.login_user)
            self.session.cookies.clear()

            # Шаг 1: Инициируем вход через Moodle login/index.php для создания сессии Moodle и получения CSRF state
            moodle_login_url = urllib.parse.urljoin(MOODLE_BASE_URL, "login/index.php")
            r = None
            try:
                r = self.session.get(moodle_login_url, allow_redirects=True, timeout=15)
            except Exception as e:
                logger.warning("Сетевая ошибка при запросе к %s (%s). Пробуем прямое подключение в обход прокси/VPN...", moodle_login_url, e)
                orig_trust = self.session.trust_env
                try:
                    self.session.trust_env = False
                    r = self.session.get(moodle_login_url, allow_redirects=True, timeout=15)
                except Exception as e2:
                    logger.warning("Прямое подключение к Moodle не удалось (%s). Пробуем запасной прямой SSO_LOGIN_URL...", e2)
                    try:
                        r = self.session.get(SSO_LOGIN_URL, allow_redirects=True, timeout=15)
                    except Exception as e3:
                        logger.error("Ошибка подключения к SSO: %s", e3)
                        return False
                finally:
                    self.session.trust_env = orig_trust

            if not r:
                return False

            soup = bs4.BeautifulSoup(r.text, "html.parser")
            form = soup.find("form")
            if not form:
                logger.error("Форма авторизации на странице SSO не найдена! Ответ: %s", r.url)
                return False

            action = urllib.parse.urljoin(r.url, form.get("action", "/portal4/local"))
            token_input = form.find("input", {"name": "token"})
            token_val = token_input.get("value") if token_input else ""

            post_data = {
                "login": self.login_user,
                "password": self.password_user,
                "token": token_val,
            }

            # Шаг 2: Отправка формы авторизации
            try:
                r_post = self.session.post(action, data=post_data, allow_redirects=True, timeout=20)
            except Exception as e:
                logger.warning("Ошибка при отправке данных авторизации через прокси (%s). Повторяем напрямую...", e)
                orig_trust = self.session.trust_env
                try:
                    self.session.trust_env = False
                    r_post = self.session.post(action, data=post_data, allow_redirects=True, timeout=20)
                except Exception as e2:
                    logger.error("Ошибка при отправке данных авторизации: %s", e2)
                    return False
                finally:
                    self.session.trust_env = orig_trust

            # Шаг 3: Проверка успешности входа
            if "sso.bmstu.ru" in r_post.url and ("Неверный логин" in r_post.text or "ошибка" in r_post.text.lower()):
                logger.error("Ошибка авторизации: неверный логин или пароль!")
                return False

            if self.verify_session():
                logger.info("Авторизация успешна! Вход выполнен.")
                self._save_session_to_file()
                return True

            logger.error("Не удалось подтвердить авторизацию после перенаправления. URL: %s", r_post.url)
            return False

    def request(self, method: str, url: str, **kwargs) -> requests.Response:
        """Обертка над requests с автоматическим обновлением сессии при истечении и защитой от VPN-сбоев."""
        kwargs.setdefault("timeout", 20)
        resp = None
        try:
            resp = self.session.request(method, url, **kwargs)
        except (requests.exceptions.ProxyError, requests.exceptions.SSLError, requests.exceptions.ConnectionError, requests.exceptions.Timeout) as net_err:
            logger.warning("Сетевая ошибка при запросе %s (%s). Пробуем прямое подключение в обход прокси...", url, net_err)
            with self._lock:
                orig_trust = self.session.trust_env
                try:
                    self.session.trust_env = False
                    resp = self.session.request(method, url, **kwargs)
                except Exception as direct_err:
                    logger.error("Прямое подключение к %s также завершилось ошибкой: %s", url, direct_err)
                    raise direct_err
                finally:
                    self.session.trust_env = orig_trust

        if resp is None:
            raise requests.exceptions.ConnectionError(f"Не удалось получить ответ от сервера: {url}")

        # Проверяем, не слетела ли сессия (исключаем HTTP 500 из триггеров переавторизации)
        is_login_redirect = (
            "login/index.php" in resp.url
            or "sso.bmstu.ru" in resp.url
            or (resp.status_code in (401, 403))
            or ("login/index.php" in resp.text and "login/logout.php" not in resp.text)
        )
        if is_login_redirect:
            logger.warning("Сессия устарела при запросе к %s. Обновляем сессию автоматически...", url)
            if self.login(force=True):
                # Повторяем запрос с новой сессией
                return self.session.request(method, url, **kwargs)
            else:
                logger.error("Не удалось автоматически обновить сессию!")

        return resp

    def get(self, url: str, **kwargs) -> requests.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> requests.Response:
        return self.request("POST", url, **kwargs)


if __name__ == "__main__":
    auth = BMSTUAuthSession()
    success = auth.login()
    print("Результат авторизации:", "УСПЕШНО" if success else "ОШИБКА")
