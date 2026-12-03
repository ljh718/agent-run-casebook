#!/usr/bin/env python3
"""adapter_util.py — 第三方会话格式适配器的共用小工具（Claude Code / Antigravity）。

两个适配器与 dsh_events 一样产出 normalize 的统一内部事件；这里只放它们
共用的部分：事件工厂、文本块拼接、时间解析、未知键收集与结构排除计数。
不含任何格式语义。"""

from datetime import datetime

try:
    from . import runmodel as rm
except ImportError:  # 直接以脚本目录为 sys.path 运行时
    import runmodel as rm


def event(etype, ref, ts, hint, origin, **kw):
    ev = {"etype": etype, "ref": ref, "ts": ts, "text": "", "name": "",
          "call_id": None, "tool_call_id": None, "status": None,
          "duration_ms": None, "path": None, "kind": None,
          "tokens": None, "cost": None, "order": 0, "origin": origin,
          "contract_hint": hint, "unknown_fields": []}
    ev.update(kw)
    return ev


def parse_ts(value):
    if value is None:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def text_of_blocks(blocks):
    """content 块列表中 text 块按序拼接（非空块以换行连接，确定性）。"""
    if not isinstance(blocks, list):
        return ""
    parts = [str(b.get("text", "") or "") for b in blocks
             if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(p for p in parts if p)


def unknown_keys(record, known, base_ref, warnings, state, seen_key):
    """顶层未知键：保留字段名 + source_ref（标量另存原值），不猜语义。
    警告按键去重（state[seen_key]），同一键只在首次出现时告警一次。"""
    seen = state.setdefault(seen_key, set())
    unknown = []
    for key, value in record.items():
        if key in known or key in rm.CONTRACT_KNOWN_KEYS:
            continue
        entry = {"name": key, "source_ref": base_ref}
        if isinstance(value, (str, int, float, bool)) or value is None:
            entry["value"] = value
        unknown.append(entry)
        if key not in seen:
            seen.add(key)
            warnings.append({"code": "UNKNOWN_FIELD", "source_ref": base_ref,
                             "detail": "未识别字段（未解读，按首次出现告警）: {}".format(key)})
    return unknown


def exclude(state, state_key, warnings, base_ref, detail):
    """结构排除：计数 + 警告（值不保留，不进入运行模型）。"""
    state[state_key] = state.get(state_key, 0) + 1
    warnings.append({"code": "STRUCT_EXCLUDED", "source_ref": base_ref, "detail": detail})
