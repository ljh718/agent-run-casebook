#!/usr/bin/env python3
"""test_make_canary.py — 保形金丝雀：结构保留、内容替换、一致性映射、泄漏硬门、确定性。"""

import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import _helpers
from _helpers import SCRIPTS_DIR, fixture

import make_canary as mc
import normalize as nz
import zstd_in as zi

CANARY = SCRIPTS_DIR / "make_canary.py"
# (样本, 期望来源类型, 期望契约版本)：金丝雀必须以同样的类型 / 契约被解析，
# 步骤数与工具调用数与原样本一致
FIDELITY = (
    (fixture("good", "bugfix", "input.jsonl"), "dsh-jsonl", "v2"),
    (fixture("good", "dsh-v4", "input.jsonl"), "dsh-jsonl", "v4"),
    (fixture("good", "dsh-v4-realform", "input.jsonl"), "dsh-jsonl", "v4"),
    (fixture("good", "claude-code", "session.jsonl"), "claude-code-jsonl", "cc-jsonl-1"),
    (fixture("good", "antigravity", "transcript_full.jsonl"), "antigravity-jsonl", "agy-transcript-1"),
)


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = mc.main(list(argv))
    return code, out.getvalue()


def _string_leaves(obj, with_keys=True):
    """产出 JSON 树里的全部字符串；with_keys=False 时只取值（不取键）。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if with_keys:
                yield k
            yield from _string_leaves(v, with_keys)
    elif isinstance(obj, list):
        for v in obj:
            yield from _string_leaves(v, with_keys)
    elif isinstance(obj, str):
        yield obj


class TestTransform(unittest.TestCase):
    def setUp(self):
        self.ctx = mc._Ctx()

    def test_text_replaced_and_blank_kept(self):
        self.assertEqual(mc.canary_string("", self.ctx), "")
        self.assertEqual(mc.canary_string("  ", self.ctx), "  ")
        self.assertEqual(mc.canary_string("hello world", self.ctx), "CANARY")
        self.assertEqual(mc.canary_string("张三丰住在北京市", self.ctx), "CANARY")
        self.assertEqual(mc.canary_string("/home/zhangsan/project", self.ctx), "CANARY")
        self.assertEqual(mc.canary_string("line one\nline two", self.ctx), "CANARY\nCANARY")

    def test_uppercase_tags_kept_as_wrappers(self):
        got = mc.canary_string("<USER_REQUEST>Fix it</USER_REQUEST>\n<ADDITIONAL_METADATA>\n<x>\n</ADDITIONAL_METADATA>", self.ctx)
        self.assertEqual(got, "CANARY\n<USER_REQUEST>CANARY</USER_REQUEST><ADDITIONAL_METADATA>CANARY</ADDITIONAL_METADATA>")

    def test_vocab_kept(self):
        for word in ("user", "assistant", "Bash", "user/message", "DONE", "queue-operation", "run_command"):
            self.assertEqual(mc.canary_string(word, self.ctx), word)

    def test_iso_timestamps_synthetic_and_ordered(self):
        self.assertEqual(mc.canary_string("2026-11-20T01:00:00.000Z", self.ctx), "2000-01-01T00:00:00.000Z")
        self.assertEqual(mc.canary_string("2026-11-20T01:00:05.000Z", self.ctx), "2000-01-01T00:00:01.000Z")
        self.assertEqual(mc.canary_string("2026-11-20T01:00:00.000Z", self.ctx), "2000-01-01T00:00:00.000Z")
        self.assertEqual(mc.canary_string("2026-11-20T09:00:00+08:00", self.ctx), "2000-01-01T00:00:02+08:00")
        self.assertEqual(mc.canary_string("2026-11-20", self.ctx), "2000-01-01")

    def test_identifiers_mapped_consistently(self):
        first = mc.canary_string("toolu_01ABC", self.ctx)
        self.assertEqual(mc.canary_string("toolu_01ABC", self.ctx), first)
        self.assertRegex(first, r"^id\d+$")
        self.assertNotEqual(mc.canary_string("toolu_01ABD", self.ctx), first)
        self.assertRegex(mc.canary_string("2.0.1", self.ctx), r"^id\d+$")
        self.assertRegex(mc.canary_string("s-001", self.ctx), r"^id\d+$")

    def test_numbers(self):
        self.assertEqual(mc.canary_value(True, self.ctx), True)
        self.assertIsNone(mc.canary_value(None, self.ctx))
        for small in (-99, 0, 4, 99, 100, -100):
            self.assertEqual(mc.canary_value(small, self.ctx), small)
        self.assertEqual(mc.canary_value(1772359200000, self.ctx), 100)
        self.assertEqual(mc.canary_value(-5000, self.ctx), -100)
        self.assertEqual(mc.canary_value(13812345678, self.ctx), 100)
        self.assertEqual(mc.canary_value(0.0123, self.ctx), 1.0)
        self.assertEqual(mc.canary_value(-3.5, self.ctx), -1.0)
        self.assertEqual(mc.canary_value(0.0, self.ctx), 0.0)

    def test_structure_and_key_rules(self):
        src = {"parentUuid": "u-1", "x-y.z": [1, {"deep": "text", "用户名": "张三", "a/b": 2, "with space": 3}], "n": None}
        got = mc.canary_value(src, self.ctx)
        self.assertEqual(list(got), ["parentUuid", "x-y.z", "n"])
        self.assertEqual(got["parentUuid"], "id1")
        self.assertEqual(len(got["x-y.z"]), 2)
        inner = got["x-y.z"][1]
        self.assertEqual(list(inner), ["deep", "key1", "key2", "key3"])
        self.assertEqual(got["x-y.z"][0], 1)
        self.assertIsNone(got["n"])

    def test_keys_mapped_consistently_across_records(self):
        a = mc.canary_value({"用户名": 1}, self.ctx)
        b = mc.canary_value({"用户名": 2}, self.ctx)
        self.assertEqual(list(a), list(b))


class TestHardGate(unittest.TestCase):
    def test_audit_rejects_raw_content_and_large_numbers(self):
        problems = []
        mc._audit({"ok": "CANARY", "k": "id3", "raw": "hello world",
                   "big": 13812345678, "f": 3.5, "list": [None, True, "Bash", "2000-01-01T00:00:00Z"],
                   "odd key!": 1}, problems, "$")
        self.assertEqual(sorted(problems), sorted(["$.raw", "$.big", "$.f", "$ 的第 7 个键"]))

    def test_residual_scan_hit_aborts(self):
        line = json.dumps({"type": "user", "text": "hello"})
        with mock.patch.object(mc.rd, "residual_scan_tree", return_value=["R-SUS-EMAIL"]):
            with self.assertRaises(mc.CanaryLeakError) as cm:
                mc.canary_text(line + "\n", mc._Ctx(), "")
        self.assertEqual(len(cm.exception.problems), 1)
        self.assertIn("L1", cm.exception.problems[0])
        self.assertIn("R-SUS-EMAIL", cm.exception.problems[0])

    def test_transform_bug_aborts_and_writes_nothing(self):
        real = mc.canary_string

        def leaky(s, ctx):
            return s if "refresh token" in s else real(s, ctx)

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "canary.jsonl"
            with mock.patch.object(mc, "canary_string", side_effect=leaky):
                code, stdout = run_cli(str(fixture("good", "claude-code", "session.jsonl")), "--out", str(out))
            self.assertEqual(code, 5)
            self.assertFalse(out.exists())
            self.assertIn("泄漏自检未过", stdout)
            self.assertRegex(stdout, r" - L\d+ \$\.message\.content\[0\]\.text")   # 行号 + JSON 路径
            self.assertNotIn("refresh token", stdout)   # 终端不回显原文

    def test_bad_lines_stay_unparseable(self):
        text = '{"type": "user", "text": "a"}\nnot json at all\n{"type": "assistant", "text": "b"}\n'
        body, stats = mc.canary_text(text, mc._Ctx(), "")
        lines = body.splitlines()
        self.assertEqual(stats, {"records": 2, "bad_lines": 1})
        with self.assertRaises(json.JSONDecodeError):
            json.loads(lines[1])
        self.assertNotIn("not json", body)

    def test_deterministic(self):
        for src in (fixture("good", "dsh-v4", "input.jsonl"), fixture("good", "claude-code", "session.jsonl")):
            first = mc.build_canary(str(src))
            second = mc.build_canary(str(src))
            self.assertEqual(first, second)


class TestCli(unittest.TestCase):
    def test_fidelity_for_every_format(self):
        for src, kind, contract in FIDELITY:
            with self.subTest(src=src.name):
                base, _ = nz.parse_input(src)
                with tempfile.TemporaryDirectory() as td:
                    out = Path(td) / "canary.jsonl"
                    code, stdout = run_cli(str(src), "--out", str(out))
                    self.assertEqual(code, 0)
                    self.assertIn("泄漏自检: 输出白名单核对通过；残留扫描 0 命中", stdout)
                    self.assertIn("kind={}, contract={}".format(kind, contract), stdout)
                    canary, _ = nz.parse_input(out)
                self.assertEqual(canary["source"]["kind"], kind)
                self.assertEqual(canary["source"]["contract_version"], contract)
                self.assertEqual(len(canary["steps"]), len(base["steps"]))
                self.assertEqual(len(canary["tool_calls"]), len(base["tool_calls"]))
                self.assertEqual(
                    sorted(str(c["status"]) for c in canary["tool_calls"]),
                    sorted(str(c["status"]) for c in base["tool_calls"]))

    def test_no_content_survives(self):
        src = fixture("good", "claude-code", "session.jsonl")
        originals = []
        for ln in src.read_text(encoding="utf-8").splitlines():
            originals.extend(_string_leaves(json.loads(ln)))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "canary.jsonl"
            self.assertEqual(run_cli(str(src), "--out", str(out))[0], 0)
            body = out.read_bytes()
        self.assertTrue(all(b < 128 for b in body))          # 输出是纯 ASCII
        text = body.decode("ascii")
        for needle in ("/home/dev/demo", "s-001", "u-001", "toolu_01", "msg_a", "login returns 401",
                       "Fix failing login test", "src/login.ts", "req_001", "main", "2.0.1"):
            self.assertNotIn(needle, text)
        allowed = set(mc.VOCAB)
        for ln in text.splitlines():
            rec = json.loads(ln)
            for s in _string_leaves(rec, with_keys=False):
                self.assertTrue(s in allowed or mc._PLACEHOLDER_RE.match(s)
                                or mc._ID_TOKEN_RE.match(s) or s.startswith("2000-01-01"), s)

    def test_zip_input(self):
        src = fixture("good", "data", "export.zip")
        with zipfile.ZipFile(src) as zf:
            original_names = zf.namelist()
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "canary.zip"
            code, stdout = run_cli(str(src), "--out", str(out))
            self.assertEqual(code, 0)
            self.assertIn("跳过 1 个非 JSONL 成员", stdout)
            with zipfile.ZipFile(out) as zf:
                self.assertEqual(zf.namelist(), ["member-0001.jsonl"])
                for info in zf.infolist():
                    self.assertEqual(info.date_time, (2000, 1, 1, 0, 0, 0))
            run, _ = nz.parse_input(out)
            self.assertEqual(run["source"]["kind"], "dsh-zip")
        for name in original_names:
            self.assertNotIn(name, stdout)

    def test_zstd_input_matches_plain_canary(self):
        if zi.backend() is None:
            self.skipTest("无 zstd 解压后端")
        with tempfile.TemporaryDirectory() as td:
            zout, pout = Path(td) / "z.jsonl", Path(td) / "p.jsonl"
            self.assertEqual(run_cli(str(fixture("good", "dsh-v4-zstd", "input.jsonl.zstd")), "--out", str(zout))[0], 0)
            self.assertEqual(run_cli(str(fixture("good", "dsh-v4", "input.jsonl")), "--out", str(pout))[0], 0)
            self.assertEqual(zout.read_bytes(), pout.read_bytes())

    def test_markdown_and_unknown_refused(self):
        for src in (fixture("good", "research", "input.md"), fixture("bad", "unknown-format.txt")):
            with self.subTest(src=src.name):
                with tempfile.TemporaryDirectory() as td:
                    out = Path(td) / "canary.jsonl"
                    code, stdout = run_cli(str(src), "--out", str(out))
                    self.assertEqual(code, 3)
                    self.assertFalse(out.exists())
                    self.assertIn("Markdown", stdout)

    def test_missing_file_exit_3(self):
        self.assertEqual(run_cli("/nonexistent/session.jsonl", "--out", "x.jsonl")[0], 3)

    def test_bad_lines_are_kept_as_unparseable_markers(self):
        lines = fixture("good", "bugfix", "input.jsonl").read_text(encoding="utf-8").splitlines()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "session.jsonl"
            src.write_text(lines[0] + "\nnot json at all\n" + "\n".join(lines[1:]) + "\n", encoding="utf-8")
            out = Path(td) / "canary.jsonl"
            code, stdout = run_cli(str(src), "--out", str(out))
            self.assertEqual(code, 0)
            self.assertIn("坏行 1 行", stdout)
            with self.assertRaises(json.JSONDecodeError):
                json.loads(out.read_text(encoding="utf-8").splitlines()[1])

    def test_file_with_no_valid_record_exit_3(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "canary.jsonl"
            self.assertEqual(run_cli(str(fixture("bad", "malformed.jsonl")), "--out", str(out))[0], 3)
            self.assertFalse(out.exists())

    def test_suffix_and_overwrite_rules(self):
        src = str(fixture("good", "bugfix", "input.jsonl"))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "canary.jsonl"
            code, stdout = run_cli(src, "--out", str(Path(td) / "canary.zip"))
            self.assertEqual(code, 2)
            self.assertIn("必须以 .jsonl 结尾", stdout)
            code, stdout = run_cli(str(fixture("good", "data", "export.zip")), "--out", str(out))
            self.assertEqual(code, 2)
            self.assertIn("必须以 .zip 结尾", stdout)
            self.assertEqual(run_cli(src, "--out", str(out))[0], 0)
            code, stdout = run_cli(src, "--out", str(out))
            self.assertEqual(code, 2)
            self.assertIn("--force", stdout)
            self.assertEqual(run_cli(src, "--out", str(out), "--force")[0], 0)

    def test_summary_lines(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sub" / "canary.jsonl"
            code, stdout = run_cli(str(fixture("good", "antigravity", "transcript_full.jsonl")), "--out", str(out))
            self.assertEqual(code, 0)
            self.assertTrue(out.is_file())
        self.assertIn("记录 17 行，坏行 0 行", stdout)
        self.assertRegex(stdout, r"替换: 字符串 \d+ 个；标识符映射 \d+ 个；改名的键 \d+ 个")
        self.assertIn("请再抽查一遍键名", stdout)


class TestSubprocess(unittest.TestCase):
    def test_script_runs_standalone(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "canary.jsonl"
            proc = subprocess.run([sys.executable, str(CANARY), str(fixture("good", "bugfix", "input.jsonl")),
                                   "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.is_file())


if __name__ == "__main__":
    unittest.main()
