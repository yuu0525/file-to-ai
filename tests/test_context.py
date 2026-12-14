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

    def read(self, *args):
        result = json.loads(self.invoke("context.py", "read", self.output, *args, "--json"))
        self.assertEqual(estimate(result["markdown"]), result["estimated_tokens"])
        self.assertLessEqual(result["estimated_tokens"], result["budget"])
        return result

    def test_small_workspace_reads_all_indexed_text_once_and_reports_missing_data(self):
        body = "# 答疑\n\n周五交稿。\n\n## 例外\n\n延期需事先报备。\n"
        self.source("通知.md", body)
        self.source("副本.md", body)
        self.source("附录.md", "另有一次答辩。")
        self.source("原始数据.csv", "private,999")
        self.source("invalid.txt", b"\xff")
        summary = json.loads(self.invoke("convert.py", self.inputs, "-o", self.output))
        self.assertNotIn("周五交稿", str(summary))
        self.assertEqual(summary["reading"]["mode"], "full")
        result = self.read("周五", "--budget", 400)
        self.assertEqual(result["mode"], "full")
        self.assertEqual(result["markdown"].count(body), 1)
        self.assertIn("另有一次答辩。", result["markdown"])
        self.assertNotIn("private", result["markdown"])
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["without_text"], 2)
        self.assertEqual(result["data_files"], 1)

    def test_budget_selects_mode_and_hybrid_returns_outline_and_complete_small_file(self):
        self.source("规程.md", "# 申请\n\n资格复核见附件。\n\n## 不予受理\n\n缺少公章无效。")
        self.source("历史.md", "# 往年记录\n\n" + "无关资料" * 120)
        self.workspace()
        full = self.read("--budget", 1600)
        boundary = full["full_tokens"]
        self.assertEqual(self.read("--budget", boundary)["mode"], "full")
        summary = self.read("--budget", boundary - 1)
        self.assertEqual(summary["mode"], "hybrid")
        self.assertEqual(summary["status"], "need_query")
        self.assertNotIn("缺少公章无效", summary["markdown"])
        result = self.read("资格复核", "--budget", 500)
        self.assertEqual(result["mode"], "hybrid")
        self.assertIn("历史.md", result["markdown"])
        self.assertIn("往年记录", result["markdown"])
        self.assertIn("缺少公章无效", result["markdown"])
        self.assertNotIn("无关资料" * 10, result["markdown"])
        self.assertEqual(self.read("--budget", 100)["mode"], "index")
        self.invoke("context.py", "read", self.output, "--mode", "full", "--budget", 200, code=2)

    def test_large_library_includes_complete_local_section_without_sibling(self):
        self.source("手册.md", "# 使用手册\n\n## 检验\n\n检查合格证。\n\n" + "甲" * 30 +
                    "\n\n### 例外\n\n异地可申请免检。\n\n## 仓储\n\n" + "无关" * 1100)
        self.workspace("--chunk-tokens", 20)
        result = self.read("合格证", "--budget", 400)
        self.assertEqual(result["mode"], "index")
        self.assertEqual(result["status"], "selected")
        self.assertIn("手册.md", result["markdown"])
        self.assertIn("L3 行", result["markdown"])
        self.assertIn("检查合格证", result["markdown"])
        self.assertIn("异地可申请免检", result["markdown"])
        self.assertNotIn("无关", result["markdown"])
        missing = self.read("WYY4043", "--budget", 400)
        self.assertEqual(missing["status"], "no_match")
        self.assertEqual(missing["markdown"], "")

    def test_oversized_block_is_excerpted_around_the_hit_and_source_checked(self):
        intro = " ".join(f"item{number:04d}" for number in range(600))
        source = self.source("大段落.md", f"# 附件\n\n{intro}，备用编号 ZXN9427，对应陶瓷轴承。")
        self.workspace()
        result = self.read("ZXN9427", "--budget", 220)
        self.assertEqual(result["mode"], "index")
        self.assertEqual(result["excerpts"], 1)
        self.assertIn("节选", result["markdown"])
        self.assertIn("ZXN9427，对应陶瓷轴承", result["markdown"])
        self.assertNotIn("item0000", result["markdown"])
        self.assertEqual(self.read("ZXN9427", "--budget", 5)["status"], "budget_too_small")
        source.write_text("changed")
        for mode in ("full", "index"):
            result = self.result("context.py", "read", self.output, "ZXN9427", "--mode", mode, code=2)
            self.assertIn("source changed", result.stderr)

    def test_long_first_match_leaves_room_for_comparing_two_sources(self):
        self.source("A.md", "# 硬度检测\n\n" + "背景。" * 700 + "硬度检测编号 JH501 得分 82。")
        self.source("B.md", "硬度检测编号 JH502 得分 91。")
        self.workspace()
        result = self.read("JH501 JH502", "--budget", 550)
        self.assertIn("JH501 得分 82", result["markdown"])
        self.assertIn("JH502 得分 91", result["markdown"])
        self.assertEqual(result["groups"], 2)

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

    def test_export_reports_stale_source_without_losing_other_evidence(self):
        self.source("fresh.md", "The required calibration target is 125.")
        stale = self.source("stale.md", "Historical notes.")
        self.workspace()
        stale.write_text("calibration target changed after indexing")
        archive = self.root / "sources.zip"
        self.invoke("context.py", "export", self.output, "--task", "calibration",
                    "--budget", 500, "-o", archive)
        report = json.loads((self.root / "sources.report.json").read_text())
        self.assertEqual(report["omission_counts"]["source_changed_or_unreadable"], 1)
        with ZipFile(archive) as bundle:
            text = bundle.read("CONTEXT.md").decode()
            self.assertIn("target is 125", text)
            self.assertNotIn("changed after indexing", text)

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
