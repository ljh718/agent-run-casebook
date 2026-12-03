#!/usr/bin/env python3
"""antigravity_events.py — Google Antigravity 会话 transcript JSONL 解析（契约 agy-transcript-1）。

来源：brain/<会话 id>/.system_generated/logs/transcript_full.jsonl（用户明确提供的
文件；.pb / SQLite 等二进制存储不在范围内，本技能也不扫描目录）。该格式没有
官方文档，映射口径来自多个开源读取器的交叉验证，见 references/antigravity-transcript.md：
- source=USER_EXPLICIT / type=USER_INPUT → user 事件（content 取 <USER_REQUEST> 内文，
  无该标签则取全文；<ADDITIONAL_METADATA> 等上下文不计入任务目标）
- source=MODEL / type=PLANNER_RESPONSE → assistant 事件（content）+ tool_calls[]
  → tool_call 事件。记录不带调用 id，按「行号-序号」生成确定性内部 id 用于配对
- 其余 source=MODEL 记录 → 工具结果，按顺序与本轮 PLANNER_RESPONSE 之后尚未配对
  的调用一一对应（status DONE → ok，ERROR → fail）；没有待配对调用时不猜语义，
  记 UNPAIRED_TOOL_RESULT。下一轮 PLANNER_RESPONSE 到来时仍未配对的调用按
  「无结果记录」保留（tool_result 缺失不补）并告警
- source=SYSTEM（SYSTEM_MESSAGE / CHECKPOINT 等）整体排除；thinking 字段整体排除
- 证据口径：只有命令执行类工具（run_command）的结果状态计入验证记录
"""

import re

try:
    from . import runmodel as rm
    from . import adapter_util as au
except ImportError:  # 直接以脚本目录为 sys.path 运行时
    import runmodel as rm
    import adapter_util as au

CONTRACT = "agy-transcript-1"
SOURCES = ("USER_EXPLICIT", "MODEL", "SYSTEM")
COMMAND_TOOLS = frozenset({"run_command"})
# 记录级已知键；formatted_output 属已知键但工具输出文本不进入运行模型（只用状态）
RECORD_KEYS = frozenset({"step_index", "source", "type", "status", "created_at",
                         "content", "thinking", "tool_calls", "truncated_fields",
                         "formatted_output"})
STATUS_MAP = {"DONE": "ok", "ERROR": "fail"}
_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)


def is_antigravity_record(record):
    if not isinstance(record, dict) or record.get("source") not in SOURCES:
        return False
    rtype = record.get("type")
    return isinstance(rtype, str) and bool(rtype.strip()) \
        and ("step_index" in record or "created_at" in record)


def user_text(content):
    if not isinstance(content, str):
        return ""
    m = _USER_REQUEST_RE.search(content)
    return m.group(1).strip() if m else content.strip()


def record_events(record, line_no, scope_prefix, warnings, state):
    """单条 transcript 记录 → 内部事件列表。state 为跨行共享计数器。"""
    ref_base = rm.make_ref(scope_prefix, line_no)
    source = record.get("source")
    rtype = str(record.get("type", "")).strip()
    ts = au.parse_ts(record.get("created_at"))
    if "thinking" in record:
        au.exclude(state, "excluded_fields", warnings, ref_base,
                   "隐藏推理字段已整体排除，值不进入运行模型: thinking")
    unknown = au.unknown_keys(record, RECORD_KEYS, ref_base, warnings, state, "agy_seen_unknown")
    if record.get("truncated_fields"):
        warnings.append({"code": "INPUT_TRUNCATED", "source_ref": ref_base,
                         "detail": "该 transcript 为截断版（字段超长被截断），请优先提供 transcript_full.jsonl"})
    raw_status = record.get("status")
    status = STATUS_MAP.get(raw_status)
    if status is None and isinstance(raw_status, str) and raw_status.strip():
        status = raw_status.strip()

    def mk(etype, jpath="", with_unknown=False, **kw):
        return au.event(etype, rm.make_ref(scope_prefix, line_no, jpath) if jpath else ref_base,
                        ts, CONTRACT, kw.pop("origin", rtype),
                        unknown_fields=unknown if with_unknown else [], **kw)

    def unknown_record(detail, code="UNKNOWN_FIELD"):
        warnings.append({"code": code, "source_ref": ref_base, "detail": detail})
        return [mk("unknown")]

    if source == "SYSTEM":
        au.exclude(state, "excluded_records", warnings, ref_base,
                   "Antigravity SYSTEM 记录整体排除（{}），不进入运行模型".format(rtype))
        return []
    if source == "USER_EXPLICIT":
        if rtype == "USER_INPUT":
            return [mk("user", "content", with_unknown=True, origin="user",
                       text=user_text(record.get("content")))]
        return unknown_record("USER_EXPLICIT 记录类型未识别（未解读，仅保留来源引用）: {}".format(rtype))

    pending = state.setdefault("agy_pending", {}).setdefault(scope_prefix, [])
    if rtype == "PLANNER_RESPONSE":
        if pending:
            warnings.append({"code": "TOOL_RESULT_MISSING", "source_ref": ref_base,
                             "detail": "上一轮 PLANNER_RESPONSE 的 {} 个工具调用在本轮回复前没有结果记录，"
                                       "按无结果保留: {}".format(len(pending), ", ".join(
                                           sorted({p.get("name", "") for p in pending})))})
            del pending[:]
        events = []
        text = str(record.get("content") or "")
        if text.strip():
            events.append(mk("assistant", "content", with_unknown=True, origin="assistant", text=text))
        calls = record.get("tool_calls")
        if isinstance(calls, list):
            for idx, call in enumerate(calls):
                if not isinstance(call, dict):
                    continue
                # 记录不带调用 id：按「行号-序号」生成确定性内部 id，仅用于配对
                ev = mk("tool_call", "tool_calls[{}]".format(idx), origin="assistant",
                        name=str(call.get("name") or ""),
                        call_id="agy-{}-{}".format(line_no, idx))
                events.append(ev)
                pending.append(ev)
        if not events:
            return unknown_record("PLANNER_RESPONSE 既无文本也无工具调用（未解读，仅保留来源引用）")
        return events

    if pending:
        call = pending.pop(0)
        return [mk("tool_result", origin="tool", tool_call_id=call["call_id"], status=status,
                   is_verification=str(call.get("name", "")).lower() in COMMAND_TOOLS)]
    return unknown_record("MODEL 记录没有待配对的工具调用（未解读，仅保留来源引用）: {}".format(
        rtype), code="UNPAIRED_TOOL_RESULT")
