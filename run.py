import argparse
import sys


def main():
    parser = argparse.ArgumentParser(
        description="КФ МГТУ им. Н.Э. Баумана — Студенческий трекер учебных работ"
    )
    parser.add_argument(
        "--cli", action="store_true", help="Вывести красивый отчет в терминал"
    )
    parser.add_argument(
        "--gui", action="store_true", help="Запустить графическое десктоп-приложение"
    )
    parser.add_argument(
        "--bot", action="store_true", help="Запустить Telegram-бота"
    )
    parser.add_argument(
        "--backup", action="store_true", help="Выполнить инкрементальное резервное копирование"
    )

    args = parser.parse_args()

    if args.cli:
        from cli_report import print_cli_report
        print_cli_report()
    elif args.bot:
        import asyncio
        from bot import run_bot
        asyncio.run(run_bot())
    elif args.backup:
        from backup_manager import BackupManager
        bm = BackupManager()
        stats = bm.sync()
        print(f"Резервное копирование: скопировано {stats['copied']}, пропущено {stats['skipped']}, ошибок {stats['errors']}")
    else:
        # Default: launch Desktop GUI
        from desktop_app import StudentTrackerApp
        app = StudentTrackerApp()
        app.mainloop()


if __name__ == "__main__":
    main()
