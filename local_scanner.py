import logging
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set

from config import MAIN_DIR

logger = logging.getLogger("local_scanner")

REPORT_EXTENSIONS = {".docx", ".pdf", ".odt", ".rtf", ".md", ".txt"}
CODE_EXTENSIONS = {
    ".cpp", ".c", ".h", ".hpp", ".cs", ".py", ".asm", ".s",
    ".vhd", ".vhdl", ".sql", ".java", ".kt", ".html", ".css",
    ".js", ".ts", ".pas", ".dpr"
}
ARCHIVE_EXTENSIONS = {".zip", ".rar", ".7z", ".tar", ".gz"}
PROJECT_FILES = {"cmakelists.txt", "makefile", ".sln", ".vcxproj", ".csproj"}
EXCLUDED_DIRS = {
    '.vs', 'bin', 'obj', '.git', 'node_modules', '__pycache__',
    '.idea', '.vscode', 'temp', 'tmp', 'dist', 'build',
    'материалы и методички', 'extracted_imgs', 'extracted_img',
    'extracted_images', 'guide_images', 'pdf_pages'
}


@dataclass
class LocalFile:
    name: str
    path: str
    size: int
    modified_time: float
    is_report: bool = False
    is_code: bool = False


@dataclass
class LocalLabWork:
    folder_name: str
    folder_path: str
    files: List[LocalFile] = field(default_factory=list)
    has_report: bool = False
    has_code: bool = False
    is_done: bool = False  # True if has either a report or non-empty code file


@dataclass
class LocalCourseFolder:
    folder_name: str
    folder_path: str
    works: List[LocalLabWork] = field(default_factory=list)
    standalone_files: List[LocalFile] = field(default_factory=list)


class LocalScanner:
    """Scans the local student folder and discovers
    subjects, lab folders, reports, and code projects.
    """

    def __init__(self, root_dir: Optional[Path | str] = None):
        import config
        self.root_dir = Path(root_dir) if root_dir else Path(config.MAIN_DIR)

    def scan_file(self, file_path: Path) -> LocalFile:
        stat = file_path.stat()
        ext = file_path.suffix.lower()
        fname = file_path.name.lower()

        min_size = 50 if ext in {".md", ".txt"} else 500
        is_report = ext in REPORT_EXTENSIONS and stat.st_size >= min_size and not fname.startswith("~$")
        is_code = (ext in CODE_EXTENSIONS or fname in PROJECT_FILES) and stat.st_size > 0

        return LocalFile(
            name=file_path.name,
            path=str(file_path),
            size=stat.st_size,
            modified_time=stat.st_mtime,
            is_report=is_report,
            is_code=is_code,
        )

    def scan_entry(self, entry: os.DirEntry) -> LocalFile:
        """Создает LocalFile из os.DirEntry без дополнительных системных вызовов stat() на Windows."""
        fname = entry.name.lower()
        ext = os.path.splitext(fname)[1]
        try:
            st = entry.stat(follow_symlinks=False)
            size = st.st_size
            mtime = st.st_mtime
        except OSError:
            size = 0
            mtime = 0.0

        min_size = 50 if ext in {".md", ".txt"} else 500
        is_report = ext in REPORT_EXTENSIONS and size >= min_size and not fname.startswith("~$")
        is_code = (ext in CODE_EXTENSIONS or fname in PROJECT_FILES) and size > 0

        return LocalFile(
            name=entry.name,
            path=entry.path,
            size=size,
            modified_time=mtime,
            is_report=is_report,
            is_code=is_code,
        )

    def _collect_files_scandir(self, folder_path: Path) -> List[LocalFile]:
        """Рекурсивно собирает все значимые файлы в папке работы через быстрый os.scandir()."""
        collected: List[LocalFile] = []
        stack = [str(folder_path)]
        while stack:
            current_dir = stack.pop()
            try:
                with os.scandir(current_dir) as it:
                    for entry in it:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name.lower() not in EXCLUDED_DIRS:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            if not entry.name.startswith("~$"):
                                collected.append(self.scan_entry(entry))
            except OSError as e:
                logger.warning("Ошибка чтения директории %s: %s", current_dir, e)
                continue
        return collected

    def scan(self) -> Dict[str, LocalCourseFolder]:
        """Scans the root study directory using fast os.scandir().

        Structure expected (1 or 2 levels):
          Root/
            CourseName/
              Lab1/ (code, report)
              Lab2/
              StandaloneReport.docx
        """
        results: Dict[str, LocalCourseFolder] = {}

        if not self.root_dir.exists():
            logger.warning("Корневая папка не существует: %s", self.root_dir)
            return results

        # 1. Iterate top-level directories (Course candidates)
        try:
            with os.scandir(self.root_dir) as root_it:
                top_entries = list(root_it)
        except Exception as e:
            logger.error("Ошибка чтения корневой папки %s: %s", self.root_dir, e)
            return results

        for entry in top_entries:
            try:
                if not entry.is_dir(follow_symlinks=False) or entry.name.lower() in EXCLUDED_DIRS:
                    continue
            except OSError:
                continue

            course_folder = LocalCourseFolder(
                folder_name=entry.name,
                folder_path=entry.path,
            )

            # Look inside course folder
            try:
                with os.scandir(entry.path) as sub_it:
                    sub_entries = list(sub_it)
            except Exception as e:
                logger.error("Ошибка чтения папки курса %s: %s", entry.path, e)
                continue

            for sub in sub_entries:
                if sub.name.lower() in EXCLUDED_DIRS:
                    continue

                try:
                    if sub.is_dir(follow_symlinks=False):
                        lab_files = self._collect_files_scandir(Path(sub.path))
                        has_report = any(f.is_report for f in lab_files)
                        has_code = any(f.is_code for f in lab_files)
                        is_done = has_report or has_code

                        course_folder.works.append(
                            LocalLabWork(
                                folder_name=sub.name,
                                folder_path=sub.path,
                                files=lab_files,
                                has_report=has_report,
                                has_code=has_code,
                                is_done=is_done,
                            )
                        )
                    elif sub.is_file(follow_symlinks=False):
                        if not sub.name.startswith("~$"):
                            course_folder.standalone_files.append(self.scan_entry(sub))
                except Exception as e:
                    logger.warning("Ошибка чтения элемента %s: %s", sub.path, e)

            results[entry.name.lower()] = course_folder

        logger.info("Просканирована папка %s: найдено предметов: %d", self.root_dir, len(results))
        return results

    def scan_all(self) -> List[LocalCourseFolder]:
        """Возвращает список просканированных папок предметов."""
        return list(self.scan().values())


if __name__ == "__main__":
    scanner = LocalScanner()
    res = scanner.scan()
    print("Найдено локальных папок с предметами:", len(res))
    for name, cfolder in res.items():
        print(f"Предмет: {cfolder.folder_name} (Работ: {len(cfolder.works)})")
