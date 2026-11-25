import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).parents[1] / "scripts" / "bibliography"
sys.path.insert(0, str(SCRIPTS))
import merge  # noqa: E402
from formatter import format_bibitem  # noqa: E402


def metadata(key, doi=None, title="Название & метод"):
    return {
        "schema_version": 1, "key": key, "type": "conference", "title": title,
        "authors": [{"family": "Иванов", "given": "Иван Иванович"}], "year": 2024,
        "venue": "Труды конференции", "pages": "1--10", "doi": doi, "url": None,
        "accessed_at": None, "verification": "pending", "overrides": {},
    }


class BibliographyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / "src"
        self.papers = self.root / "research" / "papers"
        self.src.mkdir(parents=True)
        self.papers.mkdir(parents=True)
        self.manual = self.src / "manual.tex"
        self.manual.write_text("", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, key, **values):
        folder = self.papers / key
        folder.mkdir()
        data = metadata(key, **values)
        (folder / "metadata.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def render(self, text, include_all=False):
        main = self.src / "report.tex"
        main.write_text(text, encoding="utf-8")
        return merge.render(main, self.manual, self.papers, include_all)

    def test_first_appearance_controls_number_and_move_changes_it(self):
        self.add("a"); self.add("b")
        first = self.render(r"\cite{b} \cite{a}")
        second = self.render(r"\cite{a} \cite{b}")
        self.assertLess(first.index(r"\bibitem{b}"), first.index(r"\bibitem{a}"))
        self.assertLess(second.index(r"\bibitem{a}"), second.index(r"\bibitem{b}"))

    def test_optional_multi_repeat_and_sourcepages(self):
        self.add("a"); self.add("b")
        output = self.render(r"\cite[стр.~4--5]{a} \cite{a,b} \sourcepages{b}{8}")
        self.assertEqual(output.count(r"\bibitem{a}"), 1)
        self.assertEqual(output.count(r"\bibitem{b}"), 1)

    def test_manual_and_auto_preserve_manual_latex(self):
        original = r"\bibitem{manual} Текст с \url{https://e/x_a}." + "\n  продолжение"
        self.manual.write_text(original, encoding="utf-8")
        self.add("auto")
        output = self.render(r"\cite{manual,auto}")
        self.assertIn(original, output)

    def test_conflicting_key_prefers_manual_and_duplicate_doi_warns(self):
        self.manual.write_text(r"\bibitem{x} Manual DOI: 10.1000/same.", encoding="utf-8")
        self.add("x", doi="10.1000/other")
        self.add("y", doi="https://doi.org/10.1000/same")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            output = self.render(r"\cite{x,y}")
        self.assertIn("using manual", stderr.getvalue())
        self.assertIn("duplicate DOI", stderr.getvalue())
        self.assertIn("Manual", output)

    def test_unknown_and_incomplete_are_errors(self):
        with self.assertRaisesRegex(merge.BibliographyError, "unknown citation"):
            self.render(r"\cite{missing}")
        folder = self.papers / "bad"; folder.mkdir()
        (folder / "metadata.json").write_text('{"key":"bad"}', encoding="utf-8")
        with self.assertRaisesRegex(merge.BibliographyError, "missing required"):
            self.render("text")

    def test_comments_literal_and_inactive_are_ignored(self):
        self.add("real")
        output = self.render("% \\cite{ghost}\n\\begin{verbatim}\\cite{ghost}\\end{verbatim}\n\\iffalse \\cite{ghost} \\fi\n\\cite{real}")
        self.assertIn(r"\bibitem{real}", output)

    def test_includes_and_cycles(self):
        self.add("a")
        (self.src / "part.tex").write_text(r"\cite{a}", encoding="utf-8")
        self.assertIn(r"\bibitem{a}", self.render(r"\input{part}"))
        (self.src / "part.tex").write_text(r"\input{report}", encoding="utf-8")
        with self.assertRaisesRegex(merge.BibliographyError, "cyclic"):
            self.render(r"\input{part}")

    def test_missing_generated_inputs_are_not_traversed(self):
        self.add("a")
        output = self.render(
            r"\input{tables/matrix_sum} "
            r"\include{listings/generated_kernel} "
            r"\cite{a}"
        )
        self.assertIn(r"\bibitem{a}", output)

    def test_missing_authored_input_is_still_an_error(self):
        with self.assertRaisesRegex(merge.BibliographyError, "included TeX file not found"):
            self.render(r"\input{missing_chapter}")

    def test_special_characters_cyrillic_url_and_ten_sources(self):
        for index in range(11):
            self.add(f"k{index}")
        output = self.render(" ".join(rf"\cite{{k{i}}}" for i in range(11)))
        self.assertIn(r"\begin{thebibliography}{99}", output)
        self.assertIn(r"Название \& метод", output)
        online = metadata("web")
        online.update(type="online", url="https://example/a_b?x=1&y=2", accessed_at="2026-10-12")
        self.assertIn(r"\url{https://example/a_b?x=1&y=2}", format_bibitem(online))
        entry = format_bibitem(metadata("paper"))
        self.assertNotIn("И. И..", entry)
        single_dash = metadata("range")
        single_dash["pages"] = "14816-14826"
        self.assertIn("С. 14816--14826", format_bibitem(single_dash))

    def test_delete_invalidates_and_atomic_write_is_idempotent(self):
        self.add("a")
        content = self.render(r"\cite{a}")
        target = self.root / "build" / "bibliography.tex"
        self.assertTrue(merge.atomic_write(target, content))
        stamp = target.stat().st_mtime_ns
        time.sleep(0.01)
        self.assertFalse(merge.atomic_write(target, content))
        self.assertEqual(stamp, target.stat().st_mtime_ns)
        os.unlink(self.papers / "a" / "metadata.json")
        with self.assertRaisesRegex(merge.BibliographyError, "unknown citation"):
            self.render(r"\cite{a}")

    def test_include_all(self):
        self.add("a")
        self.assertNotIn(r"\bibitem{a}", self.render("text"))
        self.assertIn(r"\bibitem{a}", self.render("text", True))


if __name__ == "__main__":
    unittest.main()
