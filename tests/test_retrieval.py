"""Ranking on old-style section indexes, including terms omitted from their keyword lists."""

import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from context_text import make_chunks
from retrieval import focus_offset, rank_chunks


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.docs = []

    def add(self, name, text):
        path = self.root / name
        raw = text.encode()
        path.write_bytes(raw)
        entry = {"display_path": name, "read_from": str(path),
                 "mtime_ns": path.stat().st_mtime_ns, "bytes": len(raw)}
        self.docs.append((entry, {"chunks": make_chunks(raw, name, 700, True)}))
        return path

    def hits(self, query):
        return [entry["display_path"] for entry, _, _ in rank_chunks(self.docs, query, self.root)]

    def test_different_wording_beats_misleading_heading(self):
        self.add("课程说明.md", "# 迟交作业须知\n\n逾期材料将扣减平时得分。")
        self.add("教务通知.md", "# 本周安排\n\n蓝杉组的补交截止时间为周五 16:45。")
        self.add("其他.md", "报名时间为周四 10:00。")
        self.assertEqual(self.hits("迟交作业最晚几点")[0], "教务通知.md")
        self.assertEqual(self.hits("late submission deadline")[0], "教务通知.md")
        self.assertEqual(self.hits("课程说明"), ["课程说明.md"])
        self.assertEqual(self.hits("雪松种子"), [])

    def test_rare_identifier_beyond_index_and_offset(self):
        text = "ß 第一个词 " + " ".join(f"item{n:04d}" for n in range(370)) + " 编号 ZXN9427。"
        self.add("附录.md", text)
        self.add("干扰.md", "编号 AZXN9427 编号 ZXN94270 ZXN9427B")
        self.assertEqual(rank_chunks(self.docs, "ZXN9427"), [])
        self.assertEqual(self.hits("zxn9427"), ["附录.md"])
        self.assertEqual(self.hits("编号 ZXN9427"), ["附录.md"])
        self.assertEqual(self.hits("编号 ZXN9428"), [])
        self.assertEqual(focus_offset(text, "第一个词 ZXN9427"), text.index("ZXN9427"))
        self.assertIsNone(focus_offset(text, "ZXN9428"))

    def test_english_deadline_with_an_actual_date(self):
        self.add("A.md", "# Project deadline\n\nPlease ask the office for more information.")
        self.add("B.md", "The project is due by 30 June.")
        self.add("C.md", "We met on 1 June.")
        self.add("D.md", "# Registration deadline\n\nThe deadline for registration is 17 May.")
        hits = self.hits("When is the project deadline?")
        self.assertEqual(hits[0], "B.md")
        self.assertNotIn("C.md", hits)

    def test_numbers_identifiers_and_exact_phrases(self):
        self.add("A.md", "时间 16:40，比例 125%，值 13.142。样品 K-3180。\n\nenergy use and battery density")
        self.add("B.md", "时间 16:45，比例 25%，值 3.14。样品 K-318。\n\nenergy density")
        for term in ("16:45", "25%", "3.14", "K-318"):
            with self.subTest(term=term):
                self.assertEqual(self.hits(term), ["B.md"])
        self.assertEqual(self.hits("energy density")[0], "B.md")
        self.assertEqual(self.hits("the and of"), [])

    def test_temporal_excerpt_prefers_answer_over_heading(self):
        text = "# 迟交作业须知\n" + "相关要求。" * 100 + "蓝杉组的补交截止时间为周五 16:45。"
        offset = focus_offset(text, "迟交作业最晚几点")
        self.assertLess(abs(offset - text.index("16:45")), 20)

    def test_source_replaced_in_place(self):
        path = self.add("record.md", "## Stable\n\nABC123")
        old = path.stat()
        path.write_text("## Stable\n\nABC124", encoding="utf-8")
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "span changed"):
            self.hits("ABC124")


if __name__ == "__main__":
    unittest.main()
