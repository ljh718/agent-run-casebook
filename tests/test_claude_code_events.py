#!/usr/bin/env python3
"""test_claude_code_events.py — Claude Code 会话 JSONL 适配器（cc-jsonl-1）回归。

覆盖：来源类型嗅探（首行为 summary 仍可识别）、summary 标题、流式记录合并
（累积替换 / 新块拼接 / 结束时刻取最后一条）、tool_use ↔ tool_result 配对与状态、
验证记录口径（仅 Bash 结果计入验证记录）、结构排除（system / isSidechain / isMeta /
不在主链）、链断裂不排除、未知字段首次告警、合成格式不受影响、ZIP 成员、
确定性、环境字段（cwd / gitBranch / toolUseResult）不进入产物。
样本为人工构造的合成会话（tests/fixtures/good/claude-code/session.jsonl），无真实数据。
"""

import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import _helpers
from _helpers import fixture

import build_casebook as bc
import claude_code_events as cc
import normalize as nz
import runmodel as rm

FIXTURE = fixture("good", "claude-code", "session.jsonl")
SCRIPTS_DIR = _helpers.SCRIPTS_DIR


def _lines():
    return FIXTURE.read_text(encoding="utf-8").splitlines()


def _parse_lines(lines, ordinal=1):
    return nz._parse_jsonl_text("\n".join(lines) + "\n", ordinal, "session.jsonl")


def _claim(run, prefix):
    hits = [c for c in run["claims"] if c["text"].startswith(prefix)]
    assert len(hits) == 1, prefix
    return hits[0]


class TestClaudeCodeFixture(unittest.TestCase):
    """端到端：合成会话样本经完整归一化管线的结果。"""

    @classmethod
    def setUpClass(cls):
        cls.model, cls.report = nz.parse_input(FIXTURE)
        cls.blob = json.dumps(cls.model, ensure_ascii=False)

    def test_kind_detected_from_summary_first_line(self):
        """首行是 summary 记录：仍按记录形态识别为 Claude Code 会话。"""
        self.assertEqual(nz.detect_input(FIXTURE), "claude-code-jsonl")
        self.assertEqual(self.model["source"]["kind"], "claude-code-jsonl")
        self.assertEqual(self.model["source"]["mode"], "full")

    def test_contract_locked(self):
        self.assertEqual(self.model["source"]["contract_version"], "cc-jsonl-1")
        self.assertIn("cc-jsonl-1", rm.LOCKED_CONTRACT_VERSIONS)
        self.assertNotIn("CONTRACT_VERSION_MISMATCH", [w["code"] for w in self.model["warnings"]])

    def test_counts(self):
        self.assertEqual(len(self.model["steps"]), 5)
        self.assertEqual(len(self.model["tool_calls"]), 4)
        self.assertEqual(len(self.model["claims"]), 5)

    def test_title_from_summary_and_goal(self):
        self.assertEqual(self.model["task"]["title"], "Fix failing login test")
        self.assertEqual(self.model["task"]["goal"],
                         "The login test is failing. Please fix it and rerun the tests.")

    def test_streamed_records_merged(self):
        """同一 message.id 的累积两条记录 → 一个 assistant 事件，文本与时间取后者。"""
        last = self.model["steps"][-1]
        self.assertEqual(last["text"], "Done. All tests pass. The fix is in src/login.ts.")
        self.assertEqual(last["source_ref"], "s1/L18/j/message.content")
        self.assertEqual(self.model["task"]["ended_at"], "2026-11-20T01:01:13+00:00")

    def test_no_text_record_only_tool_call(self):
        """同 message.id 的无文本记录不产生空 assistant 事件，工具调用仍归属前一步骤窗口。"""
        self.assertEqual(self.model["steps"][3]["tool_call_ids"], ["tc-3", "tc-4"])
        self.assertTrue(all(s["title"] != "助手回复" for s in self.model["steps"]))

    def test_tool_result_pairing_and_status(self):
        by_id = {tc["call_id"]: tc for tc in self.model["tool_calls"]}
        self.assertEqual([tc["call_id"] for tc in self.model["tool_calls"]],
                         ["toolu_01", "toolu_02", "toolu_03", "toolu_04"])
        self.assertEqual([by_id[k]["status"] for k in ("toolu_01", "toolu_02", "toolu_03", "toolu_04")],
                         ["ok", "fail", "ok", "ok"])

    def test_verification_scope_only_bash(self):
        """只有 Bash 结果计入验证记录：Read / Edit 结果不升级也不降级主张。"""
        levels = {p: _claim(self.model, p)["evidence_level"]
                  for p in ("I'll read the failing test", "Reproduced the failure:",
                            "Fixed the missing refresh", "Done. All tests pass.")}
        self.assertEqual(levels, {
            "I'll read the failing test": "self-report",
            "Reproduced the failure:": "failed",
            "Fixed the missing refresh": "tool-evidence",
            "Done. All tests pass.": "external-verification"})
        self.assertEqual(_claim(self.model, "Reproduced the failure:")["verification_refs"], ["tc-2"])
        self.assertEqual(_claim(self.model, "Done. All tests pass.")["verification_refs"], ["tc-4"])

    def test_exclusions(self):
        self.assertEqual(self.model["source"]["exclusions"], [
            {"code": "SYSTEM_RECORD", "count": 1},
            {"code": "SIDECHAIN_RECORD", "count": 1},
            {"code": "META_RECORD", "count": 1},
            {"code": "OFF_CHAIN_RECORD", "count": 2}])
        codes = [w["code"] for w in self.model["warnings"]]
        self.assertIn("OFF_CHAIN_RECORDS", codes)
        self.assertNotIn("CHAIN_INCOMPLETE", codes)

    def test_excluded_and_env_values_absent(self):
        for needle in ("/home/dev/demo", "gitBranch", "toolUseResult", "<model>",
                       "system-reminder", "todo list is empty",
                       "Also refactor the test helpers", "helpers are refactored",
                       "all fixtures indexed", "requestId", "req_001", "costUSD", "0.0123"):
            self.assertNotIn(needle, self.blob, needle)

    def test_unknown_field_warned_once(self):
        """未知顶层键：首次出现告警一次；标量原值保留在事件的 unknown_fields。"""
        hits = [w for w in self.model["warnings"]
                if w["code"] == "UNKNOWN_FIELD" and "futureField" in w["detail"]]
        self.assertEqual(len(hits), 1)
        self.assertEqual(self.model["steps"][0]["unknown_fields"],
                         [{"name": "futureField", "source_ref": "s1/L4", "value": "x1"}])

    def test_unknown_record_type_kept_as_unknown(self):
        hits = [w for w in self.model["warnings"] if "queue-operation" in w.get("detail", "")]
        self.assertEqual(len(hits), 1)
        # 不在主链判定范围内：不计入 OFF_CHAIN
        self.assertEqual(self.model["source"]["exclusions"][3], {"code": "OFF_CHAIN_RECORD", "count": 2})

    def test_times_utc_iso(self):
        self.assertEqual(self.model["task"]["started_at"], "2026-11-20T01:00:00+00:00")
        self.assertEqual(self.model["metrics"], {"duration_ms": 73000})

    def test_verification_scope_note_rendered(self):
        html = bc.render_html(self.model)
        self.assertIn("只有命令执行类工具（Bash）的结果状态计入验证记录", html)
        md = bc.render_markdown(self.model)
        self.assertIn("验证记录口径：", md)
        self.assertIn("来源类型：claude-code-jsonl（契约版本 cc-jsonl-1）", md)
        self.assertIn("子代理记录（isSidechain） ×1", html)
        self.assertIn("不在主链上的记录（分支 / 回退）×2", html)


class TestChain(unittest.TestCase):
    def test_broken_chain_keeps_everything(self):
        """父节点不在文件中（压缩 / 续接）：不排除任何记录并出 CHAIN_INCOMPLETE。"""
        lines = [ln for ln in _lines() if json.loads(ln).get("uuid") != "u-001"]
        events, _inputs, warnings, _d, state = _parse_lines(lines)
        cc.finish_events(events, warnings, state)
        run, _ = nz.assemble_run_model("claude-code-jsonl", events,
                                       [{"ordinal": 1, "name": "session.jsonl", "record_count": len(lines)}],
                                       warnings, [], 0, state)
        codes = [w["code"] for w in run["warnings"]]
        self.assertIn("CHAIN_INCOMPLETE", codes)
        self.assertNotIn("OFF_CHAIN_RECORDS", codes)
        self.assertNotIn({"code": "OFF_CHAIN_RECORD", "count": 2}, run["source"]["exclusions"])
        titles = [s["title"] for s in run["steps"]]
        self.assertIn("Done, the test helpers are refactored.", titles)

    def test_no_chain_is_noop(self):
        events, _inputs, warnings, _d, state = _parse_lines(
            ['{"type": "user", "text": "合成格式"}',
             '{"type": "assistant", "text": "完成"}'])
        cc.finish_events(events, warnings, state)
        self.assertEqual([ev["etype"] for ev in events], ["user", "assistant"])


class TestUnits(unittest.TestCase):
    def _events(self, records):
        warnings, state, events = [], {}, []
        for line_no, rec in enumerate(records, 1):
            events.extend(cc.record_events(rec, line_no, "s1", warnings, state))
        cc.finish_events(events, warnings, state)
        return events, warnings, state

    def test_verification_flags(self):
        events, _w, _s = self._events([
            {"type": "assistant", "uuid": "a", "message": {"id": "m", "content": [
                {"type": "tool_use", "id": "t1", "name": "Read"},
                {"type": "tool_use", "id": "t2", "name": "Bash"}]}},
            {"type": "user", "uuid": "b", "parentUuid": "a", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1"},
                {"type": "tool_result", "tool_use_id": "t2", "is_error": True}]}},
        ])
        flags = {ev["tool_call_id"]: (ev["status"], ev["is_verification"])
                 for ev in events if ev["etype"] == "tool_result"}
        self.assertEqual(flags, {"t1": ("ok", False), "t2": ("fail", True)})

    def test_unmatched_result_not_verification(self):
        events, _w, _s = self._events([
            {"type": "user", "uuid": "b", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "missing"}]}},
        ])
        self.assertFalse(events[0]["is_verification"])

    def test_delta_text_blocks_joined(self):
        events, _w, _s = self._events([
            {"type": "assistant", "uuid": "a", "message": {"id": "m", "content": [{"type": "text", "text": "Part one."}]}},
            {"type": "assistant", "uuid": "b", "parentUuid": "a",
             "message": {"id": "m", "content": [{"type": "text", "text": "Part two."}]}},
        ])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["text"], "Part one.\nPart two.")

    def test_string_content_and_meta_exclusion(self):
        events, warnings, state = self._events([
            {"type": "user", "uuid": "a", "isMeta": True, "message": {"role": "user", "content": "injected"}},
            {"type": "user", "uuid": "b", "parentUuid": "a", "message": {"role": "user", "content": "hello"}},
        ])
        self.assertEqual([(ev["etype"], ev["text"]) for ev in events], [("user", "hello")])
        self.assertEqual(state["meta_records"], 1)
        self.assertEqual(warnings[0]["code"], "STRUCT_EXCLUDED")

    def test_later_root_keeps_earlier_history(self):
        """上下文压缩后的新根（parentUuid 为空但不是首条记录）：历史不当成分支删除。"""
        events, warnings, state = self._events([
            {"type": "user", "uuid": "a", "message": {"content": "before compact"}},
            {"type": "assistant", "uuid": "b", "parentUuid": "a",
             "message": {"content": [{"type": "text", "text": "Done before compact."}]}},
            {"type": "user", "uuid": "c", "message": {"content": "after compact"}},
            {"type": "assistant", "uuid": "d", "parentUuid": "c",
             "message": {"content": [{"type": "text", "text": "Done after compact."}]}},
        ])
        self.assertEqual(len(events), 4)
        self.assertIn("CHAIN_INCOMPLETE", [w["code"] for w in warnings])
        self.assertNotIn("off_chain_records", state)

    def test_recognition(self):
        base = {"type": "assistant", "message": {"role": "assistant"}, "uuid": "u"}
        self.assertTrue(cc.is_claude_code_record(base))
        self.assertFalse(cc.is_claude_code_record({"type": "assistant", "message": {"role": "assistant"}}))
        self.assertFalse(cc.is_claude_code_record({"type": "assistant", "text": "合成", "uuid": "u"}))
        self.assertTrue(cc.is_claude_code_record({"type": "summary", "summary": "标题"}))
        self.assertFalse(cc.is_claude_code_record({"type": "system", "text": "合成 system 记录"}))
        self.assertTrue(cc.is_claude_code_record({"type": "queue-operation", "uuid": "u", "sessionId": "s"}))


class TestSyntheticUnaffected(unittest.TestCase):
    def test_synthetic_records_still_take_legacy_path(self):
        """合成格式（无 message / uuid）不被适配器截获：system 仍整体排除，文本照常解析。"""
        text = "\n".join([
            json.dumps({"type": "system", "text": "系统注入"}),
            json.dumps({"type": "user", "text": "修复登录测试"}),
            json.dumps({"type": "assistant", "text": "已修复。"}),
            json.dumps({"type": "tool", "callId": "c1", "name": "Bash"}),
            json.dumps({"type": "tool", "toolCallId": "c1", "status": "pass"}),
        ]) + "\n"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "synthetic.jsonl"
            p.write_text(text, encoding="utf-8")
            self.assertEqual(nz.detect_input(p), "dsh-jsonl")
            run, _ = nz.parse_input(p)
        self.assertEqual(run["source"]["contract_version"], "v2")
        self.assertEqual(run["source"]["exclusions"], [{"code": "SYSTEM_RECORD", "count": 1}])
        self.assertEqual([c["evidence_level"] for c in run["claims"]], ["external-verification"])


class TestZipMember(unittest.TestCase):
    def test_claude_code_member_in_zip(self):
        """ZIP 内成员按记录逐条识别：容器类型不变，契约与排除按适配器口径。"""
        with tempfile.TemporaryDirectory() as td:
            zpath = Path(td) / "export.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.write(FIXTURE, "session.jsonl")
            run, _ = nz.parse_input(zpath)
        self.assertEqual(run["source"]["kind"], "dsh-zip")
        self.assertEqual(run["source"]["contract_version"], "cc-jsonl-1")
        self.assertEqual(run["task"]["title"], "Fix failing login test")
        self.assertEqual(len(run["steps"]), 5)
        self.assertEqual(run["source"]["exclusions"][3], {"code": "OFF_CHAIN_RECORD", "count": 2})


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
        self.assertNotIn(b"/home/dev/demo", first["run.json"])
        self.assertIn("验证记录口径".encode("utf-8"), first["casebook.html"])


if __name__ == "__main__":
    unittest.main()
