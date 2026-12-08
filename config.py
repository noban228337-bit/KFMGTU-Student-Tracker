import os
import sys
from pathlib import Path

# Base paths: if running as PyInstaller .exe, use folder of the .exe; otherwise script folder
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent

# Load .env manually to avoid extra dependencies if python-dotenv is not installed
def load_env(env_path: Path):
    if not env_path.exists():
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip("\"'")
            if key not in os.environ:
                os.environ[key] = val

from typing import Optional, Union
from vault import vault, get_secure_password

load_env(BASE_DIR / ".env")

BMSTU_LOGIN = vault.get("BMSTU_LOGIN", os.environ.get("BMSTU_LOGIN", ""))
# Безопасное получение пароля из зашифрованного хранилища Windows DPAPI
_raw_pwd = os.environ.get("BMSTU_PASSWORD", "")
BMSTU_PASSWORD = get_secure_password(default_fallback=_raw_pwd)
STUDENT_NAME = vault.get("STUDENT_NAME", os.environ.get("BMSTU_STUDENT_NAME", "Студент"))
STUDENT_GROUP = vault.get("STUDENT_GROUP", os.environ.get("BMSTU_GROUP", ""))

# Стандартные каталоги по умолчанию (кроссплатформенные)
_default_main = Path.home() / "Documents" / "BMSTU"
_default_backup = Path.home() / "Documents" / "BMSTU_Backup"

_vault_main = vault.get("MAIN_DIR", "")
_vault_backup = vault.get("BACKUP_DIR", "")

MAIN_DIR = Path(_vault_main) if _vault_main else Path(os.environ.get("MAIN_DIR", str(_default_main)))
BACKUP_DIR = Path(_vault_backup) if _vault_backup else Path(os.environ.get("BACKUP_DIR", str(_default_backup)))

MOODLE_BASE_URL = os.environ.get("MOODLE_BASE_URL", "https://e-learning.bmstu.ru/kaluga/")
SSO_LOGIN_URL = os.environ.get(
    "SSO_LOGIN_URL",
    "https://sso.bmstu.ru/portal4/oauth2/authorize?client_id=bmstu-elearning&response_type=code&redirect_uri=https%3A%2F%2Fe-learning.bmstu.ru%2Fkaluga%2Fadmin%2Foauth2callback.php&scope=openid%20profile%20email"
)

DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def get_data_path(filename: str) -> Path:
    """Возвращает путь к файлу в папке data/.

    Если файл существует в корне BASE_DIR, автоматически перемещает его в data/.
    """
    target = DATA_DIR / filename
    legacy = BASE_DIR / filename
    if not target.exists() and legacy.exists():
        try:
            import shutil
            shutil.move(str(legacy), str(target))
        except Exception:
            return legacy
    return target


SESSION_FILE = get_data_path(os.environ.get("SESSION_FILE", "session.json"))
ALIASES_FILE = get_data_path(os.environ.get("ALIASES_FILE", "aliases.json"))
SCHEDULE_CACHE_FILE = get_data_path("schedule_cache.json")
REPORT_CACHE_FILE = get_data_path("last_report.json")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")


def save_user_credentials(
    login: str,
    password: str,
    student_name: Optional[str] = None,
    student_group: Optional[str] = None,
    main_dir: Optional[Union[str, Path]] = None,
    backup_dir: Optional[Union[str, Path]] = None,
):
    """Сохраняет учетные данные пользователя в защищенное хранилище Windows DPAPI."""
    global BMSTU_LOGIN, BMSTU_PASSWORD, STUDENT_NAME, STUDENT_GROUP, MAIN_DIR, BACKUP_DIR
    if login:
        vault.set("BMSTU_LOGIN", login.strip())
        BMSTU_LOGIN = login.strip()
    if password:
        vault.set("BMSTU_PASSWORD", password.strip())
        BMSTU_PASSWORD = password.strip()
    if student_name is not None and student_name.strip():
        vault.set("STUDENT_NAME", student_name.strip())
        STUDENT_NAME = student_name.strip()
    if student_group is not None and student_group.strip():
        vault.set("STUDENT_GROUP", student_group.strip())
        STUDENT_GROUP = student_group.strip()
    if main_dir is not None and str(main_dir).strip():
        p_main = Path(main_dir).resolve()
        try:
            p_main.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        vault.set("MAIN_DIR", str(p_main))
        MAIN_DIR = p_main
    if backup_dir is not None and str(backup_dir).strip():
        p_back = Path(backup_dir).resolve()
        try:
            p_back.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        vault.set("BACKUP_DIR", str(p_back))
        BACKUP_DIR = p_back


def clear_user_credentials():
    """Очищает сохраненные учетные данные пользователя (выход из аккаунта)."""
    global BMSTU_LOGIN, BMSTU_PASSWORD
    vault.set("BMSTU_LOGIN", "")
    vault.set("BMSTU_PASSWORD", "")
    vault.set("BMSTU_MOODLE_SESSION", "")
    BMSTU_LOGIN = ""
    BMSTU_PASSWORD = ""


def has_configured_credentials() -> bool:
    """Проверяет, заданы ли логин и пароль студента для входа в Moodle."""
    return bool(BMSTU_LOGIN and BMSTU_PASSWORD)

