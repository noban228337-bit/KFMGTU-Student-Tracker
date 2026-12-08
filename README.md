<p align="center">
  <img src="assets/banner.svg" alt="BMSTU Student Tracker &amp; Report Generator" width="100%" />
</p>

# BMSTU Student Tracker & Report Generator

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-1c2128?style=flat-square&logo=python&logoColor=c9d1d9)
![Platform Windows / Cross-platform Core](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20Core-1c2128?style=flat-square)
![GUI CustomTkinter](https://img.shields.io/badge/GUI-CustomTkinter-1c2128?style=flat-square)
![License MIT](https://img.shields.io/badge/License-MIT-1c2128?style=flat-square)

Автоматизированная система мониторинга учебного портала КФ МГТУ им. Н.Э. Баумана (`e-learning.bmstu.ru` и `lks.bmstu.ru`), интеллектуального сопоставления заданий с локальными проектами студента, генерации отчётов по стандартам кафедры (DOCX / PDF) и резервного копирования учебных работ.

---

## Архитектура

```mermaid
flowchart LR
    SSO["SSO МГТУ (bmstu_auth.py)"] --> Moodle["MoodleParser (moodle_parser.py)"]
    SSO --> LKS["LKSScheduleClient (lks_schedule.py)"]
    Cal["AcademicCalendar"] --> Diff
    Moodle --> Diff["DiffEngine (diff_engine.py)"]
    LKS --> Diff
    Scanner["LocalScanner + SmartMatcher"] --> Diff
    Diff --> GUI["Desktop GUI (desktop_app.py)"]
    Diff --> CLI["CLI Dashboard (cli_report.py)"]
    Diff --> Bot["Telegram Bot (bot.py)"]
    GUI --> Report["ReportGenerator (DOCX / PDF / ZIP)"]
    GUI --> Backup["BackupManager (Sync + ZIP Rotation)"]
    Vault["Vault (Windows DPAPI / Fallback)"] --> SSO
```

---

## Ключевые возможности

### 1. Синхронизация с Moodle и ЛКС МГТУ
- **Единый вход через SSO МГТУ (`bmstu_auth.py`)**: автоматическая авторизация, сохранение cookies сессии, потокобезопасное фоновое продление и обход проблемных VPN-прокси.
- **Парсинг курсов, заданий, методичек и БРС (`moodle_parser.py`)**: многопоточный сбор дисциплин, статусов сдачи (*«Отправлено для оценивания»*, *«Ответ не представлен»*), дедлайнов, ведомостей БРС, комментариев преподавателей и пакетное скачивание методических указаний.
- **Интеграция с расписанием ЛКС (`lks_schedule.py`, `academic_calendar.py`)**: фильтрация дисциплин текущего семестра и автоматическое предложение перевода группы между семестрами (например, `ИУК5-31Б` → `ИУК5-41Б`).

### 2. Умный сопоставитель и локальный сканер (`smart_matcher.py`, `local_scanner.py`, `diff_engine.py`)
- Распознаёт студенческие сокращения и сленг дисциплин (`ООП`, `СП`, `ОЭ`, `ТИ`, `ИИППОС`, `ТСОИ`, `матан`, `ангем` и др.), а также транслитерацию и фамилии преподавателей.
- Определяет номера и типы работ (`лр1`, `лаб 1.1`, `пр2`, `рк1`, `дз2`) и проверяет наличие исходного кода и готового отчёта в каждой локальной папке.
- Вычисляет дифференциальный статус (`GRADED`, `SUBMITTED`, `DONE_NOT_SUBMITTED`, `NOT_DONE`) с поддержкой мгновенного кэша `Stale-While-Revalidate`.

### 3. Генератор отчётов по стандартам КФ МГТУ (`report_generator.py`, `report_schemas.py`, `execution_capture.py`)
- Программная сборка документов `.docx` и экспорт в `.pdf` (через MS Word COM на Windows) с валидацией структуры через `Pydantic v2`.
- Формирование титульного листа (герб МГТУ, факультет, кафедра, дисциплина, номер работы, вариант, тема, таблица исполнителя и преподавателя) и 6 обязательных разделов тела отчёта.
- Форматирование основного текста (`Times New Roman`, 14 пт) и многофайловых листингов кода (`Consolas`, 9.5 пт).
- Захват консольного вывода команд или изображений из буфера обмена, рендеринг стилизованного скриншота терминала и упаковка отчёта + исходников в `.zip`-архив для Moodle.

### 4. Безопасность и резервное копирование (`vault.py`, `backup_manager.py`)
- **Аппаратное шифрование Windows DPAPI**: логины, пароли и сессии шифруются с привязкой к текущей учётной записи Windows (`win32crypt`), с кроссплатформенным локальным fallback-режимом для Linux/macOS и CI.
- **Инкрементальный бэкап и ротация снимков**: дифференциальная синхронизация рабочей папки и создание компактных `.zip`-снимков (ротация по количеству и объёму с исключением сборочного мусора `.vs`, `bin`, `obj`, `Debug`, `Release`).

### 5. Три режима интерфейса + системный трей
- **Десктопное приложение (`desktop_app.py`)**: тёмный интерфейс на `CustomTkinter` с карточками курсов, модальной ведомостью БРС, просмотром условий и замечаний преподавателя, конструктором отчётов (`report_dialog.py`) и сворачиванием в системный трей (`pystray`).
- **Консольный дашборд (`cli_report.py`)**: табличная сводка статусов в терминале через `rich`.
- **Telegram-бот (`bot.py`)**: удалённая проверка сводки, дедлайнов, готовых локальных работ и запуск бэкапа на базе `aiogram 3` с ограничением доступа по `TELEGRAM_CHAT_ID`.

---

## Быстрый старт

### 1. Установка зависимостей
```powershell
pip install -r requirements.txt
```

### 2. Настройка окружения
Скопируйте шаблон [`.env.example`](.env.example) в `.env` (либо введите данные при первом запуске через графическое окно входа — они автоматически сохранятся в защищённое хранилище):
```powershell
Copy-Item .env.example .env
```

### 3. Запуск приложения
```powershell
py run.py --gui       # Графический интерфейс CustomTkinter (по умолчанию)
py run.py --cli       # Терминальный отчёт (Rich)
py run.py --bot       # Telegram-бот (aiogram 3)
py run.py --backup    # Инкрементальное резервное копирование
```

### 4. Сборка автономного `.exe` (Windows)
```powershell
py create_distribution.py
# или напрямую через PyInstaller:
pyinstaller KFMGTU_Tracker.spec --clean
```

---

## Тестирование

Все тесты изолированы от сети и боевого хранилища учётных данных и запускаются на Windows и Linux (GitHub Actions CI):

```powershell
py -m unittest discover -s tests -v
```

---

## Структура репозитория

| Файл / Папка | Назначение |
| :--- | :--- |
| [`run.py`](run.py) | Единая точка входа для запуска GUI, CLI, Telegram-бота и бэкапа |
| [`desktop_app.py`](desktop_app.py) | Главное окно десктопного приложения (`CustomTkinter` + трей `pystray`) |
| [`auth_dialog.py`](auth_dialog.py) | Модальное окно авторизации SSO и настройки рабочих папок |
| [`report_dialog.py`](report_dialog.py) | Диалог редактирования метаданных и сборки отчётов `.docx` / `.pdf` |
| [`report_generator.py`](report_generator.py) | Построитель отчётов DOCX/PDF по стандартам кафедры и ZIP-упаковщик |
| [`report_schemas.py`](report_schemas.py) | `Pydantic v2`-схемы валидации структуры отчёта |
| [`execution_capture.py`](execution_capture.py) | Запуск программ, захват буфера обмена и рендеринг скриншотов консоли |
| [`bmstu_auth.py`](bmstu_auth.py) | Клиент единой авторизации SSO МГТУ (`sso.bmstu.ru`) с автопродлением сессии |
| [`moodle_parser.py`](moodle_parser.py) | Многопоточный парсер курсов, заданий, ведомостей БРС и методичек Moodle |
| [`lks_schedule.py`](lks_schedule.py) | Клиент API расписания ЛКС (`lks.bmstu.ru`) с кэшированием дисциплин |
| [`academic_calendar.py`](academic_calendar.py) | Расчёт учебного года, чётности семестра и автоперевода учебной группы |
| [`local_scanner.py`](local_scanner.py) | Быстрый сканер локальной файловой системы (`os.scandir`) |
| [`smart_matcher.py`](smart_matcher.py) | Нечёткое сопоставление дисциплин, преподавателей и номеров работ |
| [`diff_engine.py`](diff_engine.py) | Сравнение состояния Moodle и локальных файлов (`Stale-While-Revalidate`) |
| [`backup_manager.py`](backup_manager.py) | Инкрементальное копирование и создание ротируемых `.zip`-снимков |
| [`vault.py`](vault.py) | Шифрование секретов через Windows DPAPI с кроссплатформенным fallback |
| [`config.py`](config.py) | Управление конфигурацией и путями проекта |
| [`cli_report.py`](cli_report.py) | Генератор табличного отчёта в консоли (`rich`) |
| [`bot.py`](bot.py) | Telegram-бот на `aiogram 3` для мобильного мониторинга работ |
| [`create_distribution.py`](create_distribution.py) | Скрипт сборки портативного дистрибутива и расчёта SHA-256 |
| [`KFMGTU_Tracker.spec`](KFMGTU_Tracker.spec) | Спецификация сборки `.exe` через `PyInstaller` |
| [`assets/bmstu_logo.jpg`](assets/bmstu_logo.jpg) | Герб МГТУ им. Н.Э. Баумана для титульного листа отчётов |
| [`tests/`](tests/) | Модульные, регрессионные и UI-тесты (`unittest`) |
| [`.github/workflows/ci.yml`](.github/workflows/ci.yml) | Автоматический CI-пайплайн (Ubuntu + Windows, Python 3.10 & 3.12) |

---

## Лицензия

Проект распространяется под лицензией [MIT](LICENSE).
