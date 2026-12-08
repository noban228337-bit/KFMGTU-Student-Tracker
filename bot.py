import asyncio
import functools
import html
import logging
from typing import Callable, List

import config
from backup_manager import BackupManager
from diff_engine import DiffEngine, SystemReport, WorkStatus

logger = logging.getLogger("telegram_bot")


def format_telegram_summary(report: SystemReport) -> str:
    lines = [
        "<b>КФ МГТУ им. Н.Э. Баумана</b>",
        "<b>Сводка по учебным работам:</b>\n",
        f"Активных курсов: <b>{report.total_courses}</b>",
        f"Всего заданий: <b>{report.total_assignments}</b>",
        f"[Сдано / Оценено]: <b>{report.total_submitted}</b>",
        f"[Сделано на ПК]: <b>{report.total_done_not_submitted}</b>",
        f"[Не сделано]: <b>{report.total_not_done}</b>",
    ]
    return "\n".join(lines)


def format_unsubmitted_works(report: SystemReport) -> str:
    lines = ["<b>Работы, которые еще не сданы:</b>\n"]
    count = 0
    for course in report.courses:
        unsubmitted = [
            it
            for it in course.items
            if it.status in (WorkStatus.NOT_DONE, WorkStatus.DONE_NOT_SUBMITTED)
        ]
        if not unsubmitted:
            continue
        c_name = html.escape(course.course_name)
        lines.append(f"<b>{c_name}</b>")
        for it in unsubmitted:
            count += 1
            icon = "[ГОТОВО НА ПК]" if it.status == WorkStatus.DONE_NOT_SUBMITTED else "[НЕ СДАНО]"
            due = (
                f" (Срок: {html.escape(it.due_date)})"
                if it.due_date and it.due_date != "-"
                else ""
            )
            title = html.escape(it.assignment_title)
            lines.append(f"  {icon} {title}{due}")
        lines.append("")

    if count == 0:
        return "<b>Все выложенные задания уже сданы.</b>"
    return "\n".join(lines)


def format_done_not_uploaded(report: SystemReport) -> str:
    lines = ["<b>Готово на ПК, но не загружено в Moodle:</b>\n"]
    count = 0
    for course in report.courses:
        items = [it for it in course.items if it.status == WorkStatus.DONE_NOT_SUBMITTED]
        if not items:
            continue
        c_name = html.escape(course.course_name)
        lines.append(f"<b>{c_name}</b>")
        for it in items:
            count += 1
            title = html.escape(it.assignment_title)
            folder = html.escape(it.local_folder_name or "")
            lines.append(f"  • {title} (Папка: <code>{folder}</code>)")
        lines.append("")

    if count == 0:
        return "Нет работ, которые готовы на компьютере, но не загружены на сайт."
    return "\n".join(lines)


def split_telegram_message(text: str, limit: int = 4000) -> List[str]:
    """Разбивает длинное HTML-сообщение по границам строк, не разрывая HTML-теги."""
    if len(text) <= limit:
        return [text]

    chunks: List[str] = []
    current_lines: List[str] = []
    current_len = 0

    for line in text.split("\n"):
        line_len = len(line)
        # Если одна строка сама по себе длиннее лимита, режем её как запасной вариант
        if line_len > limit:
            if current_lines:
                chunks.append("\n".join(current_lines))
                current_lines = []
                current_len = 0
            for i in range(0, line_len, limit):
                chunks.append(line[i : i + limit])
            continue

        added_len = line_len + (1 if current_lines else 0)
        if current_len + added_len > limit:
            chunks.append("\n".join(current_lines))
            current_lines = [line]
            current_len = line_len
        else:
            current_lines.append(line)
            current_len += added_len

    if current_lines:
        chunks.append("\n".join(current_lines))

    return chunks


def make_auth_decorator(allowed_chat_id_getter: Callable[[], str]):
    """Создаёт декоратор проверки владельца, совместимый с DI aiogram 3 (точная сигнатура message)."""

    def auth_required(handler):
        @functools.wraps(handler)
        async def wrapper(message):
            from_user = getattr(message, "from_user", None)
            user_id = str(from_user.id) if from_user is not None else ""
            username = getattr(from_user, "username", None) if from_user is not None else None
            allowed_id = str(allowed_chat_id_getter() or "").strip()
            if not allowed_id or user_id != allowed_id:
                logger.warning(
                    "Отклонен неавторизованный запрос от пользователя %s (@%s)",
                    user_id,
                    username,
                )
                await message.answer("⛔ Доступ запрещен. Этот бот настроен только для владельца.")
                return None
            return await handler(message)

        return wrapper

    return auth_required


async def _safe_delete(msg) -> None:
    try:
        await msg.delete()
    except Exception:
        pass


async def run_bot():
    token = (config.TELEGRAM_BOT_TOKEN or "").strip()
    if not token:
        print("\n" + "=" * 60)
        print("ТОКЕН ТЕЛЕГРАМ-БОТА НЕ НАЙДЕН В .env!")
        print("Чтобы включить Telegram-бота:")
        print("1. Откройте в Telegram бота @BotFather и создайте нового бота (/newbot).")
        print("2. Скопируйте полученный HTTP API Token.")
        print("3. Вставьте его в файл .env в строчку TELEGRAM_BOT_TOKEN=...")
        print("4. Укажите ваш TELEGRAM_CHAT_ID и перезапустите bot.py!")
        print("=" * 60 + "\n")
        return

    try:
        from aiogram import Bot, Dispatcher, F, types
        from aiogram.filters import Command
        from aiogram.utils.keyboard import ReplyKeyboardBuilder
    except ImportError:
        print(
            "Библиотека aiogram не установлена. Установите зависимости командой:\n"
            "  pip install -r requirements.txt\n"
            "или:\n"
            "  pip install aiogram>=3.0.0"
        )
        return

    bot = Bot(token=token)
    dp = Dispatcher()
    engine = DiffEngine()
    bm = BackupManager()

    auth_required = make_auth_decorator(lambda: config.TELEGRAM_CHAT_ID)

    def get_main_keyboard():
        builder = ReplyKeyboardBuilder()
        builder.button(text="Полная сводка")
        builder.button(text="Что нужно сделать?")
        builder.button(text="Готово (не сдано)")
        builder.button(text="Сделать бэкап")
        builder.button(text="Обновить статус")
        builder.adjust(2, 2, 1)
        return builder.as_markup(resize_keyboard=True)

    @dp.message(Command("start"))
    @auth_required
    async def cmd_start(message: types.Message):
        fname = html.escape((message.from_user.first_name if message.from_user else None) or "студент")
        await message.answer(
            f"Здравствуйте, {fname}!\n"
            "Трекер учебных работ КФ МГТУ им. Н.Э. Баумана.\n"
            "Мониторинг Moodle, проверка локальных файлов и резервное копирование.\n\n"
            "Выберите команду:",
            reply_markup=get_main_keyboard(),
            parse_mode="HTML",
        )

    @dp.message(F.text == "Полная сводка")
    @dp.message(Command("status"))
    @auth_required
    async def cmd_summary(message: types.Message):
        wait_msg = await message.answer("Сбор актуальных данных...")
        try:
            report = await asyncio.to_thread(engine.generate_report, filter_by_schedule=True)
            text = format_telegram_summary(report)
            await message.answer(text, parse_mode="HTML")
        except Exception as e:
            logger.exception("Ошибка при формировании сводки: %s", e)
            await message.answer(f"Ошибка при получении данных: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
        finally:
            await _safe_delete(wait_msg)

    @dp.message(F.text == "Что нужно сделать?")
    @dp.message(Command("todo"))
    @auth_required
    async def cmd_todo(message: types.Message):
        wait_msg = await message.answer("Анализ несданных работ...")
        try:
            report = await asyncio.to_thread(engine.generate_report, filter_by_schedule=True)
            text = format_unsubmitted_works(report)
            for part in split_telegram_message(text):
                await message.answer(part, parse_mode="HTML")
        except Exception as e:
            logger.exception("Ошибка при получении списка несданных работ: %s", e)
            await message.answer(f"Ошибка при анализе работ: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
        finally:
            await _safe_delete(wait_msg)

    @dp.message(F.text == "Готово (не сдано)")
    @auth_required
    async def cmd_done_local(message: types.Message):
        wait_msg = await message.answer("Проверка локальных файлов...")
        try:
            report = await asyncio.to_thread(engine.generate_report, filter_by_schedule=True)
            text = format_done_not_uploaded(report)
            for part in split_telegram_message(text):
                await message.answer(part, parse_mode="HTML")
        except Exception as e:
            logger.exception("Ошибка при проверке локальных файлов: %s", e)
            await message.answer(f"Ошибка проверки локальных файлов: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
        finally:
            await _safe_delete(wait_msg)

    @dp.message(F.text == "Сделать бэкап")
    @dp.message(Command("backup"))
    @auth_required
    async def cmd_backup(message: types.Message):
        wait_msg = await message.answer("Синхронизация в резервную папку...")
        try:
            stats = await asyncio.to_thread(bm.sync)
            await message.answer(
                "<b>Резервное копирование завершено</b>\n"
                f"Просканировано: <b>{stats['scanned']}</b> файлов\n"
                f"Скопировано: <b>{stats['copied']}</b> файлов\n"
                f"Без изменений: <b>{stats['skipped']}</b> файлов",
                parse_mode="HTML",
            )
        except Exception as e:
            logger.exception("Ошибка резервного копирования: %s", e)
            await message.answer(f"Ошибка резервного копирования: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
        finally:
            await _safe_delete(wait_msg)

    @dp.message(F.text == "Обновить статус")
    @auth_required
    async def cmd_refresh(message: types.Message):
        wait_msg = await message.answer("Обновление данных...")
        try:
            report = await asyncio.to_thread(engine.generate_report, filter_by_schedule=True)
            summary = format_telegram_summary(report)
            await message.answer(f"Данные обновлены.\n\n{summary}", parse_mode="HTML")
        except Exception as e:
            logger.exception("Ошибка обновления статуса: %s", e)
            await message.answer(f"Ошибка обновления данных: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
        finally:
            await _safe_delete(wait_msg)

    print("Telegram-бот успешно запущен и ожидает сообщений!")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(run_bot())
