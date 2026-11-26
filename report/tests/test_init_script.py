import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
INIT_SCRIPT = ROOT / "init_script.sh"


class InitScriptTests(unittest.TestCase):
    def run_init(self, *args, cwd):
        return subprocess.run(
            [str(INIT_SCRIPT), *args],
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

    def initialized_report(self, report_type=None):
        temporary = tempfile.TemporaryDirectory()
        args = [] if report_type is None else ["--type", report_type]
        result = self.run_init(*args, cwd=temporary.name)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return temporary, Path(temporary.name) / "report"

    def top_level_tex_names(self, report):
        return {path.name for path in (report / "src").glob("*.tex")}

    def test_default_profile_is_coursework(self):
        temporary, report = self.initialized_report()
        self.addCleanup(temporary.cleanup)
        names = self.top_level_tex_names(report)
        self.assertTrue(
            {
                "abstract.tex",
                "analytic_part.tex",
                "design_part.tex",
                "tech_part.tex",
                "experimental_part.tex",
                "intro.tex",
                "conclusion.tex",
                "report.tex",
                "title.tex",
            }.issubset(names)
        )
        self.assertIn("К КУРСОВОЙ РАБОТЕ", (report / "src/title.tex").read_text(encoding="utf-8"))
        self.assertTrue((report / "AGENTS.md").is_file())
        self.assertTrue((report / ".agents/skills/generate-yed-flowchart/SKILL.md").is_file())
        self.assertTrue((report / "scripts/flowchart/build_graphml.py").is_file())

    def test_research_profile_omits_implementation_chapters(self):
        temporary, report = self.initialized_report("research")
        self.addCleanup(temporary.cleanup)
        names = self.top_level_tex_names(report)
        self.assertNotIn("design_part.tex", names)
        self.assertNotIn("tech_part.tex", names)
        main = (report / "src/report.tex").read_text(encoding="utf-8")
        self.assertIn(r"\include{analytic_part}", main)
        self.assertIn(r"\include{experimental_part}", main)
        self.assertNotIn(r"\include{design_part}", main)
        self.assertNotIn(r"\include{tech_part}", main)
        self.assertIn("НАУЧНО-ИССЛЕДОВАТЕЛЬСКОЙ", (report / "src/title.tex").read_text(encoding="utf-8"))

    def test_lab_profile_contains_only_task_and_workflow(self):
        temporary, report = self.initialized_report("lab")
        self.addCleanup(temporary.cleanup)
        names = self.top_level_tex_names(report)
        self.assertEqual(
            names,
            {"main_part.tex", "preambula.tex", "report.tex", "title.tex"},
        )
        main = (report / "src/report.tex").read_text(encoding="utf-8")
        self.assertIn(r"\include{main_part}", main)
        self.assertNotIn(r"\tableofcontents", main)
        self.assertNotIn("abstract", main)
        self.assertNotIn("conclusion", main)
        body = (report / "src/main_part.tex").read_text(encoding="utf-8")
        self.assertIn(r"\ssr{ЗАДАНИЕ}", body)
        self.assertIn(r"\ssr{ХОД РАБОТЫ}", body)

    def test_unknown_type_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = self.run_init("--type", "essay", cwd=temporary)
        self.assertEqual(result.returncode, 2)
        self.assertIn("неизвестный тип отчёта", result.stderr)

    def test_existing_report_text_and_agents_are_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            report = Path(temporary) / "report"
            source = report / "src"
            source.mkdir(parents=True)
            (source / "report.tex").write_text("USER REPORT\n", encoding="utf-8")
            (report / "AGENTS.md").write_text("USER RULES\n", encoding="utf-8")

            result = self.run_init("--type", "lab", cwd=report)

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((source / "report.tex").read_text(encoding="utf-8"), "USER REPORT\n")
            self.assertEqual((report / "AGENTS.md").read_text(encoding="utf-8"), "USER RULES\n")
            self.assertFalse((source / "main_part.tex").exists())
            self.assertTrue((source / "preambula.tex").is_file())

    def test_agents_contains_structure_and_style_contract(self):
        text = (ROOT / "report/AGENTS.md").read_text(encoding="utf-8")
        for required in (
            "Структура курсовой работы",
            "Структура научно-исследовательской работы",
            "Структура простой лабораторной работы",
            "Стиль изложения",
            "Устойчивые конструкции",
            "Использование системы сборки",
            "Таблицы из CSV",
            "Листинги из исходного кода",
            r"\input{listings/calculate_result.tex}",
            "Таким образом, цель работы",
        ):
            self.assertIn(required, text)


if __name__ == "__main__":
    unittest.main()
