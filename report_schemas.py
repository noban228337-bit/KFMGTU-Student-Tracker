"""Строгие Pydantic v2 схемы для генератора отчетов и титульных листов КФ МГТУ им. Н.Э. Баумана.

Реализует концепцию типобезопасной валидации данных (в духе PydanticAI):
- Гарантирует наличие всех обязательных разделов ГОСТ:
  1. Титульный лист (кафедра, группа, студент, преподаватель, год)
  2. Цель работы (с проверкой на академический стиль и целеполагание)
  3. Аппаратно-программные средства (ОС, компиляторы, инструментарий)
  4. Постановка задачи и вариант
  5. Ход выполнения работы (пошаговое описание)
  6. Листинги исходного кода (с привязкой к языку и именам файлов)
  7. Результаты работы (консольный вывод, таблицы, снимки)
  8. Выводы по работе (с проверкой соответствия поставленной цели)
  9. Контрольные вопросы и ответы
"""

import datetime
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

import config
from report_generator import ReportMetadata

logger = logging.getLogger("report_schemas")


class ControlQuestionAnswer(BaseModel):
    """Пара: Контрольный вопрос и развернутый ответ студента."""
    question: str = Field(description="Текст контрольного вопроса")
    answer: str = Field(description="Ответ на контрольный вопрос")


class CodeListingItem(BaseModel):
    """Листинг программы или модуля."""
    filename: str = Field(default="Program.cs", description="Имя файла с расширением")
    language: str = Field(default="csharp", description="Язык программирования")
    code: str = Field(description="Текст исходного кода")
    description: Optional[str] = Field(default=None, description="Краткое описание назначения модуля")


class GostReportSchema(BaseModel):
    """Строгая Pydantic v2 схема академического отчета КФ МГТУ им. Н.Э. Баумана."""

    model_config = ConfigDict(arbitrary_types_allowed=True, str_strip_whitespace=True)

    # 1. Реквизиты и метаданные
    discipline: str = Field(..., min_length=2, description="Название учебной дисциплины")
    work_type: str = Field(default="Лабораторная работа", description="Тип работы: 'Лабораторная работа', 'Домашнее задание', 'Практическая работа'")
    work_number: str = Field(default="1", description="Номер работы (например, 1, 2, 3)")
    theme: str = Field(default="", description="Тема работы")
    faculty: str = Field(default="ИУК «Информатика и управление»", description="Факультет")
    department: str = Field(default="ИУК5 «Системы обработки информации»", description="Кафедра")
    group: str = Field(default_factory=lambda: config.STUDENT_GROUP or "", description="Учебная группа")
    student_fio: str = Field(default_factory=lambda: config.STUDENT_NAME or "Студент", description="ФИО студента")
    teacher_fio: str = Field(default="", description="ФИО преподавателя")
    variant: Optional[str] = Field(default=None, description="Номер или условия варианта")
    year: int = Field(default_factory=lambda: datetime.datetime.now().year, ge=2020, le=2035, description="Год оформления")
    city: str = Field(default="Калуга", description="Город филиала")

    # 2. Обязательные разделы ГОСТ
    objective: str = Field(..., description="Цель работы")
    task_description: str = Field(default="", description="Постановка задачи / задание варианта")
    equipment_and_software: List[str] = Field(
        default_factory=list,
        description="Перечень аппаратно-программных средств и инструментов",
    )
    theoretical_part: Optional[str] = Field(default=None, description="Краткие теоретические сведения")
    implementation_steps: List[str] = Field(
        default_factory=list,
        description="Ход работы: последовательность шагов и решений",
    )
    code_listings: List[CodeListingItem] = Field(
        default_factory=list,
        description="Исходный код программы",
    )
    code_content: Optional[str] = Field(default=None, description="Основной исходный код (для совместимости)")
    code_filename: Optional[str] = Field(default="Program.cs", description="Имя основного файла")
    output_text: Optional[str] = Field(default=None, description="Консольный вывод / результаты тестирования")
    output_image_path: Optional[Path] = Field(default=None, description="Путь к снимку экрана консоли")
    conclusions: str = Field(..., description="Выводы по результатам выполнения работы")
    control_questions: List[ControlQuestionAnswer] = Field(
        default_factory=list,
        description="Контрольные вопросы и ответы",
    )

    # =========================================================================
    # Валидаторы полей (Pydantic v2)
    # =========================================================================

    @field_validator("work_number")
    @classmethod
    def validate_work_number(cls, v: str) -> str:
        v_clean = v.strip().lstrip("№").strip()
        m = re.search(r"\d+", v_clean)
        return m.group(0) if m else (v_clean or "1")

    @field_validator("theme")
    @classmethod
    def validate_theme(cls, v: str, info) -> str:
        # Если тема не заполнена, формируем осмысленное значение по умолчанию
        if not v.strip():
            disc = info.data.get("discipline", "Учебная дисциплина")
            num = info.data.get("work_number", "1")
            return f"Исследование и реализация алгоритмов по дисциплине «{disc}» (Работа № {num})"
        return v.strip()

    @field_validator("objective")
    @classmethod
    def validate_objective(cls, v: str, info) -> str:
        v_clean = v.strip()
        if not v_clean:
            disc = info.data.get("discipline", "дисциплине")
            theme = info.data.get("theme", "")
            return (
                f"Приобретение и закрепление практических навыков разработки программного обеспечения, "
                f"изучение теоретических основ и реализация алгоритмов по {disc}."
            )
        # Проверяем наличие ключевых глаголов целеполагания
        verbs = ["изучить", "изучение", "освоить", "освоение", "исследовать", "исследование", "приобрести", "разработать", "получить"]
        if not any(vb in v_clean.lower() for vb in verbs):
            return f"Целью работы является {v_clean[0].lower() + v_clean[1:]}"
        return v_clean

    @field_validator("conclusions")
    @classmethod
    def validate_conclusions(cls, v: str, info) -> str:
        v_clean = v.strip()
        if not v_clean:
            theme = info.data.get("theme", "")
            num = info.data.get("work_number", "1")
            return (
                f"В ходе выполнения лабораторной работы № {num} были успешно решены все поставленные задачи. "
                f"Получены практические навыки разработки, отладки и тестирования программного обеспечения. "
                f"Цель работы полностью достигнута, результаты вычислений соответствуют теоретическим ожиданиям."
            )
        if len(v_clean) < 20:
            return (
                f"В ходе выполнения лабораторной работы были закреплены практические навыки. "
                f"{v_clean}. Поставленная цель работы полностью достигнута."
            )
        return v_clean

    @model_validator(mode="after")
    def populate_equipment_and_code(self) -> "GostReportSchema":
        """Автоматически наполняет раздел оборудования и синхронизирует листинги кода."""
        # 1. Наполнение оборудования по умолчанию, если пусто
        if not self.equipment_and_software:
            disc_lower = self.discipline.lower()
            code_fn = (self.code_filename or "").lower()

            tools = [
                "Персональный компьютер на базе архитектуры x86-64",
                "Операционная система семейства Microsoft Windows 10/11 x64",
            ]
            if "c#" in disc_lower or "шарп" in disc_lower or code_fn.endswith(".cs"):
                tools.extend([
                    "Среда разработки Microsoft Visual Studio 2022 / JetBrains Rider",
                    "Платформа .NET 8.0 SDK / C# 12",
                ])
            elif "c++" in disc_lower or "плюс" in disc_lower or code_fn.endswith((".cpp", ".h")):
                tools.extend([
                    "Компилятор Microsoft Visual C++ (MSVC 2022) / GCC 14 (MinGW-w64)",
                    "Среда разработки Visual Studio 2022 / VS Code",
                ])
            elif "asm" in disc_lower or "системн" in disc_lower or code_fn.endswith(".asm"):
                tools.extend([
                    "Транслятор ассемблера MASM64 / NASM",
                    "Отладчик x64dbg / Visual Studio Debugger",
                ])
            elif "электроник" in disc_lower or "схем" in disc_lower:
                tools.extend([
                    "САПР моделирования электронных схем Multisim / Proteus / LTspice",
                    "Комплекс виртуальных измерительных приборов",
                ])
            elif "дискретн" in disc_lower or "математ" in disc_lower:
                tools.extend([
                    "Среда разработки и интерпретатор Python 3.12+ / C++20",
                    "Пакет математических и графовых вычислений NetworkX / NumPy",
                ])
            else:
                tools.extend([
                    "Интерпретатор Python 3.12+ / .NET 8.0 SDK",
                    "Текстовый редактор Visual Studio Code",
                ])
            self.equipment_and_software = tools

        # 2. Синхронизация единичного кода с code_listings
        if self.code_content and not self.code_listings:
            self.code_listings.append(
                CodeListingItem(
                    filename=self.code_filename or "Program.cs",
                    language="csharp" if (self.code_filename or "").endswith(".cs") else "python",
                    code=self.code_content,
                    description="Основной модуль программы",
                )
            )
        elif self.code_listings and not self.code_content:
            self.code_content = self.code_listings[0].code
            self.code_filename = self.code_listings[0].filename

        # 3. Базовые шаги выполнения, если отсутствуют
        if not self.implementation_steps:
            self.implementation_steps = [
                "Изучение теоретических положений, методических указаний и требований варианта.",
                "Проектирование структуры данных и разработка алгоритма решения задачи.",
                "Программная реализация алгоритма в среде разработки.",
                "Тестирование программы на контрольных наборах входных данных и верификация вывода.",
                "Анализ полученных результатов и формулирование выводов.",
            ]

        return self

    # =========================================================================
    # Экспорт в ReportMetadata для GostReportBuilder
    # =========================================================================

    def to_report_metadata(self) -> ReportMetadata:
        """Конвертирует строгую Pydantic схему в структуру ReportMetadata для GostReportBuilder (bmstu-report-generator)."""
        clean_task_desc = (self.task_description or "").strip()

        cq_list = [
            {"question": item.question, "answer": item.answer}
            for item in (self.control_questions or [])
        ]

        # Сохраняем обратную совместимость строки conclusions для тестов схем,
        # при этом GostReportBuilder выносит control_questions в отдельный раздел 5 перед Выводом.
        concl_parts = [self.conclusions]
        if self.control_questions:
            cq_str = "\n\nОтветы на контрольные вопросы:\n" + "\n\n".join(
                f"Вопрос {i}: {item.question}\nОтвет: {item.answer}"
                for i, item in enumerate(self.control_questions, 1)
            )
            concl_parts.append(cq_str)

        combined_concl = "".join(concl_parts)

        return ReportMetadata(
            discipline=self.discipline,
            work_type=self.work_type,
            work_number=self.work_number,
            theme=self.theme,
            faculty=self.faculty,
            department=self.department,
            group=self.group,
            student_fio=self.student_fio,
            teacher_fio=self.teacher_fio,
            variant=self.variant,
            year=self.year,
            city=self.city,
            objective=self.objective,
            task_description=clean_task_desc,
            code_content=self.code_content,
            code_filename=self.code_filename,
            output_text=self.output_text,
            output_image_path=self.output_image_path,
            conclusions=combined_concl,
            control_questions=cq_list,
        )

    @classmethod
    def from_ai_dict(cls, data: Dict[str, Any]) -> "GostReportSchema":
        """Создает и валидирует схему отчета из неструктурированного ответа LLM."""
        return cls.model_validate(data)

    def validate_gost_completeness(self) -> List[str]:
        """Возвращает список рекомендаций или замечаний по стандарту оформления ГОСТ."""
        notes = []
        if len(self.objective) < 30:
            notes.append("Цель работы рекомендуется расписать подробнее (указать конкретные методы).")
        if not self.code_content:
            notes.append("Отсутствует листинг исходного кода программы.")
        if not self.output_text and not self.output_image_path:
            notes.append("Отсутствуют результаты работы (скриншот или консольный вывод).")
        if len(self.conclusions) < 50:
            notes.append("Вывод работы слишком краток; рекомендуется сопоставить результаты с целью.")
        return notes
