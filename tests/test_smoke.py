"""Run with python -m unittest discover -s tests -v."""

from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "convert.py"
sys.path.insert(0, str(SCRIPT.parent))
from routes import pdf_signals


def fixture_png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x20\x70")) + chunk(b"IEND", b""))


class SmokeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.inputs = self.root / "sources"
        self.inputs.mkdir()
        self.output = self.inputs / "ai-results"
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def local_file(self, name, content):
        path = self.inputs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def command(self, name, code):
        path = self.bin / name
        path.write_text(f"#!{sys.executable}\n" + code, encoding="utf-8")
        path.chmod(0o755)

    def run_tool(self, *args, expected=0, real=False):
        env = dict(os.environ, PATH=os.environ["PATH"] if real else str(self.bin))
        result = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], env=env,
                                capture_output=True, text=True, timeout=100)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def run_batch(self, *args, expected=0, real=False):
        self.run_tool(*args, "-o", self.output, expected=expected, real=real)
        manifest = json.loads((self.output / "manifest.json").read_text())
        return {Path(item["source"]).name: item for item in manifest["entries"]}

    def test_direct_files_recursive_batch_and_source_protection(self):
        data = b'{"valid": true}\n'
        source = self.local_file("nested/study.json", data)
        self.local_file("nested/analysis.py", b"print('do not execute')\n")
        self.local_file("unavailable.bin", b"ignored")
        self.local_file(".env", b"SECRET=excluded")
        self.local_file("node_modules/readme.txt", b"excluded")
        (self.inputs / "outside.md").symlink_to(source)
        first = self.run_batch(self.inputs)
        self.assertEqual(set(first), {"study.json", "analysis.py", "unavailable.bin"})
        self.assertEqual(first["study.json"]["read_from"], str(source))
        self.assertEqual(first["study.json"]["sha256"], sha256(data).hexdigest())
        self.assertEqual(first["analysis.py"]["status"], "direct")
        self.assertEqual(first["unavailable.bin"]["status"], "skipped")
        second = self.run_batch(self.inputs)
        for name in ("study.json", "analysis.py"):
            self.assertEqual(second[name]["sections"], first[name]["sections"])
            self.assertEqual(second[name]["status_index"], "cached")
        self.assertEqual(source.read_bytes(), data)

    def test_failures_are_reported_and_batch_keeps_good_files(self):
        self.local_file("good.txt", b"available")
        self.local_file("fake.docx", b"not a ZIP")
        self.local_file("scan.pdf", b"broken PDF")
        results = self.run_batch(self.inputs, self.inputs / "missing.md", "--profile", "research", expected=1)
        self.assertEqual(results["good.txt"]["status"], "direct")
        self.assertEqual(results["fake.docx"]["status"], "failed")
        self.assertEqual(results["missing.md"]["status"], "failed")
        self.assertEqual([a["status"] for a in results["scan.pdf"]["attempts"][:3]], ["unavailable"] * 3)

    def test_nonempty_output_rejected(self):
        source = self.local_file("ai-results/manifest.json", b'{"preserve": true}')
        result = subprocess.run([sys.executable, str(SCRIPT), str(source), "-o", str(self.output)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(source.read_bytes(), b'{"preserve": true}')

    def test_timeout_then_text_fallback_and_dependency_check(self):
        self.command("markitdown", "import time\ntime.sleep(30)\n")
        source = self.local_file("saved.html", b"<style>.ignored{}</style><h1>Visible</h1><script>ignored</script>")
        self.assertIsNotNone(self.run_tool("--check")["commands"]["markitdown"])
        result = self.run_batch(source, "--timeout", "1")["saved.html"]
        self.assertEqual(result["backend"], "html-text")
        self.assertIn("timed out", result["attempts"][0]["detail"])
        self.assertEqual((self.output / result["markdown"]).read_text().strip(), "# Visible")

    def test_mineru_zip_layout_cache_and_new_input(self):
        self.command("mineru-kit", """import os, sys
from zipfile import ZipFile
assert sys.argv[1] == 'parse'
assert sys.argv[sys.argv.index('--pages') + 1] == 'all'
assert '--remote' not in sys.argv and 'MINERU_API_URL' not in os.environ
assert os.environ['HF_HUB_OFFLINE'] == '1'
with ZipFile(sys.argv[sys.argv.index('-o') + 1], 'w') as z:
    z.writestr('parsed/markdown.md', 'Formula $E=mc^2$\u005cn\u005cn![chart](images/chart.png)\u005cn')
    z.writestr('parsed/images/chart.png', b'image bytes')
    z.writestr('parsed/structured_content.json', '[{"type":"equation"}]')
""")
        source = self.local_file("paper.pdf", b"PDF fixture for adapter")
        result = self.run_batch(source, "--profile", "research")["paper.pdf"]
        self.assertEqual((result["backend"], result["status"]), ("mineru", "converted"))
        self.assertEqual(len(result["structured"]), 1)
        markdown = self.output / result["markdown"]
        self.assertIn("$E=mc^2$", markdown.read_text())
        image = markdown.parent / "images/chart.png"
        self.assertEqual(image, self.output / result["images"][0])
        self.assertEqual(self.run_batch(source, "--profile", "research")["paper.pdf"]["status"], "cached")
        image.write_bytes(b"bad cache")
        rebuilt = self.run_batch(source, "--profile", "research")["paper.pdf"]
        self.assertEqual(rebuilt["status"], "converted")
        self.assertNotEqual(rebuilt["markdown"], result["markdown"])
        source.write_bytes(b"edited PDF")
        updated = self.run_batch(source, "--profile", "research")["paper.pdf"]
        self.assertNotEqual(updated["sha256"], rebuilt["sha256"])
        self.assertEqual(updated["status"], "converted")

    def test_unsafe_export_falls_back_to_docling(self):
        self.command("mineru-kit", """import sys
from zipfile import ZipFile
with ZipFile(sys.argv[sys.argv.index('-o') + 1], 'w') as z:
    z.writestr('../../escaped.md', 'reject me')
""")
        self.command("docling", """from pathlib import Path
import sys
out = Path(sys.argv[sys.argv.index('--output') + 1])
(out / 'source.md').write_text('# Fallback')
(out / 'source.json').write_text('{"tables": []}')
""")
        source = self.local_file("paper.pdf", b"PDF fixture for adapters")
        result = self.run_batch(source, "--profile", "research")["paper.pdf"]
        self.assertEqual(result["backend"], "docling")
        self.assertEqual(result["attempts"][0]["status"], "failed")
        self.assertIn("unexpected path", result["attempts"][0]["detail"])
        self.assertFalse(list(self.root.rglob("escaped.md")))

    def test_legacy_mineru_and_explicit_refresh(self):
        self.command("mineru", """from pathlib import Path
import sys
assert sys.argv[sys.argv.index('-b') + 1] == 'pipeline'
assert sys.argv[sys.argv.index('-l') + 1] == 'en'
out = Path(sys.argv[sys.argv.index('-o') + 1]) / 'source' / 'auto'
out.mkdir(parents=True)
(out / 'source.md').write_text('# Legacy MinerU')
(out / 'source_origin.pdf').write_bytes(b'original copy')
""")
        source = self.local_file("page.pdf", b"PDF fixture for adapter")
        options = ("--profile", "research", "--mineru-language", "en")
        original = self.run_batch(source, *options)["page.pdf"]
        self.assertEqual(original["backend"], "mineru")
        self.assertFalse(list(self.output.rglob("*_origin.pdf")))
        refreshed = self.run_batch(source, *options, "--refresh")["page.pdf"]
        self.assertEqual(refreshed["status"], "converted")
        cached = self.run_batch(source, *options)["page.pdf"]
        self.assertEqual(cached["markdown"], refreshed["markdown"])
        self.assertNotEqual(cached["markdown"], original["markdown"])

    @unittest.skipUnless(importlib.util.find_spec("openpyxl") and importlib.util.find_spec("PIL"),
                         "openpyxl and Pillow required for workbook fixture")
    def test_real_xlsx_export(self):
        import csv
        from io import BytesIO
        from openpyxl import Workbook
        from openpyxl.drawing.image import Image

        book = Workbook()
        book.active.title = "数据"
        book.active.append(["ID", "说明", "公式"])
        book.active.append(["0007", "公式,换行\n仍在同一格", "=1+1"])
        book.active.add_image(Image(BytesIO(fixture_png())), "E3")
        backup = book.create_sheet("备份")
        backup.sheet_state = "hidden"
        for row in range(5000):
            backup.append([row, row * 2])
        path = self.inputs / "book.xlsx"
        book.save(path)
        original = path.read_bytes()
        entry = self.run_batch(path)["book.xlsx"]
        self.assertEqual(entry["backend"], "workbook")
        self.assertEqual((self.output / entry["images"][0]).read_bytes(), fixture_png())
        metadata = json.loads((self.output / next(p for p in entry["structured"] if p.endswith("sheets.json"))).read_text())
        self.assertEqual(metadata["worksheets"][1]["visibility"], "hidden")
        self.assertEqual(metadata["worksheets"][1]["rows"], 5000)
        first_csv = self.output / next(p for p in entry["structured"] if p.endswith("sheet-0001.csv"))
        with first_csv.open(newline="", encoding="utf-8") as first:
            self.assertEqual(list(csv.reader(first))[1], ["0007", "公式,换行\n仍在同一格", "=1+1"])
        cached_values = self.run_batch(path, "--cached-values")["book.xlsx"]
        path_values = self.output / next(p for p in cached_values["structured"] if p.endswith("sheet-0001.csv"))
        with path_values.open(newline="", encoding="utf-8") as values:
            self.assertEqual(list(csv.reader(values))[1][-1], "")
        self.assertEqual(path.read_bytes(), original)

    @unittest.skipUnless(importlib.util.find_spec("xlrd") and importlib.util.find_spec("xlwt"), "xlrd/xlwt not installed")
    def test_real_xls_export(self):
        import xlwt
        book = xlwt.Workbook()
        sheet = book.add_sheet("旧数据")
        sheet.write(0, 0, "测试数据")
        source = self.inputs / "old.xls"
        book.save(str(source))
        entry = self.run_batch(source)["old.xls"]
        self.assertEqual(entry["backend"], "workbook")
        table = self.output / next(p for p in entry["structured"] if p.endswith(".csv"))
        self.assertEqual(table.read_text(), "测试数据\n")

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "pypdf not installed")
    def test_real_pdf_probe_and_text_fallback(self):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        source = self.inputs / "native.pdf"
        writer = PdfWriter()
        page = writer.add_blank_page(612, 792)
        key = NameObject
        page[key("/Resources")] = DictionaryObject({key("/Font"): DictionaryObject({
            key("/F1"): DictionaryObject({key("/Type"): key("/Font"), key("/Subtype"): key("/Type1"),
                                          key("/BaseFont"): key("/Helvetica")})})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 50 700 Td (Plain report with selectable text. "
                        b"This sentence is long enough to distinguish it from an image-only scan.) Tj ET")
        page[key("/Contents")] = stream
        writer.write(source)
        self.assertEqual(pdf_signals(source)[0], "layout")
        scan = self.inputs / "empty-layer.pdf"
        blank = PdfWriter()
        blank.add_blank_page(612, 792)
        blank.write(scan)
        self.assertEqual(pdf_signals(scan)[0], "research")
        details = self.run_batch(source, "--profile", "simple")["native.pdf"]
        self.assertEqual(details["backend"], "pypdf")
        self.assertIn("Plain report", (self.output / details["markdown"]).read_text())
        index = json.loads((self.output / details["sections_json"]).read_text())
        self.assertEqual(index["chunks"][0]["source_pages"], [1])

    @unittest.skipUnless(shutil.which("markitdown"), "MarkItDown CLI not installed")
    def test_real_markitdown_html_and_cache(self):
        source = self.local_file("view.html", b"<article><h1>Research notes</h1><p>Human-readable.</p></article>")
        details = self.run_batch(source, real=True)["view.html"]
        self.assertEqual(details["backend"], "markitdown")
        self.assertIn("Research notes", (self.output / details["markdown"]).read_text())
        self.assertEqual(self.run_batch(source, real=True)["view.html"]["status"], "cached")

    @unittest.skipUnless(importlib.util.find_spec("docx"), "python-docx not installed")
    def test_real_office(self):
        from io import BytesIO
        from docx import Document

        source = self.inputs / "office.docx"
        doc = Document()
        doc.add_heading("Lab notebook", level=1)
        for index in range(3):
            table = doc.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "Measurement"
            table.cell(1, 0).text = str(index)
        image = fixture_png()
        doc.add_picture(BytesIO(image))
        doc.save(source)
        observed = False
        for profile, engine in [("auto", "docling"), ("simple", "markitdown")]:
            if not shutil.which(engine):
                continue
            observed = True
            with self.subTest(engine=engine):
                details = self.run_batch(source, "--profile", profile, real=True)["office.docx"]
                self.assertEqual(details["backend"], engine, details["attempts"])
                self.assertIn("Measurement", (self.output / details["markdown"]).read_text())
                self.assertTrue(any((self.output / path).read_bytes() == image for path in details["images"]))
                if engine == "docling":
                    self.assertTrue(details["structured"])
        if not observed:
            self.skipTest("no Office CLI installed")


if __name__ == "__main__":
    unittest.main()
