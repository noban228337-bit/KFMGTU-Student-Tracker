"""Тесты для Pydantic v2 схем ГОСТ-отчётов (report_schemas.py)."""

import sys
import unittest
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from report_schemas import CodeListingItem, ControlQuestionAnswer, GostReportSchema


class TestReportSchemas(unittest.TestCase):
    """Тестирование Pydantic v2 схем ГОСТ отчетов."""

    def test_gost_schema_auto_population(self):
        schema = GostReportSchema(
            discipline="Объектно-ориентированное программирование",
            work_number="2",
            objective="Изучение полиморфизма",
            conclusions="Полиморфизм успешно исследован на практике",
            code_content="using System; class Program {}",
            code_filename="Program.cs",
        )

        self.assertEqual(schema.work_number, "2")
        self.assertTrue(len(schema.equipment_and_software) > 0)
        self.assertIn(".NET", "".join(schema.equipment_and_software))
        self.assertTrue(len(schema.implementation_steps) >= 3)
        self.assertTrue(bool(schema.student_fio))

        meta = schema.to_report_metadata()
        self.assertEqual(meta.discipline, "Объектно-ориентированное программирование")
        self.assertEqual(meta.work_number, "2")
        self.assertEqual(meta.code_filename, "Program.cs")
        self.assertIn("using System", meta.code_content)

    def test_gost_schema_objective_and_conclusion_validation(self):
        schema = GostReportSchema(
            discipline="Физика",
            work_number="№ 3",
            objective="   ",
            conclusions="",
        )
        self.assertEqual(schema.work_number, "3")
        self.assertTrue(len(schema.objective) > 10)
        self.assertTrue(len(schema.conclusions) > 20)

    def test_gost_schema_control_questions_and_listings(self):
        schema = GostReportSchema(
            discipline="Дискретная математика",
            work_number="1",
            objective="Изучить операции над множествами",
            conclusions="Операции освоены",
            code_listings=[
                CodeListingItem(
                    filename="set_ops.py",
                    language="python",
                    code="def union(a, b): return a | b",
                )
            ],
            control_questions=[
                ControlQuestionAnswer(
                    question="Что такое декартово произведение?",
                    answer="Множество всех упорядоченных пар.",
                )
            ],
        )
        meta = schema.to_report_metadata()
        self.assertIn("декартово произведение", meta.conclusions)
        self.assertEqual(meta.code_filename, "set_ops.py")


if __name__ == "__main__":
    unittest.main()
