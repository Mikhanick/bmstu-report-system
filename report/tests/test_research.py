import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import research  # noqa: E402


class ResearchCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.papers = Path(self.tmp.name) / "research" / "papers"

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, **changes):
        values = {
            "papers": str(self.papers), "doi": None, "arxiv": None, "url": "https://example.org/source",
            "key": "example2026", "title": "Проверяемый ресурс", "force": False,
            "download_pdf": False, "fulltext": False, "email": None, "download_timeout": 120,
            "extract_method": "auto", "ocr_language": "eng+rus",
        }
        values.update(changes)
        return Namespace(**values)

    def test_url_import_and_log(self):
        research.add_source(self.args())
        metadata = json.loads((self.papers / "example2026" / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["key"], "example2026")
        self.assertEqual(metadata["verification"], "pending")
        self.assertTrue((self.papers.parent / "search-log.jsonl").is_file())
        self.assertTrue((self.papers / "example2026" / "summary.md").is_file())
        self.assertTrue((self.papers.parent / "catalog.md").is_file())
        self.assertTrue((self.papers.parent / "index.json").is_file())

    def test_force_refresh_preserves_overrides(self):
        research.add_source(self.args())
        path = self.papers / "example2026" / "metadata.json"
        metadata = json.loads(path.read_text(encoding="utf-8"))
        metadata["overrides"] = {"title": "Авторское название"}
        path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
        research.add_source(self.args(force=True, title="Новое название"))
        refreshed = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(refreshed["overrides"], {"title": "Авторское название"})

    def test_path_traversal_key_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "safe"):
            research.add_source(self.args(key="../outside"))
        self.assertFalse((Path(self.tmp.name) / "outside").exists())

    def test_url_pdf_discovery_is_rejected_before_write(self):
        with self.assertRaisesRegex(ValueError, "only for DOI"):
            research.add_source(self.args(download_pdf=True))
        self.assertFalse(self.papers.exists())

    def test_pdf_failure_is_logged_and_not_faked(self):
        args = self.args(doi="10.1000/test", url=None, download_pdf=True)
        crossref = {
            "schema_version": 1, "key": "example2026", "type": "conference",
            "title": "Paper", "authors": [{"family": "Author", "given": "A"}],
            "year": 2026, "venue": "Conference", "pages": "1-2", "doi": "10.1000/test",
            "url": "https://doi.org/10.1000/test", "accessed_at": None,
            "verification": "pending", "overrides": {},
        }
        with patch.object(research, "crossref_metadata", return_value=crossref), \
                patch.object(research, "oa_candidates", return_value=[("openalex", "https://example/p.pdf")]), \
                patch.object(research, "download_open_pdf", side_effect=RuntimeError("timeout")):
            with self.assertRaisesRegex(RuntimeError, "timeout"):
                research.add_source(args)
        log = (self.papers.parent / "search-log.jsonl").read_text(encoding="utf-8")
        self.assertIn('"pdf": "error"', log)
        self.assertFalse((self.papers / "example2026" / "paper.pdf").exists())

    def test_fulltext_has_explicit_pdf_page_boundaries(self):
        output = Path(self.tmp.name) / "fulltext.txt"
        result = SimpleNamespace(returncode=0, stdout="Первая\fВторая\f".encode(), stderr=b"")
        with patch.object(research, "_extract_with_pdftotext", return_value=["Первая", "Вторая"]), \
                patch.object(research, "_extract_with_ghostscript", side_effect=RuntimeError("missing")):
            pages = research.extract_fulltext(Path(self.tmp.name) / "paper.pdf", output)
        self.assertEqual(pages, 2)
        text = output.read_text(encoding="utf-8")
        self.assertIn("===== PDF PAGE 1 =====", text)
        self.assertIn("===== PDF PAGE 2 =====", text)
        metadata = json.loads((Path(self.tmp.name) / "fulltext.metadata.json").read_text(encoding="utf-8"))
        self.assertFalse(metadata["verified"])

    def test_oa_candidates_deduplicate_and_require_oa(self):
        openalex = {"best_oa_location": {"is_oa": True, "pdf_url": "https://oa/p.pdf"},
                    "locations": [{"is_oa": True, "pdf_url": "https://oa/p.pdf"},
                                  {"is_oa": False, "pdf_url": "https://closed/p.pdf"}]}
        crossref = {"message": {"link": [{"URL": "https://publisher/p.pdf", "content-type": "application/pdf"},
                                             {"URL": "https://publisher/page", "content-type": "text/html"}]}}
        with patch.object(research, "openalex_by_doi", return_value=openalex), \
                patch.object(research, "request_json", return_value=crossref):
            candidates = research.oa_candidates("10.1000/test")
        self.assertEqual(candidates, [("openalex", "https://oa/p.pdf"), ("crossref", "https://publisher/p.pdf")])

    def test_ghostscript_runs_page_by_page(self):
        with patch.object(research, "_pdf_page_count", return_value=2), \
                patch.object(research.shutil, "which", return_value="/usr/bin/gs"), \
                patch.object(research, "_run_checked", side_effect=["page one", "page two"]) as run:
            pages = research._extract_with_ghostscript(Path("paper.pdf"))
        self.assertEqual(pages, ["page one", "page two"])
        self.assertIn("-dFirstPage=1", run.call_args_list[0].args[0])
        self.assertIn("-dFirstPage=2", run.call_args_list[1].args[0])

    def test_ocr_reports_missing_dependencies(self):
        with patch.object(research.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "pdftoppm and tesseract"):
                research._extract_with_ocr(Path("paper.pdf"), "eng+rus")

    def test_arxiv_html_parser_extracts_article_not_navigation(self):
        html = b'<nav><p>menu</p></nav><article class="ltx_document"><h1>Paper</h1><p>Body <b>text</b>.</p></article>'
        text = research.parse_article_html(html)
        self.assertIn("# Paper", text)
        self.assertIn("Body text.", text)
        self.assertNotIn("menu", text)

    def test_cyberleninka_search_normalizes_results(self):
        response = {"articles": [{"name": "Русская <b>научная</b> статья", "year": "2025",
                                   "link": "/article/n/russkaya-nauchnaya-statya", "doi": "10.1/test"}]}
        with patch.object(research, "request_json", return_value=response) as request:
            rows = research.cyberleninka_search("научная статья", 5, self.papers.parent / ".cache")
        self.assertEqual(rows[0]["id"], "https://cyberleninka.ru/article/n/russkaya-nauchnaya-statya")
        self.assertEqual(rows[0]["year"], 2025)
        self.assertEqual(rows[0]["title"], "Русская научная статья")
        self.assertEqual(request.call_args.kwargs["payload"]["mode"], "articles")
        self.assertEqual(request.call_args.kwargs["payload"]["q"], "научная статья")

    def test_cyberleninka_parser_uses_marked_article_body(self):
        body = "Русский текст научной статьи. " * 15
        html = f'<nav><p>Меню</p></nav><div class="ocr" itemprop="articleBody"><h2>Методы</h2><p>{body}</p></div>'
        text = research.parse_cyberleninka_html(html.encode())
        self.assertIn("## Методы", text)
        self.assertIn("Русский текст", text)
        self.assertNotIn("Меню", text)

    def test_default_search_prioritizes_russian_providers(self):
        args = Namespace(papers=str(self.papers), query="обработка изображений", limit=5,
                         provider="priority", json=True, local_only=False)
        providers = []

        def rows(provider, *_):
            providers.append(provider)
            return iter(())

        with patch.object(research, "local_search", return_value=[]), \
                patch.object(research, "_search_rows", side_effect=rows), \
                patch("builtins.print"):
            research.search(args)
        self.assertEqual(providers, ["cyberleninka", "openalex-ru", "openalex"])

    def test_jats_and_bioc_parsers(self):
        jats = b'<article><body><sec><title>Methods</title><p>JATS body text.</p></sec></body></article>'
        self.assertIn("## Methods", research.parse_jats_xml(jats))
        bioc = json.dumps([{"documents": [{"passages": [{"infons": {"section_type": "METHODS"}, "text": "BioC body text."}]}]}]).encode()
        self.assertIn("## METHODS", research.parse_bioc_json(bioc))

    def test_crossref_collective_author(self):
        response = {"message": {"author": [{"name": "Example Consortium"}], "title": ["Study"],
                                "published-online": {"date-parts": [[2026]]}, "type": "journal-article",
                                "container-title": ["Journal"], "DOI": "10.1000/test", "URL": "https://doi.org/10.1000/test"}}
        with patch.object(research, "request_json", return_value=response):
            metadata = research.crossref_metadata("10.1000/test")
        self.assertEqual(metadata["authors"], [{"family": "Example Consortium", "given": ""}])

    def test_index_generates_summary_keywords_and_local_search(self):
        folder = self.papers / "vision2026"
        folder.mkdir(parents=True)
        metadata = {
            "schema_version": 1, "key": "vision2026", "type": "journal",
            "title": "Neural Image Restoration", "authors": [{"family": "Author", "given": "A"}],
            "year": 2026, "venue": "Journal", "pages": "1--10", "doi": "10.1000/vision",
            "url": None, "accessed_at": None, "verification": "pending", "overrides": {},
            "abstract": "A neural network restores degraded medical images using efficient attention.",
            "keywords": ["image restoration", "medical imaging"],
        }
        (folder / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        records = research.build_research_index(self.papers)
        self.assertEqual(records[0]["key"], "vision2026")
        summary = (folder / "summary.md").read_text(encoding="utf-8")
        self.assertIn("## Краткое содержание", summary)
        self.assertIn("image restoration", summary)
        self.assertEqual(research.local_search(self.papers, "medical image restoration")[0]["key"], "vision2026")

    def test_manual_summary_is_not_overwritten(self):
        folder = self.papers / "manual2026"
        folder.mkdir(parents=True)
        metadata = {
            "schema_version": 1, "key": "manual2026", "type": "book", "title": "Manual",
            "authors": [{"family": "Author", "given": "A"}], "year": 2026, "venue": None,
            "pages": None, "doi": None, "url": None, "accessed_at": None,
            "verification": "pending", "overrides": {},
        }
        (folder / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        (folder / "summary.md").write_text("# Ручное содержание\n", encoding="utf-8")
        research.build_research_index(self.papers)
        self.assertEqual((folder / "summary.md").read_text(encoding="utf-8"), "# Ручное содержание\n")


if __name__ == "__main__":
    unittest.main()
