import sys
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from backup_manager import BackupManager
from diff_engine import DiffEngine, WorkStatus

# Ensure UTF-8 output on Windows console
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

console = Console()


def print_cli_report(sync_backup: bool = True):
    console.print(
        Panel.fit(
            "[bold cyan]КФ МГТУ им. Н.Э. Баумана[/bold cyan] — [bold green]Анализатор студенческих работ[/bold green]\n"
            "[dim]Сверка портала e-learning.bmstu.ru с локальным диском[/dim]",
            border_style="bright_blue",
        )
    )

    # 1. Резервное копирование (если включено)
    if sync_backup:
        bm = BackupManager()
        with console.status(f"[yellow]Синхронизация с резервной папкой {bm.target_dir}...[/yellow]"):
            b_stats = bm.sync()
        if b_stats.get("copied", 0) > 0:
            console.print(
                f"[green][OK] Резервная копия обновлена:[/green] скопировано [bold]{b_stats['copied']}[/bold] новых файлов в [dim]{b_stats['target_dir']}[/dim]"
            )
        else:
            console.print(
                f"[dim][OK] Резервная копия актуальна (проверено {b_stats.get('scanned', 0)} файлов в {b_stats['target_dir']})[/dim]"
            )

    # 2. Анализ Moodle vs ПК с фильтрацией по расписанию LKS
    with console.status("[cyan]Сбор данных с сайта Moodle, сверка с расписанием LKS и сканирование диска...[/cyan]"):
        engine = DiffEngine()
        report = engine.generate_report(filter_by_schedule=True)

    # 3. Карточка статистики
    summary_table = Table.grid(padding=(0, 2))
    summary_table.add_column(style="bold")
    summary_table.add_column()

    summary_table.add_row("Активных предметов с заданиями:", f"[bold cyan]{report.total_courses}[/bold cyan]")
    summary_table.add_row("Всего заданий на портале:", f"[bold]{report.total_assignments}[/bold]")
    summary_table.add_row("Сдано / Оценено:", f"[bold green]{report.total_submitted}[/bold green]")
    summary_table.add_row("Готово на ПК, но НЕ сдано:", f"[bold yellow]{report.total_done_not_submitted}[/bold yellow]")
    summary_table.add_row("Не сделано:", f"[bold red]{report.total_not_done}[/bold red]")

    console.print(
        Panel(
            summary_table,
            title="[bold]СВОДКА ВЫПОЛНЕНИЯ РАБОТ[/bold]",
            border_style="bright_cyan",
        )
    )

    # 4. Подробные таблицы по каждому предмету
    for course in report.courses:
        title_text = f"[bold]{course.course_name}[/bold]"
        if course.local_folder_matched:
            title_text += f"  [dim]Папка на ПК: {course.local_folder_matched}[/dim]"
        else:
            title_text += "  [red](Папка на ПК не найдена!)[/red]"

        if course.teachers:
            title_text += f"\n[dim]Преподаватели: {', '.join(course.teachers)}[/dim]"

        c_table = Table(
            title=title_text,
            title_justify="left",
            header_style="bold magenta",
            border_style="dim",
            expand=True,
        )
        c_table.add_column("Задание", style="bold", ratio=4)
        c_table.add_column("Дедлайн", justify="center", ratio=2)
        c_table.add_column("Статус", justify="center", ratio=3)
        c_table.add_column("Оценка", justify="center", ratio=1)
        c_table.add_column("Файлы на ПК", ratio=2)

        for item in course.items:
            # Цветной бейдж статуса
            if item.status == WorkStatus.GRADED:
                st_badge = f"[green]Оценено[/green]"
            elif item.status == WorkStatus.SUBMITTED:
                st_badge = f"[cyan]Сдано[/cyan]"
            elif item.status == WorkStatus.DONE_NOT_SUBMITTED:
                st_badge = f"[bold yellow]СДЕЛАНО (НЕ СДАНО!)[/bold yellow]"
            else:
                st_badge = f"[red]Не сделано[/red]"

            # Информация о файлах
            local_info = []
            if item.has_report:
                local_info.append("Отчет")
            if item.has_code:
                local_info.append("Код")
            local_str = ", ".join(local_info) if local_info else "[dim]-[/dim]"

            c_table.add_row(
                item.assignment_title,
                item.due_date if item.due_date != "-" else "[dim]-[/dim]",
                st_badge,
                f"[bold green]{item.grade}[/bold green]" if item.grade != "-" else "[dim]-[/dim]",
                local_str,
            )

        console.print(c_table)
        console.print()

    if report.local_orphan_folders:
        console.print(
            Panel(
                f"[dim]Найдены папки на диске, не привязанные к активным курсам:[/dim] {', '.join(report.local_orphan_folders)}",
                border_style="dim",
            )
        )


if __name__ == "__main__":
    print_cli_report()
