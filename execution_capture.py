import logging
import os
import subprocess
import sys
import time
import shlex
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from PIL import Image, ImageDraw, ImageFont, ImageGrab

logger = logging.getLogger("execution_capture")


def run_command_and_capture(
    cmd: Union[str, List[str]], cwd: Optional[Path] = None, timeout: int = 15
) -> Dict[str, Any]:
    """Выполняет команду компиляции или запуска программы и перехватывает консольный вывод."""
    start_time = time.time()
    try:
        if isinstance(cmd, str):
            cmd_args = shlex.split(cmd, posix=False)
        else:
            cmd_args = list(cmd)
        proc = subprocess.run(
            cmd_args,
            cwd=str(cwd) if cwd else None,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
        elapsed = round(time.time() - start_time, 3)
        stdout = proc.stdout.strip()
        stderr = proc.stderr.strip()
        combined = stdout
        if stderr:
            combined = f"{stdout}\n[ОШИБКИ / ПРЕДУПРЕЖДЕНИЯ]:\n{stderr}" if stdout else stderr

        return {
            "success": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "combined": combined,
            "elapsed_sec": elapsed,
        }
    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "returncode": -1,
            "stdout": "",
            "stderr": f"Превышено время ожидания выполнения ({timeout} сек)",
            "combined": f"Ошибка: программа выполнялась дольше {timeout} секунд и была остановлена.",
            "elapsed_sec": timeout,
        }
    except Exception as e:
        return {
            "success": False,
            "returncode": -1,
            "stdout": "",
            "stderr": str(e),
            "combined": f"Ошибка запуска: {e}",
            "elapsed_sec": round(time.time() - start_time, 3),
        }


def render_console_screenshot(
    command_text: str,
    output_text: str,
    out_png_path: Path,
    cwd_display: str = r"PS C:\Projects\BMSTU>",
    title_text: str = "Администратор: Windows PowerShell",
) -> Path:
    """Генерирует стилизованное графическое изображение консоли терминала Windows (PNG)

    с заголовком окна, командной строкой и текстом результата работы программы.
    """
    out_path = Path(out_png_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Пытаемся найти системный моноширинный шрифт
    font = None
    font_bold = None
    for font_candidate in ["consola.ttf", "consolas.ttf", "cour.ttf", "arial.ttf"]:
        try:
            font = ImageFont.truetype(font_candidate, 14)
            font_bold = ImageFont.truetype(font_candidate, 14)
            break
        except Exception:
            continue
    if font is None:
        font = ImageFont.load_default()
        font_bold = font

    # Разбивка строк
    prompt_line = f"{cwd_display} {command_text}".strip()
    raw_lines = output_text.strip().split("\n")
    # Ограничение длины строк для аккуратного переноса
    max_chars = 95
    wrapped_lines: List[str] = [prompt_line]
    for l in raw_lines:
        if len(l) <= max_chars:
            wrapped_lines.append(l)
        else:
            # Мягкий перенос длинных строк
            for i in range(0, len(l), max_chars):
                wrapped_lines.append(l[i : i + max_chars])

    line_height = 22
    width = 860
    header_height = 36
    padding_bottom = 20
    content_height = len(wrapped_lines) * line_height
    total_height = header_height + content_height + padding_bottom

    # Фон консоли — глубокий темный цвет Windows Terminal (#0c0c0c)
    img = Image.new("RGB", (width, total_height), color="#0c0c0c")
    draw = ImageDraw.Draw(img)

    # 1. Шапка окна терминала
    draw.rectangle([(0, 0), (width, header_height)], fill="#1f1f1f")
    # Тонкая разделительная полоса
    draw.line([(0, header_height), (width, header_height)], fill="#333333", width=1)
    # Заголовок
    draw.text((16, 9), title_text, fill="#d4d4d4", font=font)

    # Кнопки управления окном (свернуть, развернуть, закрыть)
    btn_close_x = width - 42
    draw.text((width - 90, 8), "—", fill="#a0a0a0", font=font)
    draw.text((width - 62, 8), "□", fill="#a0a0a0", font=font)
    draw.text((btn_close_x, 8), "✕", fill="#a0a0a0", font=font)

    # 2. Отрисовка текста
    y = header_height + 12
    for i, line in enumerate(wrapped_lines):
        if i == 0:
            # Первая строка с приглашением команды — подсвечиваем желтым/голубым
            draw.text((16, y), line, fill="#38bdf8", font=font_bold)
        else:
            # Обычный текст вывода программы
            color = "#f8fafc"
            if "[ошибк" in line.lower() or "error" in line.lower():
                color = "#f87171"
            elif "успешно" in line.lower() or "success" in line.lower():
                color = "#4ade80"
            draw.text((16, y), line, fill=color, font=font)
        y += line_height

    # Рамка вокруг всего скриншота
    draw.rectangle([(0, 0), (width - 1, total_height - 1)], outline="#334155", width=1)

    img.save(out_path, format="PNG", optimize=True)
    logger.info("Сгенерирован скриншот консоли: %s (%dx%d)", out_path, width, total_height)
    return out_path


def grab_clipboard_image(out_png_path: Path) -> Optional[Path]:
    """Извлекает изображение из буфера обмена Windows (сделанное через PrintScreen,

    Ножницы или Win+Shift+S) и сохраняет его как PNG.
    """
    try:
        img = ImageGrab.grabclipboard()
        if img is not None and isinstance(img, Image.Image):
            out_path = Path(out_png_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            # Конвертируем в RGB если RGBA для надежного сохранения
            if img.mode in ("RGBA", "P"):
                rgb_img = Image.new("RGB", img.size, (255, 255, 255))
                rgb_img.paste(img, mask=img.split()[-1] if img.mode == "RGBA" else None)
                rgb_img.save(out_path, format="PNG")
            else:
                img.save(out_path, format="PNG")
            logger.info("Изображение из буфера обмена сохранено в %s", out_path)
            return out_path
        return None
    except Exception as e:
        logger.warning("Не удалось извлечь изображение из буфера обмена: %s", e)
        return None


if __name__ == "__main__":
    test_out = Path("test_console.png")
    render_console_screenshot("dotnet run", "=== Программа запущена ===\nРезультат: 42\nУспешно!", test_out)
    print("Test screenshot generated:", test_out.exists())
