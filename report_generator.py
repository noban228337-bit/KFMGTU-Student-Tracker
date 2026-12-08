"""
Модуль генерации академических отчётов МГТУ им. Н.Э. Баумана (КФ, кафедра ИУК5)
на основе навыка bmstu-report-generator (SKILL.md + scripts/build_report.py).
Формирует документы в форматах DOCX и PDF со строгим соответствием титульного листа
(шаблон ООП_Пр1 / bmstu_template_base.docx) и структуры 2-го курса.
"""

import datetime
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import docx
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Inches, Pt

import config
from execution_capture import render_console_screenshot

logger = logging.getLogger("report_generator")


# =============================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ СКИЛЛА bmstu-report-generator (build_report.py)
# =============================================================================

def set_cell_margins(cell, top: int = 100, bottom: int = 100, left: int = 150, right: int = 150):
    """Устанавливает внутренние отступы ячейки таблицы (в dxa)."""
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for m, val in [("top", top), ("bottom", bottom), ("left", left), ("right", right)]:
        node = OxmlElement(f"w:{m}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def set_cell_shading(cell, color_hex: str = "F8F9FA"):
    """Устанавливает заливку фона ячейки таблицы (#F8F9FA по стандарту скилла)."""
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{color_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def set_cell_borders(cell, color_hex: str = "D0D5DD"):
    """Устанавливает рамки ячейки листинга с акцентной левой полосой #2B579A."""
    borders = parse_xml(
        f"""
        <w:tcBorders {nsdecls("w")}>
            <w:top w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>
            <w:left w:val="single" w:sz="12" w:space="0" w:color="2B579A"/>
            <w:bottom w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>
            <w:right w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>
        </w:tcBorders>
        """
    )
    cell._tc.get_or_add_tcPr().append(borders)


def add_body_p(
    doc,
    text: str,
    bold_prefix: str = "",
    italic: bool = False,
    size: float = 14,
    space_after: float = 6,
):
    """Добавляет абзац основного текста Times New Roman 14pt, интервал 1.15, отступ 1.25 см (Inches(0.49))."""
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.first_line_indent = Inches(0.49)
    p.paragraph_format.line_spacing = 1.15
    p.paragraph_format.space_after = Pt(space_after)
    if bold_prefix:
        r_pre = p.add_run(bold_prefix)
        r_pre.font.name = "Times New Roman"
        r_pre.font.size = Pt(size)
        r_pre.font.bold = True
        rPr = r_pre._r.get_or_add_rPr()
        rPr.append(
            parse_xml(f'<w:rFonts {nsdecls("w")} w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>')
        )
    run = p.add_run(text)
    run.font.name = "Times New Roman"
    run.font.size = Pt(size)
    run.font.italic = italic
    rPr2 = run._r.get_or_add_rPr()
    rPr2.append(
        parse_xml(f'<w:rFonts {nsdecls("w")} w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>')
    )
    return p


def add_body_heading(doc, text: str, level: int = 1):
    """Добавляет жирный заголовок раздела отчёта Times New Roman 14pt bold."""
    p = doc.add_paragraph()
    p.paragraph_format.line_spacing = 1.15
    p.paragraph_format.space_before = Pt(12 if level == 1 else 8)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.first_line_indent = Cm(0)
    run = p.add_run(text)
    run.font.name = "Times New Roman"
    run.font.size = Pt(14)
    run.font.bold = True
    rPr = run._r.get_or_add_rPr()
    rPr.append(
        parse_xml(f'<w:rFonts {nsdecls("w")} w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>')
    )
    return p


def add_code_listing(doc, code_text: str):
    """Добавляет блок кода или консольного протокола в таблице с фоном #F8F9FA и шрифтом Consolas 9.5pt."""
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = table.cell(0, 0)
    set_cell_margins(cell, top=120, bottom=120, left=180, right=180)
    set_cell_shading(cell, "F8F9FA")
    set_cell_borders(cell, "D0D5DD")
    p = cell.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.line_spacing = 1.0
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    run = p.add_run(code_text.strip())
    run.font.name = "Consolas"
    run.font.size = Pt(9.5)
    rPr = run._r.get_or_add_rPr()
    rPr.append(
        parse_xml(f'<w:rFonts {nsdecls("w")} w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>')
    )
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(4)
    return table


def format_teacher_short(raw_name: str) -> str:
    """Приводит ФИО преподавателя к формату 'Фамилия И. О.' согласно SKILL.md."""
    if not raw_name:
        return ""
    cleaned = raw_name.strip()
    if cleaned.lower() in ("преподаватель", "не указан", "-", "нет"):
        return ""
    # Если уже в формате 'Фамилия И. О.' или 'Фамилия И.О.'
    m_init = re.match(r"^([А-ЯЁA-Z][а-яёa-z\-]+)\s+([А-ЯЁA-Z])\.\s*([А-ЯЁA-Z])\.$", cleaned)
    if m_init:
        last, f_i, m_i = m_init.groups()
        return f"{last} {f_i}. {m_i}."
    # Если полное ФИО 'Фамилия Имя Отчество'
    parts = [p for p in re.split(r"\s+", cleaned) if p]
    if len(parts) >= 3 and not parts[1].endswith("."):
        return f"{parts[0]} {parts[1][0].upper()}. {parts[2][0].upper()}."
    if len(parts) == 2 and not parts[1].endswith("."):
        return f"{parts[0]} {parts[1][0].upper()}."
    return cleaned


def get_teacher_from_subject_dir(subject_dir: Optional[Union[str, Path]]) -> str:
    """
    Считывает преподавателя из Общее.txt / ОБщее.txt в папке дисциплины (или родительской папке)
    и возвращает формат 'Фамилия И. О.' (SKILL.md Раздел 1).
    """
    if not subject_dir:
        return ""
    base = Path(subject_dir)
    search_dirs = [base]
    if base.parent and base.parent != base:
        search_dirs.append(base.parent)

    for d in search_dirs:
        if not d.exists() or not d.is_dir():
            continue
        for fname in ["Общее.txt", "ОБщее.txt", "общее.txt"]:
            fpath = d / fname
            if fpath.exists():
                try:
                    content = fpath.read_text(encoding="utf-8", errors="replace")
                    m = re.search(r"Преподаватель:\s*(\S+)\s+(\S+)\s+(\S+)", content)
                    if m:
                        last, first, mid = m.groups()
                        return f"{last} {first[0]}. {mid[0]}."
                    m2 = re.search(r"Преподаватель:\s*(\S+)\s+(\S+)", content)
                    if m2:
                        last, first = m2.groups()
                        return f"{last} {first[0]}."
                except Exception:
                    pass
    return ""


def parse_work_type_and_number(work_title: str) -> Tuple[str, str]:
    """Извлекает тип работы ('Лабораторная работа' или 'Практическая работа') и её номер из названия."""
    wt_low = (work_title or "").lower()
    if any(k in wt_low for k in ("практ", "пз", "пр", "семинар")):
        w_type = "Практическая работа"
    elif any(k in wt_low for k in ("дом", "дз")):
        w_type = "Домашняя работа"
    elif any(k in wt_low for k in ("расчет", "ргр")):
        w_type = "Расчетное задание"
    else:
        w_type = "Лабораторная работа"

    m = re.search(r"№?\s*(\d+)", work_title or "")
    w_num = m.group(1) if m else "1"
    return w_type, w_num


def get_bmstu_logo_path() -> Optional[Path]:
    """Ищет официальную эмблему КФ МГТУ (assets/bmstu_logo.jpg)."""
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "assets" / "bmstu_logo.jpg")
        candidates.append(Path(sys._MEIPASS) / "bmstu_logo.jpg")
    candidates.append(Path(__file__).parent / "assets" / "bmstu_logo.jpg")
    candidates.append(Path(os.getcwd()) / "assets" / "bmstu_logo.jpg")

    for c in candidates:
        if c.exists():
            return c
    return None


def get_bmstu_template_docx_path() -> Optional[Path]:
    """
    Возвращает путь к эталонному шаблону титульного листа bmstu-report-generator
    (сконвертированный ООП_Пр1.odt -> assets/bmstu_template_base.docx).
    """
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "assets" / "bmstu_template_base.docx")
    candidates.append(Path(__file__).parent / "assets" / "bmstu_template_base.docx")
    candidates.append(Path(os.getcwd()) / "assets" / "bmstu_template_base.docx")

    for c in candidates:
        if c.exists():
            return c
    return None


def prepare_doc_from_oop(
    template_docx_path: Union[str, Path],
    work_title: str,
    topic: str,
    variant: Optional[str] = None,
    teacher_name: Optional[str] = None,
    student_group: str = "",
    student_fio: str = "",
    city: str = "Калуга",
    year: Optional[int] = None,
) -> docx.Document:
    """
    Формирует документ и титульный лист строго по стандарту КФ МГТУ им. Н.Э. Баумана:
    - Заголовок работы: ПРАКТИЧЕСКАЯ РАБОТА №<X> или ЛАБОРАТОРНАЯ РАБОТА №<X> (18pt bold, по центру)
    - НИКОГДА НЕ ПИСАТЬ СЛОВО «ОТЧЕТ» НА ТИТУЛЬНИКЕ!
    - Вариант: Вариант №<N> (18pt, по центру)
    - Тема: ТЕМА: <Тема работы> (16pt bold, слева)
    - Таблица исполнителя: группа и Ф.И.О. студента из профиля, преподаватель из Общее.txt или метаданных
    """
    doc = docx.Document(str(template_docx_path))
    body = doc._body._element

    # 1. Заголовок работы (ПРАКТИЧЕСКАЯ РАБОТА №X или ЛАБОРАТОРНАЯ РАБОТА №X)
    p_title = doc.paragraphs[10]
    p_title.text = ""
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_t = p_title.add_run(work_title)
    r_t.font.name = "Times New Roman"
    r_t.font.size = Pt(18)
    r_t.font.bold = True

    # 2. Вариант
    p_var = doc.paragraphs[11]
    p_var.text = ""
    p_var.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if variant:
        clean_var = str(variant).lstrip("№").strip()
        r_v = p_var.add_run(f"Вариант №{clean_var}")
        r_v.font.name = "Times New Roman"
        r_v.font.size = Pt(18)

    # 3. Тема
    p_topic = doc.paragraphs[15]
    p_topic.text = ""
    p_topic.alignment = WD_ALIGN_PARAGRAPH.LEFT
    r_top = p_topic.add_run(f"ТЕМА: {topic}")
    r_top.font.name = "Times New Roman"
    r_top.font.size = Pt(16)
    r_top.font.bold = True

    # 4. Обновление таблицы с исполнителем и преподавателем
    tbl = doc.tables[1]
    grp = (student_group or config.STUDENT_GROUP or "ИУК5-11Б").strip()
    tbl.rows[0].cells[0].paragraphs[0].text = f"Выполнил: студент гр.    {grp}"

    c_student = tbl.rows[0].cells[1]
    fio_short = format_teacher_short(student_fio or config.STUDENT_NAME) or "Студент"
    c_student.paragraphs[0].text = f"_________________ ({fio_short} )"

    c_teacher = tbl.rows[1].cells[1]
    teacher_short = format_teacher_short(teacher_name or "")
    if teacher_short:
        c_teacher.paragraphs[0].text = f"_________________ ({teacher_short} )"
    else:
        c_teacher.paragraphs[0].text = "_________________ (                              )"
    if len(c_teacher.paragraphs) > 1:
        p_sub = c_teacher.paragraphs[1]
        p_sub.text = ""
        r_sub = p_sub.add_run("                  (Подпись)                                    (Ф.И.О.)")
        r_sub.font.name = "Times New Roman"
        r_sub.font.size = Pt(9)

    # Город и год (p[24])
    year_val = year or datetime.datetime.now().year
    if len(doc.paragraphs) > 24:
        p_city = doc.paragraphs[24]
        p_city.text = ""
        p_city.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_c = p_city.add_run(f"{city} , {year_val} г.")
        r_c.font.name = "Times New Roman"
        r_c.font.size = Pt(14)

    # 5. Очистка старого тела отчета (после титульного листа)
    sectPr = body.xpath("w:sectPr")
    sectPr_elem = sectPr[0] if sectPr else None
    while len(body) > 29:
        last_elem = body[-1]
        if last_elem == sectPr_elem:
            if len(body) > 30:
                body.remove(body[-2])
            else:
                break
        else:
            body.remove(last_elem)

    return doc


def export_docx_to_pdf(docx_path: Union[str, Path], pdf_path: Optional[Union[str, Path]] = None) -> Optional[Path]:
    """
    Экспортирует сформированный .docx отчёт в формат .pdf с помощью MS Word COM (SKILL.md Шаг 3).
    Если MS Word недоступен, безопасно возвращает None.
    """
    src = Path(docx_path).resolve()
    if not src.exists():
        return None
    dst = Path(pdf_path).resolve() if pdf_path else src.with_suffix(".pdf")

    src_ps = str(src).replace("'", "''")
    dst_ps = str(dst).replace("'", "''")

    ps_script = (
        "$ErrorActionPreference = 'Stop'\n"
        "$w = New-Object -ComObject Word.Application\n"
        "try {\n"
        "  $w.Visible = $false\n"
        "  $w.DisplayAlerts = 0\n"
        f"  $doc = $w.Documents.Open('{src_ps}')\n"
        f"  $doc.SaveAs([ref]'{dst_ps}', [ref]17)\n"
        "  $doc.Close($false)\n"
        "} finally {\n"
        "  $w.Quit()\n"
        "}\n"
    )
    try:
        run_kwargs: Dict[str, Any] = {
            "capture_output": True,
            "timeout": 25,
        }
        if os.name == "nt":
            run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            **run_kwargs,
        )
        if res.returncode == 0 and dst.exists():
            logger.info("PDF-версия отчёта успешно создана: %s", dst)
            return dst
    except Exception as e:
        logger.debug("Экспорт в PDF через Word COM пропущен: %s", e)
    return None


# =============================================================================
# МОДЕЛЬ ДАННЫХ И ПОСТРОИТЕЛЬ ОТЧЁТА (GostReportBuilder)
# =============================================================================

@dataclass
class ReportMetadata:
    discipline: str = "Объектно-ориентированное программирование"
    work_type: str = "Лабораторная работа"  # 'Лабораторная работа' или 'Практическая работа'
    work_number: str = "1"
    theme: str = ""
    faculty: str = "ИУК «Информатика и управление»"
    department: str = "ИУК5 «Системы обработки информации»"
    group: str = ""
    student_fio: str = ""
    teacher_fio: str = ""
    variant: Optional[str] = None
    year: int = field(default_factory=lambda: datetime.datetime.now().year)
    city: str = "Калуга"
    objective: str = ""
    task_description: str = ""
    code_content: Optional[str] = None
    code_filename: Optional[str] = "Program.cs"
    output_text: Optional[str] = None
    output_image_path: Optional[Path] = None
    conclusions: str = ""
    control_questions: List[Dict[str, str]] = field(default_factory=list)
    subject_dir: Optional[Path] = None
    left_margin_cm: float = 3.0


class GostReportBuilder:
    """
    Генератор официальных отчётов для КФ МГТУ им. Н.Э. Баумана (кафедра ИУК5)
    строго по навыку bmstu-report-generator (SKILL.md).
    """

    def __init__(self, metadata: ReportMetadata):
        self.meta = metadata
        self.doc: Optional[docx.Document] = None
        self._title_built = False
        self._init_blank_or_template()

    def _resolve_work_heading_title(self) -> str:
        """Формирует заголовок работы в верхнем регистре без слова 'ОТЧЕТ' (SKILL.md Раздел 1)."""
        wt_low = (self.meta.work_type or "").lower()
        num = str(self.meta.work_number or "1").lstrip("№").strip() or "1"
        if any(k in wt_low for k in ("практ", "пз", "пр", "семинар")):
            return f"ПРАКТИЧЕСКАЯ РАБОТА №{num}"
        if any(k in wt_low for k in ("дом", "дз")):
            return f"ДОМАШНЯЯ РАБОТА №{num}"
        if any(k in wt_low for k in ("расчет", "ргр")):
            return f"РАСЧЕТНО-ГРАФИЧЕСКАЯ РАБОТА №{num}"
        return f"ЛАБОРАТОРНАЯ РАБОТА №{num}"

    def _resolve_teacher_name(self, target_dir: Optional[Path] = None) -> str:
        """Определяет ФИО преподавателя: сначала из Общее.txt в папке предмета, затем из метаданных."""
        search_dir = target_dir or self.meta.subject_dir
        if search_dir:
            from_file = get_teacher_from_subject_dir(search_dir)
            if from_file:
                return from_file
        return format_teacher_short(self.meta.teacher_fio)

    def _init_blank_or_template(self):
        """Инициализирует документ на базе эталонного шаблона bmstu_template_base.docx."""
        tpl_path = get_bmstu_template_docx_path()
        work_heading = self._resolve_work_heading_title()
        topic = (self.meta.theme or self.meta.discipline or "Выполнение работы").strip()
        teacher_short = self._resolve_teacher_name()

        if tpl_path and tpl_path.exists():
            try:
                self.doc = prepare_doc_from_oop(
                    tpl_path,
                    work_title=work_heading,
                    topic=topic,
                    variant=self.meta.variant,
                    teacher_name=teacher_short,
                    student_group=self.meta.group or config.STUDENT_GROUP,
                    student_fio=self.meta.student_fio or config.STUDENT_NAME,
                    city=self.meta.city or "Калуга",
                    year=self.meta.year or datetime.datetime.now().year,
                )
                self._title_built = True
                return
            except Exception as e:
                logger.warning("Не удалось загрузить шаблон %s (%s), создаём программно", tpl_path, e)

        self.doc = docx.Document()
        self._setup_page_margins()

    def _setup_page_margins(self):
        section = self.doc.sections[0]
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(self.meta.left_margin_cm)
        section.right_margin = Cm(1.5)
        section.different_first_page_header_footer = True

    def build_title_page(self):
        """
        Формирует титульный лист по стандарту bmstu-report-generator (SKILL.md):
        - Двухколоночная шапка с гербом МГТУ
        - ФАКУЛЬТЕТ _ИУК Информатика и управление»
        - КАФЕДРА  ИУК5  «Системы обработки информации»
        - ЛАБОРАТОРНАЯ РАБОТА №<X> / ПРАКТИЧЕСКАЯ РАБОТА №<X> (18pt bold, без слова ОТЧЕТ)
        - Вариант №<N> (18pt)
        - ТЕМА: <Тема> (16pt bold, слева)
        - Таблица исполнителя и проверяющего
        - Калуга , 2026 г.
        """
        if self._title_built:
            return

        tbl_header = self.doc.add_table(rows=1, cols=2)
        tbl_header.alignment = WD_TABLE_ALIGNMENT.CENTER
        tbl_header.autofit = False
        tblPr = tbl_header._tbl.tblPr
        tblPr.append(
            parse_xml(
                f'<w:tblBorders {nsdecls("w")}><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders>'
            )
        )
        logo_path = get_bmstu_logo_path()
        if logo_path and logo_path.exists():
            try:
                p_logo = tbl_header.cell(0, 0).paragraphs[0]
                p_logo.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p_logo.add_run().add_picture(str(logo_path), width=Cm(2.01), height=Cm(2.31))
            except Exception:
                pass

        cell_text = tbl_header.cell(0, 1)
        p_hdr = cell_text.paragraphs[0]
        p_hdr.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_hdr = p_hdr.add_run(
            "Министерство науки и высшего образования Российской Федерации\n"
            "Калужский филиал \nфедерального государственного автономного \n"
            "образовательного учреждения высшего образования\n"
            "«Московский государственный технический университет имени Н.Э. Баумана "
            "(национальный исследовательский университет)»\n(КФ МГТУ им. Н.Э. Баумана)"
        )
        r_hdr.font.name = "Times New Roman"
        r_hdr.font.size = Pt(10)

        p_fac = self.doc.add_paragraph(f"ФАКУЛЬТЕТ {self.meta.faculty}")
        p_fac.runs[0].font.name = "Times New Roman"
        p_fac.runs[0].font.size = Pt(14)

        p_dep = self.doc.add_paragraph(f"КАФЕДРА {self.meta.department}")
        p_dep.runs[0].font.name = "Times New Roman"
        p_dep.runs[0].font.size = Pt(14)

        p_title = self.doc.add_paragraph()
        p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_t = p_title.add_run(self._resolve_work_heading_title())
        r_t.font.name = "Times New Roman"
        r_t.font.size = Pt(18)
        r_t.font.bold = True

        if self.meta.variant:
            p_var = self.doc.add_paragraph()
            p_var.alignment = WD_ALIGN_PARAGRAPH.CENTER
            clean_var = str(self.meta.variant).lstrip("№").strip()
            r_v = p_var.add_run(f"Вариант №{clean_var}")
            r_v.font.name = "Times New Roman"
            r_v.font.size = Pt(18)

        p_top = self.doc.add_paragraph()
        p_top.alignment = WD_ALIGN_PARAGRAPH.LEFT
        r_top = p_top.add_run(f"ТЕМА: {self.meta.theme or self.meta.discipline}")
        r_top.font.name = "Times New Roman"
        r_top.font.size = Pt(16)
        r_top.font.bold = True

        tbl_sig = self.doc.add_table(rows=3, cols=2)
        tbl_sig.alignment = WD_TABLE_ALIGNMENT.CENTER
        tblPr_sig = tbl_sig._tbl.tblPr
        tblPr_sig.append(
            parse_xml(
                f'<w:tblBorders {nsdecls("w")}><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders>'
            )
        )
        grp = (self.meta.group or config.STUDENT_GROUP or "ИУК5-11Б").strip()
        fio_short = format_teacher_short(self.meta.student_fio or config.STUDENT_NAME) or "Студент"
        teacher_short = self._resolve_teacher_name()
        tbl_sig.cell(0, 0).paragraphs[0].text = f"Выполнил: студент гр.    {grp}"
        tbl_sig.cell(0, 1).paragraphs[0].text = f"_________________ ({fio_short} )"
        p_sub_st = tbl_sig.cell(0, 1).add_paragraph("                  (Подпись)                                    (Ф.И.О.)")
        p_sub_st.runs[0].font.name = "Times New Roman"
        p_sub_st.runs[0].font.size = Pt(9)

        tbl_sig.cell(1, 0).paragraphs[0].text = "Проверил:"
        tbl_sig.cell(1, 1).paragraphs[0].text = (
            f"_________________ ({teacher_short} )" if teacher_short else "_________________ (                              )"
        )
        p_sub_t = tbl_sig.cell(1, 1).add_paragraph("                  (Подпись)                                    (Ф.И.О.)")
        p_sub_t.runs[0].font.name = "Times New Roman"
        p_sub_t.runs[0].font.size = Pt(9)

        tbl_sig.cell(2, 0).paragraphs[0].text = "Результат зачтено (баллы):\nДата зачета (подпись):"

        p_city = self.doc.add_paragraph()
        p_city.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_c = p_city.add_run(f"{self.meta.city} , {self.meta.year} г.")
        r_c.font.name = "Times New Roman"
        r_c.font.size = Pt(14)

        try:
            self.doc.core_properties.author = ""
            self.doc.core_properties.last_modified_by = ""
        except Exception:
            pass

        self.doc.add_page_break()
        self._title_built = True

    def add_goal_section(self, objective_text: str):
        """1. Цель работы: — краткая цель (SKILL.md Раздел 2, п. 1)."""
        clean_obj = (objective_text or "").strip()
        clean_obj = re.sub(r"^Цель\s*(работы)?\s*:\s*", "", clean_obj, flags=re.IGNORECASE)
        add_body_p(self.doc, clean_obj, bold_prefix="Цель работы: ")

    def add_task_section(self, task_text: str):
        """2. Задачи: или Вариант задания (Вариант X): — условие задания из методички (SKILL.md Раздел 2, п. 2)."""
        clean_task = (task_text or "").strip()
        # Удаляем запрещённые/лишние блоки, если они пришли из старых схем
        clean_task = re.split(r"\n\s*Применяемые аппаратно-программные средства\s*:", clean_task)[0].strip()
        clean_task = re.split(r"\n\s*Ход выполнения работы\s*:", clean_task)[0].strip()
        clean_task = re.sub(r"^(Задачи|Задание|Постановка задачи)\s*:\s*", "", clean_task, flags=re.IGNORECASE)

        lines = [ln.strip() for ln in clean_task.splitlines() if ln.strip()]
        if self.meta.variant:
            clean_var = str(self.meta.variant).lstrip("№").strip()
            if len(lines) <= 2:
                add_body_p(self.doc, " ".join(lines), bold_prefix=f"Вариант задания (Вариант {clean_var}): ")
            else:
                add_body_p(self.doc, lines[0], bold_prefix=f"Вариант задания (Вариант {clean_var}): ")
                for ln in lines[1:]:
                    add_body_p(self.doc, ln)
        else:
            add_body_heading(self.doc, "Задачи:")
            for ln in lines:
                add_body_p(self.doc, ln)

    def add_code_section(self, code_text: str, filename: Optional[str] = None):
        """
        3. Листинг программы: — исходный код в таблице с серым фоном (#F8F9FA),
        шрифтом Consolas 9.5pt и одинарным интервалом (SKILL.md Раздел 2, п. 3).
        """
        file_blocks = re.split(r"(?m)^//\s*===\s*FILE:\s*(.+?)\s*===\s*$", code_text or "")
        if len(file_blocks) > 2:
            add_body_heading(self.doc, "Листинг программы:")
            listing_num = 1
            for idx in range(1, len(file_blocks), 2):
                f_title = file_blocks[idx].strip()
                f_body = (file_blocks[idx + 1] if idx + 1 < len(file_blocks) else "").strip()
                if not f_body:
                    continue
                add_body_p(
                    self.doc,
                    "",
                    bold_prefix=f"Листинг {listing_num}. Исходный код файла {f_title}:",
                    space_after=4,
                )
                add_code_listing(self.doc, f_body)
                listing_num += 1
        else:
            heading_txt = f"Листинг программы ({filename}):" if filename else "Листинг программы:"
            add_body_heading(self.doc, heading_txt)
            add_code_listing(self.doc, code_text or "")

    def add_result_section(self, output_text: Optional[str] = None, image_path: Optional[Path] = None):
        """
        4. Результаты работы программы: — текстовые протоколы консоли в блоке add_code_listing
        (SKILL.md Раздел 2, п. 4).
        """
        add_body_heading(self.doc, "Результаты работы программы:")
        if output_text and output_text.strip():
            add_code_listing(self.doc, output_text.strip())

        if image_path and Path(image_path).exists():
            p_img = self.doc.add_paragraph()
            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_img.paragraph_format.first_line_indent = Cm(0)
            p_img.paragraph_format.space_before = Pt(4.0)
            p_img.paragraph_format.space_after = Pt(6.0)
            p_img.add_run().add_picture(str(image_path), width=Cm(15.5))

    def add_control_questions_section(self, questions: List[Dict[str, str]]):
        """
        5. Контрольные вопросы: — подробные, качественные теоретические ответы
        на контрольные вопросы из методички к работе (SKILL.md Раздел 2, п. 5).
        """
        if not questions:
            return
        add_body_heading(self.doc, "Контрольные вопросы:")
        for idx, item in enumerate(questions, 1):
            q_txt = (item.get("question") if isinstance(item, dict) else getattr(item, "question", "")).strip()
            a_txt = (item.get("answer") if isinstance(item, dict) else getattr(item, "answer", "")).strip()
            if not q_txt and not a_txt:
                continue
            q_clean = re.sub(r"^\d+[\.\)]\s*", "", q_txt)
            add_body_p(self.doc, a_txt, bold_prefix=f"{idx}. {q_clean} ")

    def add_conclusion_section(self, conclusions_text: str):
        """6. Вывод: — резюме выполнения работы и освоенных навыков (SKILL.md Раздел 2, п. 6)."""
        clean_concl = (conclusions_text or "").strip()
        # Если в строку выводов были склеены контрольные вопросы, отделяем их в секцию 5
        if "Ответы на контрольные вопросы:" in clean_concl:
            parts = clean_concl.split("Ответы на контрольные вопросы:", 1)
            clean_concl = parts[0].strip()
            if not self.meta.control_questions and parts[1].strip():
                parsed_q = []
                for block in re.split(r"\n\s*Вопрос\s*\d+\s*:\s*", parts[1].strip()):
                    if not block.strip():
                        continue
                    if "\nОтвет:" in block:
                        q_p, a_p = block.split("\nОтвет:", 1)
                        parsed_q.append({"question": q_p.strip(), "answer": a_p.strip()})
                if parsed_q:
                    self.add_control_questions_section(parsed_q)

        clean_concl = re.sub(r"^Вывод(ы)?\s*:\s*", "", clean_concl, flags=re.IGNORECASE)
        add_body_p(self.doc, clean_concl, bold_prefix="Вывод: ")

    def build_full_report(self):
        """
        Собирает полный отчёт строго из 6 разделов по навыку bmstu-report-generator (SKILL.md):
        1. Цель работы:
        2. Задачи: / Вариант задания (Вариант X):
        3. Листинг программы:
        4. Результаты работы программы:
        5. Контрольные вопросы:
        6. Вывод:
        (Без 'Ход выполнения задания', 'Описание алгоритма программы', 'Инструкция по сборке и запуску').
        """
        self.build_title_page()

        # 1. Цель работы:
        obj_text = self.meta.objective or (
            f"Изучение принципов построения алгоритмов и практическое освоение методов "
            f"программирования по дисциплине «{self.meta.discipline}» на примере темы «{self.meta.theme or self.meta.work_type}»."
        )
        self.add_goal_section(obj_text)

        # 2. Задачи: / Вариант задания:
        task_text = self.meta.task_description or (
            f"Разработать программный модуль для решения поставленной практической задачи в соответствии "
            f"с выданным индивидуальным вариантом ({self.meta.variant or 'по списку группы'}). "
            f"Выполнить отладку и верификацию результатов работы программы."
        )
        self.add_task_section(task_text)

        # 3. Листинг программы:
        if self.meta.code_content:
            self.add_code_section(self.meta.code_content, self.meta.code_filename)

        # 4. Результаты работы программы:
        if self.meta.output_text or self.meta.output_image_path:
            self.add_result_section(self.meta.output_text, self.meta.output_image_path)

        # 5. Контрольные вопросы:
        if self.meta.control_questions:
            self.add_control_questions_section(self.meta.control_questions)

        # 6. Вывод:
        concl_text = self.meta.conclusions or (
            f"В ходе выполнения работы были сформированы и закреплены практические навыки решения задач "
            f"и разработки программных приложений по дисциплине «{self.meta.discipline}»."
        )
        self.add_conclusion_section(concl_text)

    def _sync_teacher_from_output_dir(self, out_path: Path):
        """Если в папке дисциплины есть Общее.txt, автоматически подставляет преподавателя на титульный лист."""
        try:
            teacher_from_dir = get_teacher_from_subject_dir(out_path.parent)
            if not teacher_from_dir:
                teacher_from_dir = format_teacher_short(self.meta.teacher_fio)
            if teacher_from_dir and len(self.doc.tables) >= 2:
                tbl = self.doc.tables[1]
                if len(tbl.rows) >= 2 and len(tbl.rows[1].cells) >= 2:
                    c_teacher = tbl.rows[1].cells[1]
                    c_teacher.paragraphs[0].text = f"_________________ ({teacher_from_dir} )"
        except Exception as e:
            logger.debug("Не удалось обновить ФИО преподавателя из Общее.txt: %s", e)

    def save(self, out_path: Path, export_pdf: bool = False) -> Path:
        """Сохраняет сформированный документ в файл .docx (и опционально .pdf)."""
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self._sync_teacher_from_output_dir(p)
        self.doc.save(str(p))
        logger.info("Отчет успешно сохранен в файл: %s (%d байт)", p, p.stat().st_size)
        if export_pdf:
            export_docx_to_pdf(p)
        return p

    def build(self, out_path: Path, export_pdf: bool = False) -> Path:
        """Собирает полный отчет по скиллу bmstu-report-generator и сохраняет его в .docx."""
        self.build_full_report()
        return self.save(out_path, export_pdf=export_pdf)


def generate_title_page_only(metadata: Union[ReportMetadata, Any], out_path: Path) -> Path:
    """Генерирует только титульный лист в отдельный файл .docx."""
    if hasattr(metadata, "to_report_metadata"):
        metadata = metadata.to_report_metadata()
    builder = GostReportBuilder(metadata)
    builder.build_title_page()
    return builder.save(out_path)


def generate_full_report(
    metadata: Union[ReportMetadata, Any],
    out_path: Path,
    export_pdf: bool = False,
) -> Path:
    """Генерирует полный структурированный отчет по навыку bmstu-report-generator в файл .docx (и опционально .pdf)."""
    if hasattr(metadata, "to_report_metadata"):
        metadata = metadata.to_report_metadata()
    builder = GostReportBuilder(metadata)
    builder.build_full_report()
    return builder.save(out_path, export_pdf=export_pdf)


def package_code_and_report_zip(
    project_dir: Path,
    report_docx_path: Optional[Path] = None,
    single_code_file: Optional[Path] = None,
) -> Path:
    """Упаковывает исходный код проекта (и опционально отчет .docx) в чистый ZIP-архив для Moodle."""
    import zipfile

    p1 = Path(project_dir)
    if p1.suffix.lower() == ".docx" and report_docx_path is not None:
        project_dir, report_docx_path = Path(report_docx_path), p1
    else:
        project_dir = p1
    project_dir.mkdir(parents=True, exist_ok=True)

    folder_label = project_dir.name if project_dir.name not in ("", ".") else "Работа"
    zip_path = project_dir / f"{folder_label}_Исходники.zip"

    ignored_dirs = {
        ".vs", "bin", "obj", "testresults", "__pycache__", ".git",
        "x64", "debug", "release", "extracted_imgs", "extracted_images", "pdf_pages",
    }
    allowed_exts = {
        ".cs", ".cpp", ".c", ".h", ".hpp", ".py", ".asm",
        ".sln", ".csproj", ".vcxproj", ".xaml", ".json", ".sql", ".cir", ".txt", ".md",
    }

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if single_code_file and Path(single_code_file).exists():
            scf = Path(single_code_file)
            zf.write(scf, arcname=scf.name)
        else:
            stack = [project_dir]
            while stack:
                cur = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        for entry in it:
                            if entry.is_dir(follow_symlinks=False):
                                if entry.name.lower() not in ignored_dirs:
                                    stack.append(Path(entry.path))
                            elif entry.is_file(follow_symlinks=False):
                                fp = Path(entry.path)
                                if fp.resolve() == zip_path.resolve():
                                    continue
                                if fp.suffix.lower() in allowed_exts:
                                    rel_arc = str(fp.relative_to(project_dir)).replace("\\", "/")
                                    zf.write(fp, arcname=rel_arc)
                except OSError:
                    continue

        if report_docx_path and Path(report_docx_path).exists():
            rdp = Path(report_docx_path)
            zf.write(rdp, arcname=rdp.name)

    logger.info("ZIP-архив исходников и отчета создан: %s", zip_path)
    return zip_path
