#!/usr/bin/env python3
"""test_zstd_in.py — zstd 多帧切分（不依赖后端）、无后端降级、有后端解压与产物确定性。"""

import contextlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import _helpers
from _helpers import fixture

import casebook as cb
import normalize as nz
import zstd_in as zi

RAW_FRAME = b"\x28\xb5\x2f\xfd\x20\x05\x29\x00\x00hello"   # 单段 + 1 字节 FCS + Raw 末块
RLE_FRAME = b"\x28\xb5\x2f\xfd\x20\x03\x1b\x00\x00\x61"     # RLE 块 → "aaa"
SKIPPABLE = b"\x50\x2a\x4d\x18\x03\x00\x00\x00xyz"          # skippable frame（无内容）
ZSTD_FIXTURE = fixture("good", "dsh-v4-zstd", "input.jsonl.zstd")
PLAIN_FIXTURE = fixture("good", "dsh-v4", "input.jsonl")
PRODUCTS = ("casebook.html", "casebook.md", "run.json", "redaction-report.txt")

HAS_BACKEND = zi.backend() is not None


def raw_frame(payload):
    """手工构造 Raw 块 zstd 帧（流式帧头：Window_Descriptor，无 FCS），不依赖压缩后端。"""
    block = ((len(payload) << 3) | 1).to_bytes(3, "little")
    return zi.ZSTD_MAGIC + b"\x00\x58" + block + payload


@contextlib.contextmanager
def no_backend():
    """模拟没有任何 zstd 解压后端的环境。"""
    with mock.patch.object(zi, "_backend", None), mock.patch.object(zi, "_backend_checked", True):
        yield


class TestSplitFrames(unittest.TestCase):
    def test_magic(self):
        self.assertTrue(zi.has_zstd_magic(RAW_FRAME))
        self.assertTrue(zi.has_zstd_magic(SKIPPABLE))
        self.assertFalse(zi.has_zstd_magic(b"PK\x03\x04"))
        self.assertFalse(zi.has_zstd_magic(b"\x28\xb5"))

    def test_frames_and_skippable(self):
        self.assertEqual(zi.split_frames(RAW_FRAME + SKIPPABLE + RLE_FRAME), [RAW_FRAME, RLE_FRAME])
        self.assertEqual(zi.split_frames(SKIPPABLE), [])

    def test_empty(self):
        self.assertEqual(zi.split_frames(b""), [])

    def test_bad_magic(self):
        with self.assertRaises(zi.ZstdFormatError):
            zi.split_frames(b"\x00\x00\x00\x00abcd")

    def test_truncated_header_block_and_skippable(self):
        for data in (RAW_FRAME[:3], RAW_FRAME[:-1], SKIPPABLE[:-1]):
            with self.assertRaises(zi.ZstdFormatError):
                zi.split_frames(data)

    def test_reserved_block_type(self):
        # 块头：size=1, type=3（保留）, last=1
        with self.assertRaises(zi.ZstdFormatError):
            zi.split_frames(b"\x28\xb5\x2f\xfd\x20\x01\x0f\x00\x00\x00")

    def test_real_fixture_three_frames(self):
        # 真实编码器产物：skippable（12 字节）+ 单段带 FCS 与校验和 + 两个流式帧
        data = ZSTD_FIXTURE.read_bytes()
        frames = zi.split_frames(data)
        self.assertEqual(len(frames), 3)
        self.assertTrue(all(f.startswith(zi.ZSTD_MAGIC) for f in frames))
        self.assertEqual(sum(len(f) for f in frames) + 12, len(data))


class TestWithoutBackend(unittest.TestCase):
    """无解压后端：清晰降级（exit 3），不崩溃、不静默跳过、不落盘。"""

    def test_decompress(self):
        with no_backend():
            with self.assertRaises(zi.ZstdUnavailableError) as cm:
                zi.decompress(RAW_FRAME)
            self.assertIn("pip install zstandard", str(cm.exception))

    def test_detect_input(self):
        with no_backend():
            with self.assertRaises(zi.ZstdUnavailableError):
                nz.detect_input(ZSTD_FIXTURE)

    def test_cli_all_exit_3_no_products(self):
        with no_backend(), tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            self.assertEqual(cb.main(["all", str(ZSTD_FIXTURE), "--out", str(out)]), 3)
            self.assertFalse(out.exists())

    def test_normalize_exit_3_no_products(self):
        with no_backend(), tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            self.assertEqual(cb.main(["normalize", str(ZSTD_FIXTURE), "--out", str(out)]), 3)
            self.assertFalse(out.exists())

    def test_zip_member_not_skipped_silently(self):
        with tempfile.TemporaryDirectory() as td:
            zp = Path(td) / "export.zip"
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("session.v4.jsonl.zstd", ZSTD_FIXTURE.read_bytes())
            with no_backend():
                with self.assertRaises(zi.ZstdUnavailableError):
                    nz.parse_input(zp)


class TestRawFrameInputs(unittest.TestCase):
    """手工 Raw 块帧（无需后端即可写出）：嗅探与解压后格式分流。"""

    @unittest.skipUnless(HAS_BACKEND, "无 zstd 解压后端（pip install zstandard）")
    def test_markdown_inside_zstd(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "notes.md.zstd"
            p.write_bytes(raw_frame("# 用户\n\n修复登录\n\n## 助手\n\n已修复\n".encode("utf-8")))
            self.assertEqual(nz.detect_input(p), "dsh-markdown")
            run, _ = nz.parse_input(p)
            self.assertEqual(run["source"]["inputs"],
                             [{"ordinal": 1, "name": "notes.md.zstd", "record_count": 4,
                               "compression": "zstd"}])
            self.assertEqual([s["text"] for s in run["steps"]], ["已修复"])

    @unittest.skipUnless(HAS_BACKEND, "无 zstd 解压后端（pip install zstandard）")
    def test_inner_zip_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            inner = Path(td) / "inner.zip"
            with zipfile.ZipFile(inner, "w") as zf:
                zf.writestr("session.v4.jsonl", "{}\n")
            p = Path(td) / "session.zip.zstd"
            p.write_bytes(raw_frame(inner.read_bytes()))
            with self.assertRaises(nz.UnrecognizedInputError) as cm:
                nz.parse_input(p)
            self.assertIn("zstd -d", str(cm.exception))

    def test_inner_zip_rejected_without_backend(self):
        # 无后端时同样是 exit 3（后端缺失先于内容嗅探），产物不落盘
        with no_backend(), tempfile.TemporaryDirectory() as td:
            p = Path(td) / "session.zip.zstd"
            p.write_bytes(raw_frame(b"PK\x03\x04garbage"))
            self.assertEqual(cb.main(["all", str(p), "--out", td + "/out"]), 3)


@unittest.skipUnless(HAS_BACKEND, "无 zstd 解压后端（pip install zstandard）")
class TestWithBackend(unittest.TestCase):
    def test_decompress_handmade_frames(self):
        self.assertEqual(zi.decompress(RAW_FRAME + SKIPPABLE + RLE_FRAME), b"helloaaa")
        self.assertEqual(zi.decompress(SKIPPABLE), b"")

    def test_detect_input(self):
        self.assertEqual(nz.detect_input(ZSTD_FIXTURE), "dsh-jsonl")

    def test_parse_matches_plain_and_marks_compression(self):
        run_z, report_z = nz.parse_input(ZSTD_FIXTURE)
        run_p, _ = nz.parse_input(PLAIN_FIXTURE)
        self.assertEqual(run_z["source"]["inputs"],
                         [{"ordinal": 1, "name": "input.jsonl.zstd", "record_count": 18,
                           "compression": "zstd"}])
        run_z["source"]["inputs"] = run_p["source"]["inputs"]
        self.assertEqual(run_z, run_p)
        self.assertEqual(report_z["record_count"], 18)

    def test_truncated_frame(self):
        with self.assertRaises(zi.ZstdFormatError):
            zi.decompress(ZSTD_FIXTURE.read_bytes()[:20])

    def test_cli_all_products_and_backend_not_written(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(cb.main(["all", str(ZSTD_FIXTURE), "--out", td]), 0)
            self.assertTrue(all((Path(td) / f).is_file() for f in PRODUCTS))
            html = (Path(td) / "casebook.html").read_text(encoding="utf-8")
            self.assertIn("zstd 解压", html)
            self.assertNotIn(zi.backend(), html)
            run = json.loads((Path(td) / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["source"]["inputs"][0]["compression"], "zstd")
            self.assertNotIn(zi.backend(), json.dumps(run, ensure_ascii=False))

    def test_zip_with_zstd_member(self):
        with tempfile.TemporaryDirectory() as td:
            zp = Path(td) / "export.zip"
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("session.v4.jsonl.zstd", ZSTD_FIXTURE.read_bytes())
                zf.writestr("readme.txt", "ignored")
            run, report = nz.parse_input(zp)
            self.assertEqual(run["source"]["kind"], "dsh-zip")
            self.assertEqual(run["source"]["inputs"],
                             [{"ordinal": 1, "name": "session.v4.jsonl.zstd", "record_count": 18,
                               "compression": "zstd"}])
            self.assertEqual(report["skipped_members"], 1)
            plain, _ = nz.parse_input(PLAIN_FIXTURE)
            self.assertEqual([c["text"] for c in run["claims"]], [c["text"] for c in plain["claims"]])
            self.assertEqual([(t["name"], t["status"]) for t in run["tool_calls"]],
                             [(t["name"], t["status"]) for t in plain["tool_calls"]])


if __name__ == "__main__":
    unittest.main()
