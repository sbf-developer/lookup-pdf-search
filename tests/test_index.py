import sys
import tempfile
import unittest
from pathlib import Path

import PySide6  # noqa: F401  # before MuPDF, or Windows crashes on the DLL overlap
import pymupdf as fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pdflookup.pdfio import index_pdf
from pdflookup.search import prepare, preview_text, search


class IndexTests(unittest.TestCase):
    def test_real_pdf_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "lecture.pdf"
            src = fitz.open()
            page = src.new_page()
            page.insert_text((72, 80), "Data mining is useful.", fontsize=12)
            page.insert_text((72, 110), "The data mine keeps records.", fontsize=12)
            page.insert_text((72, 140), "Database design is different.", fontsize=12)
            src.save(path)
            src.close()

            document = index_pdf(str(path))
            self.assertIsNotNone(document)
            self.assertTrue(document.has_text)
            norms = [word.norm for word in document.words]
            self.assertIn("mining", norms)
            self.assertIn("mine", norms)
            prepared = [prepare(document)]
            exact = search(prepared, "data mining", "exact")
            broad = search(prepared, "data mining", "broad")
            self.assertEqual(len(exact.matches), 1)
            self.assertGreaterEqual(len(broad.matches), 2)
            self.assertLess(broad.elapsed_ms, 100)

    def test_punctuation_and_spaced_acronyms_in_real_pdf(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "protocols.pdf"
            with fitz.open() as source:
                page = source.new_page()
                page.insert_text((72, 80), "Read about (TCP/IP), the internet protocol.")
                page = source.new_page()
                page.insert_text((72, 80), "Protocol (T C P/I P) reference model.")
                page = source.new_page()
                page.insert_text((72, 80), "Compare (S Q L / B I) systems.")
                source.save(path)

            document = index_pdf(str(path))
            self.assertTrue(document and document.has_text)
            prepared = [prepare(document)]
            matches = search(prepared, '"TCP/IP"', "exact").matches
            self.assertEqual([match.page for match in matches], [0, 1])
            self.assertIn("(TCP/IP),", preview_text(document, matches[0], 150))
            self.assertIn("(T C P/I P)", preview_text(document, matches[1], 150))
            alias = search(prepared, "SQL/BI", "broad").matches
            self.assertEqual([match.page for match in alias], [2])

    def test_search_and_preview_respect_page_boundaries(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "page-boundary.pdf"
            with fitz.open() as source:
                source.new_page().insert_text((72, 80), "retention")
                source.new_page().insert_text((72, 80), "policy")
                source.save(path)
            document = index_pdf(str(path))
            self.assertTrue(document and document.has_text)
            prepared = [prepare(document)]
            for mode in ("exact", "broad"):
                self.assertEqual(search(prepared, "retention policy", mode, proximity=8).matches, [])
                match = search(prepared, "retention", mode).matches[0]
                self.assertEqual(preview_text(document, match, 150), "retention")


if __name__ == "__main__":
    unittest.main()
