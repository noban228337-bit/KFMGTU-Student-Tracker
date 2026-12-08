# -*- coding: utf-8 -*-
"""Модуль расчета академического календаря и автоадаптации к семестрам КФ МГТУ."""

from dataclasses import dataclass
from datetime import datetime
import re
from typing import Optional


@dataclass
class AcademicContext:
    calendar_year: int          # Текущий календарный год (например 2026 или 2027)
    academic_year: str          # Учебный год: "2026-2027"
    is_spring_semester: bool    # True = весенний семестр (февраль-июль), False = осенний
    semester_parity: int        # 1 = нечетный (осенний: 1, 3, 5), 2 = четный (весенний: 2, 4, 6)


def get_current_academic_context(now: Optional[datetime] = None) -> AcademicContext:
    """Вычисляет текущий академический контекст по правилам МГТУ им. Н.Э. Баумана."""
    dt = now or datetime.now()
    year = dt.year
    month = dt.month

    # В МГТУ учебный год начинается 1 сентября
    # Сентябрь-декабрь: осенний семестр текущего года (год X - X+1)
    # Январь: зимняя сессия осеннего семестра (год X-1 - X)
    # Февраль-июль: весенний семестр (год X-1 - X)
    # Август: каникулы перед осенним семестром (относим к подготовке к осеннему или завершению весеннего)
    if month >= 9:
        acad_year = f"{year}-{year + 1}"
        is_spring = False
    elif month == 1:
        # Январь — окончание осеннего семестра предыдущего календарного года
        acad_year = f"{year - 1}-{year}"
        is_spring = False
    else:
        # Февраль — август — весенний семестр
        acad_year = f"{year - 1}-{year}"
        is_spring = True

    return AcademicContext(
        calendar_year=year,
        academic_year=acad_year,
        is_spring_semester=is_spring,
        semester_parity=2 if is_spring else 1,
    )


def calculate_next_semester_group(current_group: str) -> Optional[str]:
    """Вычисляет имя группы для следующего семестра (например: ИУК5-31Б -> ИУК5-41Б)."""
    if not current_group:
        return None
    # Ищем шаблон группы: Префикс (ИУК5-) + Номер семестра (\d) + Номер группы в потоке (\d) + Суффикс (Б/М)
    m = re.search(r'^(.*?[-–]?)(\d)(\d)([а-яa-z]?)$', current_group.strip(), flags=re.IGNORECASE)
    if not m:
        return None
    prefix, sem_str, num_str, suffix = m.group(1), m.group(2), m.group(3), m.group(4)
    next_sem = int(sem_str) + 1
    if next_sem > 8:  # Бакалавриат до 8 семестра
        return None
    return f"{prefix}{next_sem}{num_str}{suffix}".upper()
