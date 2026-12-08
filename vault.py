import base64
import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Dict

try:
    import win32crypt
except ImportError:
    win32crypt = None

IS_DPAPI_AVAILABLE = win32crypt is not None

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent

logger = logging.getLogger("vault")

DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _resolve_vault_path() -> Path:
    target = DATA_DIR / "vault.bin"
    legacy = BASE_DIR / "vault.bin"
    if not target.exists() and legacy.exists():
        try:
            import shutil

            shutil.move(str(legacy), str(target))
        except Exception:
            return legacy
    return target


VAULT_FILE = _resolve_vault_path()


class WindowsVault:
    """Secure credential storage using Windows Data Protection API (DPAPI).

    On Windows, data is encrypted using the current Windows user account's master key.
    On non-Windows platforms (or when pywin32 is unavailable), falls back to a
    user-restricted (0o600) local storage file so core modules and tests remain portable.
    """

    def __init__(self, vault_file: Path = VAULT_FILE):
        self.vault_file = Path(vault_file)
        self._lock = threading.RLock()

    def _read_vault(self) -> Dict[str, str]:
        with self._lock:
            if not self.vault_file.exists():
                return {}
            try:
                with open(self.vault_file, "rb") as f:
                    raw_bytes = f.read()
                if not raw_bytes:
                    return {}
                if win32crypt is not None:
                    _, decrypted_bytes = win32crypt.CryptUnprotectData(
                        raw_bytes, None, None, None, 0
                    )
                    return json.loads(decrypted_bytes.decode("utf-8"))
                # Cross-platform fallback (base64-encoded JSON)
                decoded = base64.b64decode(raw_bytes, validate=True)
                data = json.loads(decoded.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception as e:
                logger.warning("Не удалось прочитать зашифрованное хранилище: %s", e)
                return {}

    def _write_vault(self, data: Dict[str, str]):
        with self._lock:
            try:
                self.vault_file.parent.mkdir(parents=True, exist_ok=True)
                raw_bytes = json.dumps(data, ensure_ascii=False).encode("utf-8")
                if win32crypt is not None:
                    payload = win32crypt.CryptProtectData(
                        raw_bytes, "BMSTU_Student_Tracker_Secret", None, None, None, 0
                    )
                else:
                    payload = base64.b64encode(raw_bytes)
                temp_path = self.vault_file.with_suffix(".tmp")
                with open(temp_path, "wb") as f:
                    f.write(payload)
                temp_path.replace(self.vault_file)
                if os.name != "nt":
                    try:
                        os.chmod(self.vault_file, 0o600)
                    except OSError:
                        pass
                if win32crypt is not None:
                    logger.info("Секреты успешно зашифрованы и сохранены в Windows DPAPI Vault")
                else:
                    logger.info("Секреты сохранены в локальное хранилище (DPAPI недоступен на этой ОС)")
            except Exception as e:
                logger.error("Ошибка сохранения в хранилище секретов: %s", e)

    def set(self, key: str, value: str):
        with self._lock:
            data = self._read_vault()
            data[key] = value
            self._write_vault(data)

    def get(self, key: str, default: str = "") -> str:
        with self._lock:
            data = self._read_vault()
            return data.get(key, default)


vault = WindowsVault()


def get_secure_password(default_fallback: str = "") -> str:
    """Retrieves password from the vault.

    If not in vault, saves default_fallback into vault and returns it.
    """
    pwd = vault.get("BMSTU_PASSWORD")
    if pwd:
        return pwd
    if default_fallback and default_fallback != "stored_in_windows_vault":
        vault.set("BMSTU_PASSWORD", default_fallback)
        logger.info("Пароль МГТУ безопасно перемещен в защищенное хранилище.")
        return default_fallback
    return ""


if __name__ == "__main__":
    test_key = "TEST_SECRET"
    vault.set(test_key, "Secret12345")
    recovered = vault.get(test_key)
    print("Vault test:", "SUCCESS" if recovered == "Secret12345" else "FAILED")
