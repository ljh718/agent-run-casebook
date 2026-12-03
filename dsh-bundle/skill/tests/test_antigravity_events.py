#!/usr/bin/env python3
"""test_antigravity_events.py — Antigravity transcript_full.jsonl 适配器（agy-transcript-1）回归。

覆盖：来源类型嗅探（首行为 SYSTEM 记录仍可识别）、<USER_REQUEST> 任务目标提取、
PLANNER_RESPONSE 文本 + 工具调用、结果按顺序配对与状态映射、无结果 / 无调用的告警、
验证记录口径（仅 run_command 结果计入验证记录）、结构排除（SYSTEM / thinking）、
截断版提示、未知状态词透传、合成格式不受影响、确定性、args / thinking 不进入产物。
样本为人工构造的合成 transcript（tests/fixtures/good/antigravity/transcript_full.jsonl）。
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _helpers
from _helpers import fixture

import antigravity_events as agy
import build_casebook as bc
import normalize as nz
import runmodel as rm

FIXTURE = fixture("good", "antigravity", "transcript_full.jsonl")
SCRIPTS_DIR = _helpers.SCRIPTS_DIR


def _claim(run, prefix):
    hits = [c for c in run["claims"] if c["text"].startswith(prefix)]
    assert len(hits) == 1, prefix
    return hits[0]


def _parse(records):
    text = "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n"
    events, inputs, warnings, degradations, state = nz._parse_jsonl_text(text, 1, "t.jsonl")
    return nz.assemble_run_model("antigravity-jsonl", events, inputs, warnings, degradations, 0, state)


class TestAntigravityFixture(unittest.TestCase):
    """端到端：合成 transcript 样本经完整归一化管线的结果。"""

    @classmethod
    def setUpClass(cls):
        cls.model, cls.report = nz.parse_input(FIXTURE)
        cls.blob = json.dumps(cls.model, ensure_ascii=False)

    def test_kind_detected_from_system_first_line(self):
        """首行是 SYSTEM 记录：仍按记录形态识别为 Antigravity transcript。"""
        self.assertEqual(nz.detect_input(FIXTURE), "antigravity-jsonl")
        self.assertEqual(self.model["source"]["mode"], "full")

    def test_contract_locked(self):
        self.assertEqual(self.model["source"]["contract_version"], "agy-transcript-1")
        self.assertIn("agy-transcript-1", rm.LOCKED_CONTRACT_VERSIONS)
        self.assertNotIn("CONTRACT_VERSION_MISMATCH", [w["code"] for w in self.model["warnings"]])

    def test_counts(self):
        self.assertEqual(len(self.model["steps"]), 8)
        self.assertEqual(len(self.model["tool_calls"]), 5)
        self.assertEqual(len(self.model["claims"]), 8)
        self.assertIsNone(self.model["task"]["title"])

    def test_goal_extracted_from_user_request(self):
        self.assertEqual(self.model["task"]["goal"],
                         "The API test is failing. Fix it and rerun the tests.")
        self.assertNotIn("ADDITIONAL_METADATA", self.blob)
        self.assertNotIn("demo-api", self.blob)

    def test_calls_and_results_pairing(self):
        rows = [(tc["name"], tc["call_id"], tc["status"]) for tc in self.model["tool_calls"]]
        self.assertEqual(rows, [
            ("view_file", "agy-3-0", "ok"),
            ("run_command", "agy-5-0", "fail"),
            ("ask_question", "agy-8-0", None),  # 没有结果记录：不补
            ("replace_file_content", "agy-10-0", "ok"),
            ("run_command", "agy-13-0", "ok"),
        ])

    def test_verification_scope_only_run_command(self):
        levels = {p: _claim(self.model, p)["evidence_level"]
                  for p in ("I'll view the failing test", "Reproduced the failure:",
                            "Fixed the missing issuer", "All tests succeeded")}
        self.assertEqual(levels, {
            "I'll view the failing test": "self-report",
            "Reproduced the failure:": "failed",
            "Fixed the missing issuer": "tool-evidence",
            "All tests succeeded": "external-verification"})
        self.assertEqual(_claim(self.model, "All tests succeeded.")["verification_refs"], ["tc-5"])

    def test_exclusions_and_warnings(self):
        self.assertEqual(self.model["source"]["exclusions"], [
            {"code": "SYSTEM_RECORD", "count": 2},
            {"code": "HIDDEN_REASONING", "count": 2}])
        codes = sorted(w["code"] for w in self.model["warnings"])
        self.assertEqual(codes, [
            "INPUT_TRUNCATED", "STRUCT_EXCLUDED", "STRUCT_EXCLUDED", "STRUCT_EXCLUDED",
            "STRUCT_EXCLUDED", "TOOL_RESULT_MISSING", "UNPAIRED_TOOL_RESULT"])
        missing = [w for w in self.model["warnings"] if w["code"] == "TOOL_RESULT_MISSING"][0]
        self.assertIn("ask_question", missing["detail"])

    def test_hidden_and_args_values_absent(self):
        for needle in ("Need to open the test file", "Run the single failing test",
                       "AbsolutePath", "CommandLine", "Which issuer config",
                       "Workspace context loaded", "formatted_output", "Final diff summary"):
            self.assertNotIn(needle, self.blob, needle)

    def test_times_utc_iso(self):
        self.assertEqual(self.model["task"]["started_at"], "2026-11-30T02:20:05+00:00")
        self.assertEqual(self.model["task"]["ended_at"], "2026-11-30T02:21:14+00:00")
        self.assertEqual(self.model["metrics"], {"duration_ms": 69000})

    def test_scope_note_rendered(self):
        html = bc.render_html(self.model)
        self.assertIn("只有命令执行类工具（run_command）的结果状态计入验证记录", html)
        md = bc.render_markdown(self.model)
        self.assertIn("验证记录口径：该来源（Antigravity 会话记录）", md)
        self.assertIn("来源类型：antigravity-jsonl（契约版本 agy-transcript-1）", md)


class TestUnits(unittest.TestCase):
    def test_recognition(self):
        ok = {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-11-30T02:26:53Z"}
        self.assertTrue(agy.is_antigravity_record(ok))
        self.assertFalse(agy.is_antigravity_record({"source": "MODEL", "type": ""}))
        self.assertFalse(agy.is_antigravity_record({"type": "user", "text": "合成", "step_index": 1}))
        self.assertFalse(agy.is_antigravity_record({"source": "OTHER", "type": "X", "step_index": 1}))
        self.assertFalse(agy.is_antigravity_record(None))

    def test_user_text_extraction(self):
        self.assertEqual(agy.user_text("<USER_REQUEST>\n  Fix it \n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"), "Fix it")
        self.assertEqual(agy.user_text("plain request"), "plain request")
        self.assertEqual(agy.user_text(None), "")

    def test_unknown_status_passthrough_warns(self):
        """词表外状态词透传：decide_evidence 降档并告警，不静默当作通过。"""
        run, _ = _parse([
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "content": "Done.", "tool_calls": [{"name": "run_command"}]},
            {"step_index": 2, "source": "MODEL", "type": "RUN_COMMAND", "status": "CANCELLED", "content": None},
        ])
        self.assertEqual(_claim(run, "Done.")["evidence_level"], "tool-evidence")
        self.assertIn("EVIDENCE_STATUS_UNKNOWN", [w["code"] for w in run["warnings"]])

    def test_pending_not_paired_across_planner_turns(self):
        """没有结果记录的调用不与下一轮之后的结果错配。"""
        run, _ = _parse([
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "tool_calls": [{"name": "ask_question"}]},
            {"step_index": 2, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "answer"},
            {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "content": "Done.", "tool_calls": [{"name": "run_command"}]},
            {"step_index": 4, "source": "MODEL", "type": "RUN_COMMAND", "status": "ERROR", "content": "boom"},
        ])
        rows = [(tc["name"], tc["status"]) for tc in run["tool_calls"]]
        self.assertEqual(rows, [("ask_question", None), ("run_command", "fail")])
        self.assertEqual(_claim(run, "Done.")["evidence_level"], "failed")
        self.assertEqual([w["code"] for w in run["warnings"]].count("TOOL_RESULT_MISSING"), 1)

    def test_multiple_results_pair_in_order(self):
        run, _ = _parse([
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "tool_calls": [{"name": "view_file"}, {"name": "run_command"}, {"name": "view_file"}]},
            {"step_index": 2, "source": "MODEL", "type": "VIEW_FILE", "status": "DONE"},
            {"step_index": 3, "source": "MODEL", "type": "RUN_COMMAND", "status": "ERROR"},
            {"step_index": 4, "source": "MODEL", "type": "VIEW_FILE", "status": "DONE"},
        ])
        rows = [(tc["call_id"], tc["status"]) for tc in run["tool_calls"]]
        self.assertEqual(rows, [("agy-1-0", "ok"), ("agy-1-1", "fail"), ("agy-1-2", "ok")])

    def test_unpaired_result_is_unknown_only(self):
        run, _ = _parse([
            {"step_index": 1, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "orphan"},
        ])
        self.assertEqual(run["steps"], [])
        self.assertEqual(run["tool_calls"], [])
        self.assertEqual([w["code"] for w in run["warnings"]], ["UNPAIRED_TOOL_RESULT"])

    def test_system_and_user_explicit_unknown_types(self):
        run, _ = _parse([
            {"step_index": 1, "source": "SYSTEM", "type": "CHECKPOINT", "status": "DONE", "content": None},
            {"step_index": 2, "source": "USER_EXPLICIT", "type": "SOMETHING_ELSE", "status": "DONE", "content": "x"},
        ])
        self.assertEqual(run["source"]["exclusions"], [{"code": "SYSTEM_RECORD", "count": 1}])
        self.assertTrue(any("USER_EXPLICIT 记录类型未识别" in w["detail"] for w in run["warnings"]))


class TestSyntheticUnaffected(unittest.TestCase):
    def test_synthetic_records_still_take_legacy_path(self):
        text = "\n".join([
            json.dumps({"type": "system", "text": "系统注入"}),
            json.dumps({"type": "user", "text": "修复登录测试", "source": "u"}),
            json.dumps({"type": "assistant", "text": "已修复。"}),
        ]) + "\n"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "synthetic.jsonl"
            p.write_text(text, encoding="utf-8")
            self.assertEqual(nz.detect_input(p), "dsh-jsonl")
            run, _ = nz.parse_input(p)
        self.assertEqual(run["source"]["contract_version"], "v2")
        self.assertEqual(run["task"]["goal"], "修复登录测试")


class TestRebuildByteIdentical(unittest.TestCase):
    def test_model_level_identical(self):
        dump = lambda r: json.dumps(r, ensure_ascii=False, sort_keys=True)
        run1, _ = nz.parse_input(FIXTURE)
        run2, _ = nz.parse_input(FIXTURE)
        self.assertEqual(dump(run1), dump(run2))

    def test_cli_products_identical(self):
        def build(outdir):
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "casebook.py"), "all",
                 str(FIXTURE), "--out", outdir],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            return {name: (Path(outdir) / name).read_bytes()
                    for name in ("casebook.html", "casebook.md", "run.json")}

        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            first = build(td1)
            second = build(td2)
        self.assertEqual(first, second)
        self.assertIn("验证记录口径".encode("utf-8"), first["casebook.html"])


if __name__ == "__main__":
    unittest.main()
