# -*- coding: utf-8 -*-
"""Скрипт автоматизированной подготовки безопасного дистрибутива программы для передачи на другие устройства (Архив ZIP и GitHub).

Гарантирует:
1. Изоляцию персональных данных: пароли, сессии, личные логи и файлы кэша исключены.
2. Автономность: архив содержит готовый KFMGTU_Tracker.exe, инструкции и шаблон настроек.
3. Контроль целостности: вычисление контрольных сумм SHA-256 архива и исполняемого файла.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
RELEASE_DIR = ROOT_DIR / "dist_release"
STAGING_DIR = ROOT_DIR / "_staging_pkg"

ENV_EXAMPLE_CONTENT = """# ==============================================================================
# КФ МГТУ им. Н.Э. Баумана — Студенческий трекер учебных работ
# Файл конфигурации (.env.example)
# ==============================================================================
# ПРИМЕЧАНИЕ: Настраивать этот файл НЕ ОБЯЗАТЕЛЬНО!
# При первом запуске KFMGTU_Tracker.exe откроется окно авторизации,
# и ваши данные будут безопасно сохранены в зашифрованное хранилище Windows DPAPI.
#
# Необязательная ручная настройка через переменные окружения:
# BMSTU_LOGIN=your_login_here
# BMSTU_STUDENT_NAME=Иванов Иван Иванович
# BMSTU_GROUP=ИУК5-11Б
# MAIN_DIR=C:\\Users\\User\\Documents\\BMSTU
# BACKUP_DIR=C:\\Users\\User\\Documents\\BMSTU_Backup
#
# Необязательная интеграция с Telegram-ботом:
# TELEGRAM_BOT_TOKEN=
# TELEGRAM_CHAT_ID=
"""

MANUAL_MD_CONTENT = """# Руководство пользователя: КФ МГТУ Трекер учебных работ

Автономное настольное приложение для студентов Калужского филиала МГТУ им. Н.Э. Баумана.
Автоматически отслеживает дедлайны, лабораторные работы, практические задания и оценки из Moodle/LKS, сверяет их с файлами на вашем компьютере и помогает оформлять титульные листы и отчеты по стандартам кафедры ИУК5.

---

## 🚀 Быстрый запуск (в 3 шага)

1. **Распакуйте архив** `KFMGTU_Tracker_Portable.zip` в любую удобную папку (например, `C:\\BMSTU_Tracker` или на Рабочий стол).
2. **Запустите файл** `KFMGTU_Tracker.exe`.
3. **Войдите под своей учетной записью:**
   - При первом запуске откроется окно **«Личный кабинет студента»**.
   - Введите ваш **логин** и **пароль** от единой авторизации МГТУ (sso.bmstu.ru / Moodle).
   - Укажите ваши **Ф.И.О.** (для титульных листов отчетов ГОСТ) и **группу** (например: `ИУК5-31Б`).
   - Выберите папку на вашем компьютере, в которой хранятся ваши лабораторные работы.
   - Нажмите **«Войти и синхронизировать»**.

Программа подключится к порталу, загрузит актуальное расписание семестра и отобразит статус всех ваших работ!

---

## 🔒 Безопасность и защита персональных данных

* **Где хранятся пароли?**
  Пароль **никогда** не сохраняется в открытом виде и не передается третьим лицам. Он шифруется встроенной криптографической подсистемой Windows **DPAPI (Data Protection API)** с использованием мастер-ключа вашей учетной записи Windows.
* **Изоляция между пользователями:**
  Даже если скопировать файлы программы на другой компьютер или передать флешку, другой пользователь **не сможет** расшифровать ваши учетные данные.
* **Защита от утечек на GitHub:**
  Все файлы сессий, токены и зашифрованные хранилища автоматически исключены из дистрибутива. При выходе из аккаунта («Настройки» -> «Выйти из аккаунта») сессия полностью стирается.

---

## 📋 Основные возможности

1. **Трекинг учебных работ в реальном времени:**
   * Вкладка **«Все предметы»** — полный список дисциплин 2-го курса.
   * Вкладка **«Не сделано»** — горящие задания, требующие выполнения.
   * Вкладка **«Готово на ПК»** — работы, выполненные локально, но еще не прикрепленные в Moodle.
   * Вкладка **«Сдано»** — сданные задания и полученные баллы.
2. **Генератор отчетов по стандартам ИУК5:**
   * Автоматическая сборка чистовых отчетов `.docx` строго по ГОСТ 7.32.
   * Официальный герб КФ МГТУ, реквизиты кафедры ИУК5, правильные отступы (левое 30 мм, правое 15 мм, верх/низ 20 мм).
   * Автоматическое форматирование титульного листа строго на 1 страницу без съезжания строк.
3. **Резервное копирование и защита от потери данных:**
   * Автоматическое дифференциальное копирование в резервную папку.
   * Создание ZIP-снимков семестра с автоматической ротацией (хранятся 3 последних снимка, предотвращая переполнение диска).
4. **Устойчивость к VPN и сетевым сбоям:**
   * При нестабильном интернете или включенном VPN трекер сохраняет отображение локального кэша и автоматически восстанавливает соединение при доступности сети.

---

## 🛠 Системные требования
* **ОС:** Windows 10 / Windows 11 (64-bit).
* **Установка:** Не требует прав администратора и предустановленного Python (полностью автономный портативный `.exe`).
"""


def compute_sha256(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def reset_windows_attributes(path: Path):
    """Сбрасывает скрытые и защищенные атрибуты файла или папки на нормальные (128 = FILE_ATTRIBUTE_NORMAL)."""
    if sys.platform.startswith("win") and path.exists():
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(path), 128)
            if path.is_dir():
                for item in path.glob("*"):
                    ctypes.windll.kernel32.SetFileAttributesW(str(item), 128)
        except Exception:
            pass


def ensure_fresh_build():
    """Проверяет свежесть или запускает сборку PyInstaller перед упаковкой."""
    exe_path = ROOT_DIR / "KFMGTU_Tracker.exe"
    spec_path = ROOT_DIR / "KFMGTU_Tracker.spec"

    rebuild = False
    if not exe_path.exists():
        rebuild = True
    else:
        # Проверяем, изменились ли ключевые исходники после сборки .exe
        exe_mtime = exe_path.stat().st_mtime
        key_files = [
            ROOT_DIR / "desktop_app.py",
            ROOT_DIR / "auth_dialog.py",
            ROOT_DIR / "diff_engine.py",
            ROOT_DIR / "smart_matcher.py",
            ROOT_DIR / "local_scanner.py",
            ROOT_DIR / "report_dialog.py",
            ROOT_DIR / "report_generator.py",
            ROOT_DIR / "lks_schedule.py",
            ROOT_DIR / "academic_calendar.py",
            ROOT_DIR / "config.py",
            ROOT_DIR / "KFMGTU_Tracker.spec",
        ]
        for kf in key_files:
            if kf.exists() and kf.stat().st_mtime > exe_mtime:
                rebuild = True
                break

    if rebuild:
        print("[0/4] Исполняемый файл устарел или отсутствует. Запуск компиляции PyInstaller...")
        res = subprocess.run([sys.executable, "-m", "PyInstaller", str(spec_path), "--noconfirm", "--clean"], cwd=ROOT_DIR)
        if res.returncode != 0:
            raise RuntimeError("Ошибка при сборке PyInstaller. Дистрибутив не может быть создан.")
        dist_exe = ROOT_DIR / "dist" / "KFMGTU_Tracker.exe"
        if dist_exe.exists():
            reset_windows_attributes(exe_path)
            shutil.copy2(dist_exe, exe_path)


def create_release_package() -> Path:
    ensure_fresh_build()
    exe_path = ROOT_DIR / "KFMGTU_Tracker.exe"
    if not exe_path.exists():
        raise FileNotFoundError(f"Исполняемый файл не найден: {exe_path}. Сначала скомпилируйте проект!")

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    reset_windows_attributes(RELEASE_DIR)
    if STAGING_DIR.exists():
        reset_windows_attributes(STAGING_DIR)
        shutil.rmtree(STAGING_DIR)
    STAGING_DIR.mkdir(parents=True, exist_ok=True)

    print(f"[1/4] Копирование KFMGTU_Tracker.exe ({exe_path.stat().st_size / (1024*1024):.1f} МБ)...")
    shutil.copy2(exe_path, STAGING_DIR / "KFMGTU_Tracker.exe")

    print("[2/4] Создание шаблонов конфигурации и документации...")
    with open(STAGING_DIR / ".env.example", "w", encoding="utf-8") as f:
        f.write(ENV_EXAMPLE_CONTENT)

    with open(STAGING_DIR / "ИНСТРУКЦИЯ.md", "w", encoding="utf-8") as f:
        f.write(MANUAL_MD_CONTENT)

    with open(STAGING_DIR / "README.md", "w", encoding="utf-8") as f:
        f.write(MANUAL_MD_CONTENT)

    # 3. Аудит безопасности: проверка отсутствия приватных файлов
    forbidden = ["vault.bin", "session.json", "last_report.json", ".env"]
    for f in STAGING_DIR.iterdir():
        if f.name in forbidden or f.suffix in [".log", ".tmp"]:
            f.unlink()
            print(f"⚠️ Удален недопустимый файл из дистрибутива: {f.name}")

    # 4. Упаковка в ZIP
    zip_path = RELEASE_DIR / "KFMGTU_Tracker_v2.0_Portable.zip"
    sha_file = RELEASE_DIR / "checksums_sha256.txt"

    # Сброс скрытых атрибутов директории dist_release и файлов во избежание PermissionError
    reset_windows_attributes(RELEASE_DIR)

    # Гарантированное удаление старого архива перед записью во избежание PermissionError
    if zip_path.exists():
        reset_windows_attributes(zip_path)
        try:
            zip_path.unlink()
        except Exception as e:
            print(f"⚠️ Предупреждение при удалении старого архива: {e}")

    if sha_file.exists():
        reset_windows_attributes(sha_file)
        try:
            sha_file.unlink()
        except Exception as e:
            pass

    print(f"[3/4] Упаковка в архив {zip_path.name}...")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
        for item in STAGING_DIR.iterdir():
            zipf.write(item, arcname=item.name)

    # Очистка staging
    reset_windows_attributes(STAGING_DIR)
    shutil.rmtree(STAGING_DIR)

    # 5. Хеширование
    exe_hash = compute_sha256(exe_path)
    zip_hash = compute_sha256(zip_path)

    with open(sha_file, "w", encoding="utf-8") as f:
        f.write(f"{exe_hash}  KFMGTU_Tracker.exe\n")
        f.write(f"{zip_hash}  {zip_path.name}\n")

    print(f"[4/4] Готово! Дистрибутив успешно сформирован:")
    print(f" • Архив: {zip_path} ({zip_path.stat().st_size / (1024*1024):.2f} МБ)")
    print(f" • SHA-256 ZIP: {zip_hash}")
    print(f" • SHA-256 EXE: {exe_hash}")
    return zip_path


if __name__ == "__main__":
    create_release_package()
