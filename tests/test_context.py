"""End-to-end tests for the local Workspace and portable Export."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
from context_text import TOKEN_METHOD, estimate


class ContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.inputs = self.root / "资料"
        self.output = self.inputs / "ai-context"
        self.bin = self.root / "bin"
        self.inputs.mkdir()
        self.bin.mkdir()

    def source(self, name, content):
        path = self.inputs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return path

    def invoke(self, script, *args, code=0):
        return self.result(script, *args, code=code).stdout

    def result(self, script, *args, code=0):
        env = dict(os.environ, PATH=str(self.bin), PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run([sys.executable, str(SCRIPT_DIR / script), *map(str, args)],
                                encoding="utf-8", capture_output=True, env=env, timeout=40)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result

    def workspace(self, *args, code=0):
        self.invoke("convert.py", self.inputs, "-o", self.output, *args, code=code)
        manifest = json.loads((self.output / "manifest.json").read_text())
        return manifest, {entry["display_path"]: entry for entry in manifest["entries"]}

    def sections(self, entry):
        return json.loads((self.output / entry["sections_json"]).read_text())["chunks"]

    def search(self, query):
        return json.loads(self.invoke("context.py", "search", self.output, query, "--json"))

    def test_workspace_levels_utf8_locations_and_optional_summaries(self):
        fence = chr(96) * 3
        original = (
            "# 实验报告\n\n## 储能约束\n\n系统必须保留储能安全裕度。最低留存量为 25%。\n\n"
            "$$\nE = mc^2 + \\int f(t) \\, dt\n$$\n\n"
            "| 项目 | 阈值 |\n|---|---|\n| 储能 | 25% |\n\n"
            + fence + "python\n# 此行属于代码块\n\ndef create():\n    return 25\n" + fence
            + "\n\n## 结果\n\n该段落完整保留，并可从分块 ID 回到原文。"
        )
        original_bytes = b"\xef\xbb\xbf" + original.replace("\n", "\r\n").encode()
        source = self.source("工程/实验记录.md", original_bytes)
        manifest, entries = self.workspace("--chunk-tokens", 24)
        entry = entries["工程/实验记录.md"]
        self.assertEqual(manifest["schema_version"], 2)
        self.assertEqual(entry["source"], str(source))
        self.assertGreater(entry["tokens"], 0)
        self.assertEqual(entry["token_method"], TOKEN_METHOD)
        self.assertNotIn("summaries", entry)
        self.assertIn("要求与约束", (self.output / "INDEX.md").read_text())
        self.assertIn(entry["sections"], (self.output / "INDEX.md").read_text())
        chunks = self.sections(entry)
        for kind, expected in [
            ("formula", "$$\nE = mc^2 + \\int f(t) \\, dt\n$$"),
            ("table", "| 项目 | 阈值 |\n|---|---|\n| 储能 | 25% |"),
            ("code", fence + "python\n# 此行属于代码块\n\ndef create():\n    return 25\n" + fence),
        ]:
            matches = [chunk for chunk in chunks if kind in chunk["kinds"]]
            self.assertEqual(len(matches), 1, (kind, chunks))
            start, end = matches[0]["bytes"]
            self.assertIn(expected, original_bytes[start:end].decode().replace("\r\n", "\n"))
        self.assertFalse(any("此行属于代码块" in chunk["section"] for chunk in chunks))
        hit = self.search("储能约束")[0]
        self.assertEqual(hit["path"], "工程/实验记录.md")
        self.assertIn("储能约束", hit["section"])
        index_file, anchor = hit["index"].split("#")
        self.assertIn(f'id="{anchor}"', (self.output / index_file).read_text())
        shown = self.invoke("context.py", "show", self.output, hit["id"])
        self.assertIn("系统必须保留储能安全裕度。", shown)
        _, summarized = self.workspace("--chunk-tokens", 24, "--summaries")
        summary = json.loads((self.output / summarized["工程/实验记录.md"]["summaries"]).read_text())
        self.assertEqual(summary["method"], "extractive-source-quote")
        self.assertTrue(summary["by_chunk"])
        self.assertTrue(all(item["quote"] in original for item in summary["by_chunk"].values()))
        self.assertEqual(source.read_bytes(), original_bytes)

    def test_incremental_workspace_and_duplicate_blocks(self):
        body = "This exact payload is repeated across several different document headings."
        first = self.source("nested/base.md", "# System\n\n" + body + "\n")
        second = self.source("nested/deeper/copy.md", first.read_bytes())
        unrelated = self.source("wrapper.md", "# Other heading\n\n" + body + "\n")
        _, original = self.workspace()
        summary_path = self.output / "duplicates.json"
        duplicates = json.loads(summary_path.read_text())
        self.assertEqual(len(duplicates["files"]), 1)
        self.assertTrue(any(len(group["locations"]) == 3 for group in duplicates["blocks"]))
        before = self.output / original["nested/deeper/copy.md"]["sections_json"]
        before_mtime = before.stat().st_mtime_ns
        index_mtime = (self.output / "INDEX.md").stat().st_mtime_ns
        manifest, _ = self.workspace()
        self.assertEqual(manifest["index_counts"], {"built": 0, "cached": 3, "failed": 0})
        self.assertEqual(before_mtime, before.stat().st_mtime_ns)
        self.assertEqual(index_mtime, (self.output / "INDEX.md").stat().st_mtime_ns)

        first.write_text("# System\n\nA distinct acceptance condition is valid for 2026-05-12.\n")
        manifest, updated = self.workspace()
        self.assertEqual(manifest["index_counts"], {"built": 1, "cached": 2, "failed": 0})
        self.assertNotEqual(updated["nested/base.md"]["sections_json"], original["nested/base.md"]["sections_json"])
        self.assertEqual(updated["nested/deeper/copy.md"]["sections_json"], original["nested/deeper/copy.md"]["sections_json"])
        hit = self.search("acceptance condition")[0]
        first.write_text("changed after index")
        result = self.result("context.py", "show", self.output, hit["id"], code=2)
        self.assertIn("source changed", result.stderr)
        self.assertIn(body, second.read_text())
        self.assertIn(body, unrelated.read_text())

    def test_export_budget_complete_units_dedup_and_assets(self):
        tiny_png = b"\x89PNG\r\n\x1a\n" + b"fixture image data"
        self.source("chart.png", tiny_png)
        fence = chr(96) * 3
        smaller = self.source("policy.md", "# Battery requirement\n\nBattery must retain 25% capacity.\n\n"
                              "![Battery diagram](chart.png)\n\n" + fence + "\n![sample](chart.png)\n" + fence
                              + "\n\n## Budget\n\nHistorical notes are background.\n")
        self.source("duplicate.md", smaller.read_bytes())
        self.source("long.md", "# Battery formula\n\n$$\n" + "x + y + z + " * 450 + "\n$$\n")
        self.source("unrelated.txt", "Marine oysters and coral reefs.")
        self.workspace("--chunk-tokens", 300, code=1)  # Image itself has no OCR converter in this test.
        archive = self.root / "task.zip"
        task = "Find the battery requirement and formula."
        result = json.loads(self.invoke("context.py", "export", self.output,
                                        "--task", task, "--budget", 400, "-o", archive))
        report = json.loads((self.root / "task.report.json").read_text())
        self.assertEqual(result["estimated_tokens"], report["estimated_tokens"])
        self.assertLessEqual(report["estimated_tokens"], 400)
        self.assertEqual(report["omission_counts"]["token_budget"], 1)
        self.assertEqual(report["omission_counts"]["duplicate_content"], 1)
        self.assertIn("no_keyword_match", report["omission_counts"])
        with ZipFile(archive) as bundle:
            content = bundle.read("CONTEXT.md").decode()
            self.assertEqual(estimate(content), report["estimated_tokens"])
            self.assertIn("25% capacity", content)
            self.assertIn(fence + "\n![sample](chart.png)\n" + fence, content)
            self.assertIn(task, content)
            self.assertNotIn("x + y + z", content)
            self.assertNotIn("Marine oysters", content)
            self.assertNotIn(str(self.root), content)
            asset, = report["image_members"]
            self.assertIn(asset, content)
            self.assertEqual(bundle.read(asset), tiny_png)

    def test_data_metadata_and_opt_in_data_budget(self):
        small = self.source("yield-results.csv", b"yield,unit\n25,kg\n")
        self.source("yield-archive.json", ('{"rows":[' + '"Unexpanded data payload", ' * 150_000 + '"end"]}').encode())
        _, entries = self.workspace()
        large = entries["yield-archive.json"]
        self.assertEqual(large["index_mode"], "data-metadata")
        self.assertTrue(large["token_sampled"])
        self.assertFalse(self.sections(large))
        self.assertNotIn("Unexpanded data payload", (self.output / "INDEX.md").read_text())
        self.assertEqual(self.search("yield")[0]["type"], "data")
        archive = self.root / "yield.zip"
        self.invoke("context.py", "export", self.output, "--task", "Summarize yield data",
                    "--budget", 250, "--include-data", "-o", archive)
        report = json.loads((self.root / "yield.report.json").read_text())
        data, = report["data"]
        self.assertEqual(data["path"], "yield-results.csv")
        self.assertEqual(report["omission_counts"]["token_budget"], 1)
        with ZipFile(archive) as bundle:
            self.assertEqual(bundle.read(data["member"]), small.read_bytes())
            self.assertEqual(estimate(bundle.read("CONTEXT.md").decode()) + estimate(small.read_text()),
                             report["estimated_tokens"])
        without = self.root / "metadata.zip"
        self.invoke("context.py", "export", self.output, "--task", "yield", "--budget", 200, "-o", without)
        with ZipFile(without) as bundle:
            self.assertEqual(bundle.namelist(), ["CONTEXT.md"])
        self.assertIn("data_not_requested", (self.root / "metadata.report.json").read_text())
        too_small = self.root / "too-small.zip"
        self.invoke("context.py", "export", self.output, "--task", "yield", "--budget", 1, "-o", too_small, code=2)
        self.assertFalse(too_small.exists())

    def test_mineru_pages_legacy_and_quality_message(self):
        cli = self.bin / "mineru-kit"
        cli.write_text(f"#!{sys.executable}\n" + """import json, sys
from zipfile import ZipFile
with ZipFile(sys.argv[sys.argv.index('-o')+1], 'w') as z:
    z.writestr('markdown.md', '# Sample report\\n\\nObservation with reliable page metadata.\\n\\n![Image](images/absent.png)\\n')
    z.writestr('structured_content.json', json.dumps({'pages': [{'page_idx': 3, 'blocks': [
        {'type':'text', 'content':'Observation with reliable page metadata.'}
    ]}]}))
""", encoding="utf-8")
        cli.chmod(0o700)
        self.source("samples/report.pdf", b"Input for fake converter")
        _, entries = self.workspace("--profile", "research")
        entry = entries["samples/report.pdf"]
        self.assertEqual(entry["backend"], "mineru")
        self.assertTrue(any("本地图片引用" in warning for warning in entry["warnings"]))
        hit = self.search("observation page")[0]
        self.assertEqual(hit["source_pages"], [4])
        self.assertTrue((self.output / entry["sections"]).is_file())


if __name__ == "__main__":
    unittest.main()
