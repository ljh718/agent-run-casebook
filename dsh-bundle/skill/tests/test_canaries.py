#!/usr/bin/env python3
"""test_canaries.py — 真实语料金丝雀回归入口 --canaries：空清单空操作、登记项通过与失败路径。"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import _helpers
from _helpers import SKILL_ROOT, fixture

import casebook as cb
import make_canary as mc
import zstd_in as zi


def run(manifest):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cb.run_canaries(str(manifest))
    return code, out.getvalue()


def write_manifest(td, entries):
    path = Path(td) / "manifest.json"
    path.write_text(json.dumps({"canaries": entries}, ensure_ascii=False), encoding="utf-8")
    return path


def make_canary_in(td, name="canary.jsonl"):
    out = Path(td) / name
    with contextlib.redirect_stdout(io.StringIO()):
        code = mc.main([str(fixture("good", "claude-code", "session.jsonl")), "--out", str(out)])
    assert code == 0, "金丝雀样本生成失败"
    return str(out)


class TestCanaries(unittest.TestCase):
    def test_repo_manifest_is_empty_noop(self):
        manifest = SKILL_ROOT / "tests" / "real-corpus" / "manifest.json"
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["canaries"], [])
        code, stdout = run(manifest)
        self.assertEqual(code, 0)
        self.assertIn("无金丝雀样本", stdout)
        self.assertIn("tests/real-corpus/manifest.json", stdout)

    def test_missing_manifest_is_noop(self):
        self.assertEqual(run("/nonexistent/manifest.json")[0], 0)

    def test_registered_canary_passes(self):
        with tempfile.TemporaryDirectory() as td:
            good = {"name": "cc-sample", "input": make_canary_in(td), "kind": "claude-code-jsonl",
                    "contract_version": "cc-jsonl-1", "min": {"steps": 5, "tool_calls": 3}}
            code, stdout = run(write_manifest(td, [good]))
            self.assertEqual(code, 0, stdout)
            self.assertIn("[通过] cc-sample: kind=claude-code-jsonl, contract=cc-jsonl-1, "
                          "steps=5, tool_calls=4", stdout)
            self.assertIn("回归全过（1 例，跳过 0 例）", stdout)
            self.assertEqual(run(write_manifest(td, []))[0], 0)

    def test_mismatches_fail_with_exit_6(self):
        with tempfile.TemporaryDirectory() as td:
            good = {"name": "cc-sample", "input": make_canary_in(td), "kind": "claude-code-jsonl",
                    "contract_version": "cc-jsonl-1", "min": {"steps": 5}}
            cases = (
                (dict(good, kind="dsh-jsonl"), "kind 期望 dsh-jsonl，实际 claude-code-jsonl"),
                (dict(good, contract_version="v4"), "contract_version 期望 v4，实际 cc-jsonl-1"),
                (dict(good, min={"tool_calls": 99}), "tool_calls 少于下限 99（实际 4）"),
                (dict(good, min={"tokens": 1}), "min 含未知指标 tokens"),
            )
            for entry, needle in cases:
                with self.subTest(needle=needle):
                    code, stdout = run(write_manifest(td, [entry]))
                    self.assertEqual(code, 6)
                    self.assertIn(needle, stdout)

    def test_failing_input_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            entry = {"name": "leaky", "input": str(fixture("bad", "leak-marker.jsonl"))}
            code, stdout = run(write_manifest(td, [entry]))
            self.assertEqual(code, 6)
            self.assertIn("leaky: exit 5", stdout)

    def test_zstd_requirement_skipped_without_backend(self):
        entry = {"name": "zst", "input": "/nonexistent/session.jsonl.zstd", "requires": "zstd"}
        with tempfile.TemporaryDirectory() as td:
            code, stdout = run(write_manifest(td, [entry]))
        if zi.backend() is None:
            self.assertEqual(code, 0)
            self.assertIn("[跳过] zst", stdout)
            self.assertIn("跳过 1 例", stdout)
        else:
            self.assertEqual(code, 6)


if __name__ == "__main__":
    unittest.main()
