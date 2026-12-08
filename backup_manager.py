import logging
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import config

logger = logging.getLogger("backup_manager")

IGNORED_DIRS = {
    ".vs", "bin", "obj", "debug", "release", "x64", "x86",
    ".idea", "node_modules", "__pycache__", ".git", ".vscode"
}
IGNORED_EXTS = {
    ".tmp", ".log", ".suo", ".user", ".pdb", ".ilk", ".obj", ".tlog", ".idb"
}


class BackupManager:
    """Manages safe, incremental backups from the main study directory
    to the secondary backup directory.
    """

    def __init__(self, source_dir: Optional[Path] = None, target_dir: Optional[Path] = None):
        self.source_dir = Path(config.MAIN_DIR if source_dir is None else source_dir)
        self.target_dir = Path(config.BACKUP_DIR if target_dir is None else target_dir)

    def sync(self) -> Dict[str, Any]:
        """Performs incremental synchronization from source to target.

        Only copies new or modified files. Never deletes existing files from backup.
        """
        stats = {
            "source_dir": str(self.source_dir),
            "target_dir": str(self.target_dir),
            "scanned": 0,
            "copied": 0,
            "skipped": 0,
            "errors": 0,
            "bytes_copied": 0,
            "details": [],
        }

        if not self.source_dir.exists():
            logger.error("Основная папка не существует: %s", self.source_dir)
            stats["error_message"] = f"Source directory {self.source_dir} does not exist"
            return stats

        self.target_dir.mkdir(parents=True, exist_ok=True)

        stack = [self.source_dir]
        while stack:
            current_dir = stack.pop()
            rel_path = current_dir.relative_to(self.source_dir)
            dest_folder = self.target_dir / rel_path
            dest_folder.mkdir(parents=True, exist_ok=True)

            try:
                with os.scandir(current_dir) as it:
                    entries = list(it)
            except OSError as e:
                logger.warning("Ошибка чтения директории %s: %s", current_dir, e)
                continue

            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name.lower() not in IGNORED_DIRS:
                            stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        if os.path.splitext(entry.name)[1].lower() in IGNORED_EXTS:
                            continue
                        stats["scanned"] += 1
                        src_file = Path(entry.path)
                        dest_file = dest_folder / entry.name

                        src_stat = entry.stat(follow_symlinks=False)
                        src_size = src_stat.st_size
                        src_mtime = src_stat.st_mtime

                        needs_copy = False
                        if not dest_file.exists():
                            needs_copy = True
                        else:
                            dest_stat = dest_file.stat()
                            if dest_stat.st_size != src_size or abs(dest_stat.st_mtime - src_mtime) > 1.0:
                                needs_copy = True

                        if needs_copy:
                            shutil.copy2(src_file, dest_file)
                            stats["copied"] += 1
                            stats["bytes_copied"] += src_size
                            stats["details"].append(f"Копирован: {rel_path / entry.name}")
                            logger.info("Скопирован в резервную копию: %s", rel_path / entry.name)
                        else:
                            stats["skipped"] += 1
                except Exception as e:
                    stats["errors"] += 1
                    logger.error("Ошибка при копировании файла %s: %s", entry.path, e)
                    stats["details"].append(f"Ошибка {rel_path / entry.name}: {e}")

        logger.info(
            "Синхронизация завершена: просканировано %d, скопировано %d, пропущено %d, ошибок %d",
            stats["scanned"],
            stats["copied"],
            stats["skipped"],
            stats["errors"],
        )
        return stats

    def get_backup_stats(self) -> Dict[str, Any]:
        """Возвращает статистику резервной папки и снимков через быстрый os.scandir()."""
        stats = {
            "synced_files_count": 0,
            "synced_size_bytes": 0,
            "snapshots_count": 0,
            "snapshots_size_bytes": 0,
        }
        if self.target_dir.exists():
            stack = [str(self.target_dir)]
            while stack:
                cur = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        for entry in it:
                            if entry.is_dir(follow_symlinks=False):
                                if entry.name.lower() != "snapshots":
                                    stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                stats["synced_files_count"] += 1
                                stats["synced_size_bytes"] += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue

            snap_dir = self.target_dir / "Snapshots"
            if snap_dir.exists():
                try:
                    with os.scandir(snap_dir) as it:
                        for entry in it:
                            if entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(".zip"):
                                stats["snapshots_count"] += 1
                                stats["snapshots_size_bytes"] += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    pass
        return stats

    def create_snapshot(self, max_archives: int = 3, max_total_mb: float = 300.0) -> Dict[str, Any]:
        """Создает компактный ZIP-снимок учебных работ с защитой от переполнения диска.

        - Исключает временные файлы сборки (bin, obj, .vs, Debug, Release).
        - Хранит не более max_archives (по умолчанию 3) самых свежих снимков.
        - Старые архивы автоматически удаляются, память не засоряется.
        """
        import datetime
        import zipfile

        if not self.source_dir.exists():
            raise FileNotFoundError(f"Исходная папка не существует: {self.source_dir}")

        snapshot_dir = self.target_dir / "Snapshots"
        snapshot_dir.mkdir(parents=True, exist_ok=True)

        now_str = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        zip_path = snapshot_dir / f"Snapshot_{now_str}.zip"

        ignored_dirs = {
            ".vs", "bin", "obj", "debug", "release", "x64", "x86",
            ".idea", "node_modules", "__pycache__", ".git"
        }
        ignored_exts = {
            ".tmp", ".log", ".suo", ".user", ".pdb", ".ilk", ".obj", ".tlog"
        }

        files_count = 0
        total_uncompressed = 0

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, dirs, files in os.walk(self.source_dir):
                # Исключаем каталоги временных файлов сред разработки
                dirs[:] = [d for d in dirs if d.lower() not in ignored_dirs]

                for f in files:
                    ext = Path(f).suffix.lower()
                    if ext in ignored_exts:
                        continue
                    full_path = Path(root) / f
                    rel_path = full_path.relative_to(self.source_dir)
                    try:
                        zf.write(full_path, arcname=str(rel_path))
                        files_count += 1
                        total_uncompressed += full_path.stat().st_size
                    except Exception as e:
                        logger.warning("Не удалось упаковать файл %s: %s", full_path, e)

        archive_size_bytes = zip_path.stat().st_size
        archive_size_mb = archive_size_bytes / (1024 * 1024)

        # --- RETENTION POLICY: Ротация архивов (защита памяти и диска) ---
        all_snapshots = sorted(
            snapshot_dir.glob("Snapshot_*.zip"),
            key=lambda p: p.stat().st_mtime,
            reverse=True  # Сначала самые новые
        )

        deleted_count = 0
        # 1. Лимит по количеству: оставляем только max_archives самых свежих снимков
        if len(all_snapshots) > max_archives:
            to_delete = all_snapshots[max_archives:]
            for old_archive in to_delete:
                try:
                    old_archive.unlink()
                    deleted_count += 1
                    logger.info("Удален старый архив для экономии места: %s", old_archive.name)
                except Exception as e:
                    logger.warning("Не удалось удалить старый архив %s: %s", old_archive, e)

        # 2. Лимит по объему: если суммарный размер превышает max_total_mb, удаляем самые старые (кроме самого свежего)
        current_snapshots = sorted(snapshot_dir.glob("Snapshot_*.zip"), key=lambda p: p.stat().st_mtime)
        while len(current_snapshots) > 1 and sum(p.stat().st_size for p in current_snapshots) / (1024 * 1024) > max_total_mb:
            oldest = current_snapshots.pop(0)
            try:
                oldest.unlink()
                deleted_count += 1
                logger.info("Удален архив по лимиту объема диска: %s", oldest.name)
            except Exception:
                break

        return {
            "snapshot_path": str(zip_path),
            "snapshot_name": zip_path.name,
            "files_packed": files_count,
            "archive_size_mb": round(archive_size_mb, 2),
            "old_archives_cleaned": deleted_count,
            "retained_archives_count": len(list(snapshot_dir.glob("Snapshot_*.zip"))),
        }


if __name__ == "__main__":
    bm = BackupManager()
    result = bm.sync()
    print("Результат синхронизации:", result)
