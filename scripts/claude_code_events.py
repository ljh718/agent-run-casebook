#!/usr/bin/env python3
"""claude_code_events.py — Claude Code 会话 JSONL 解析（契约 cc-jsonl-1）。

来源：~/.claude/projects/<项目>/<会话>.jsonl（用户明确提供的文件；本技能不扫描）。
映射口径见 references/claude-code-jsonl.md，要点：

- user 记录：message.content 字符串 / text 块 → user 事件；tool_result 块 →
  tool_result 事件（tool_use_id；is_error → fail，否则 ok）
- assistant 记录：text 块 → assistant 事件；tool_use 块 → tool_call 事件（id / name）。
  同一 message.id 的流式多条记录由 finish_events 合并为一个 assistant 事件
- summary 记录 → 标题；system 记录、isSidechain（子代理）、isMeta（注入）记录
  整体排除（只计数与警告，值不保留）
- parentUuid 主链重建：从最后一条主链会话记录回溯到根，不在主链上的记录（分支 / 回退）
  排除并计数；链断裂（父节点不在文件中）或根节点不是文件首条会话记录（上下文压缩 /
  parentUuid 缺失）时不排除任何记录，出 CHAIN_INCOMPLETE（宁可全量保留，不误删历史）
- 证据口径：只有命令执行类工具（Bash）的结果状态计入验证记录；其他工具结果
  只更新调用状态（is_verification=False），不升级主张等级
- usage / costUSD 不计入指标（流式记录的 token 口径未核实，不估算）；
  cwd / gitBranch / version 等环境字段不进入运行模型
"""

try:
    from . import runmodel as rm
    from . import adapter_util as au
except ImportError:  # 直接以脚本目录为 sys.path 运行时
    import runmodel as rm
    import adapter_util as au

CONTRACT = "cc-jsonl-1"

# 记录级已知键（结构键与环境键：被消费或不渲染）；其余顶层键按未知字段告警一次。
# usage / costUSD 属已知键但不计入指标（流式记录的 token 口径未核实，不估算）
RECORD_KEYS = frozenset({
    "type", "uuid", "parentUuid", "sessionId", "timestamp", "message",
    "isSidechain", "userType", "cwd", "version", "gitBranch",
    "summary", "leafUuid", "subtype", "toolUseResult", "requestId",
    "isMeta", "content", "level", "usage", "costUSD",
})
COMMAND_TOOLS = frozenset({"Bash"})


def is_claude_code_record(record):
    """记录形态识别：user / assistant 记录带 message 对象与 uuid；summary 记录带
    summary 字符串；system 记录带 uuid / parentUuid / sessionId 之一。"""
    if not isinstance(record, dict):
        return False
    rtype = record.get("type")
    if rtype == "summary":
        return isinstance(record.get("summary"), str)
    if rtype in ("user", "assistant"):
        return isinstance(record.get("message"), dict) and isinstance(record.get("uuid"), str)
    if rtype == "system":
        return any(k in record for k in ("uuid", "parentUuid", "sessionId"))
    # 其他记录类型（queue-operation / file-history-snapshot 等）：带 uuid 与 sessionId
    # 即视为 Claude Code 记录，由 record_events 记为未知类型（不猜语义）
    return isinstance(record.get("type"), str) and isinstance(record.get("uuid"), str) \
        and isinstance(record.get("sessionId"), str)


def record_events(record, line_no, scope_prefix, warnings, state):
    """单条 Claude Code 记录 → 内部事件列表。state 为跨行共享计数器。"""
    ref_base = rm.make_ref(scope_prefix, line_no)
    rtype = str(record.get("type", "")).strip()
    ts = au.parse_ts(record.get("timestamp"))
    uuid = record.get("uuid")
    uuid = uuid if isinstance(uuid, str) and uuid else None

    # 主链信息：所有带 uuid 的记录都是链节点（含 system / isMeta / sidechain）；
    # 回溯起点取最后一条主链会话记录（user / assistant / system），根节点检查
    # 取首条主链会话记录
    chain = state.setdefault("cc_chain", {}).setdefault(
        scope_prefix, {"parent": {}, "nodes": set(), "main": []})
    if uuid:
        parent = record.get("parentUuid")
        chain["parent"][uuid] = parent if isinstance(parent, str) and parent else None
        chain["nodes"].add(uuid)
        if not record.get("isSidechain") and rtype in ("user", "assistant", "system"):
            chain["main"].append(uuid)

    def mk(etype, jpath="", **kw):
        ev = au.event(etype, rm.make_ref(scope_prefix, line_no, jpath) if jpath else ref_base,
                      ts, CONTRACT, kw.pop("origin", rtype), **kw)
        ev["_cc"] = True
        ev["_cc_uuid"] = uuid
        return ev

    if record.get("isSidechain"):
        au.exclude(state, "sidechain_records", warnings, ref_base,
                   "Claude Code 子代理记录（isSidechain）整体排除，不进入运行模型")
        return []
    if rtype == "system":
        au.exclude(state, "excluded_records", warnings, ref_base,
                   "Claude Code system 记录整体排除，不进入运行模型")
        return []
    if record.get("isMeta") is True:
        au.exclude(state, "meta_records", warnings, ref_base,
                   "Claude Code isMeta 记录（本地命令 / 注入内容）整体排除，不进入运行模型")
        return []
    if rtype == "summary":
        return [mk("title", "summary", text=str(record.get("summary") or ""))]
    if rtype == "user":
        msg = record["message"]
        content = msg.get("content")
        unknown = au.unknown_keys(record, RECORD_KEYS, ref_base, warnings, state, "cc_seen_unknown")
        events = []
        text = content if isinstance(content, str) else au.text_of_blocks(content)
        if text.strip():
            events.append(mk("user", "message.content", origin="user", text=text,
                             unknown_fields=unknown))
        if isinstance(content, list):
            for idx, block in enumerate(content):
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                events.append(mk("tool_result", "message.content[{}]".format(idx),
                                 origin="tool", unknown_fields=unknown,
                                 tool_call_id=block.get("tool_use_id"),
                                 status="fail" if block.get("is_error") else "ok",
                                 is_verification=False))
        return events
    if rtype == "assistant":
        msg = record["message"]
        content = msg.get("content")
        unknown = au.unknown_keys(record, RECORD_KEYS, ref_base, warnings, state, "cc_seen_unknown")
        events = []
        text = au.text_of_blocks(content)
        mid = msg.get("id")
        if text.strip():
            events.append(mk("assistant", "message.content", origin="assistant", text=text,
                             unknown_fields=unknown, _cc_msg_id=mid if isinstance(mid, str) else None))
        if isinstance(content, list):
            for idx, block in enumerate(content):
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                events.append(mk("tool_call", "message.content[{}]".format(idx), origin="assistant",
                                 name=str(block.get("name", "") or ""),
                                 call_id=block.get("id")))
        return events

    # 其他记录类型（如 queue-operation / file-history-snapshot）：不猜语义，
    # 计入有效记录防止 0 条误报，但不生成任何 user / assistant / claim 事件，
    # 也不参与主链判定
    warnings.append({"code": "UNKNOWN_FIELD", "source_ref": ref_base,
                     "detail": "未识别的 Claude Code 记录类型（未解读，仅保留来源引用）: {}".format(rtype)})
    return [au.event("unknown", ref_base, ts, CONTRACT, rtype)]


def finish_events(events, warnings, state):
    """文件级后处理（按作用域）：合并流式 assistant 记录、parentUuid 主链重建、
    标记验证记录。没有 Claude Code 事件时为空操作。"""
    scopes = sorted(state.get("cc_chain", {}))
    if not scopes:
        return
    _merge_turns(events, scopes)
    _apply_chain(events, warnings, state, scopes)
    _mark_verification(events, scopes)


def _merge_turns(events, scopes):
    """同一 message.id 的流式多条记录合并为一个 assistant 事件。
    文本口径：后记录以先记录文本开头 → 视为累积内容整体替换；先记录以后记录
    文本开头 → 保留先记录；否则视为新增文本块以换行拼接。"""
    heads = {}
    drop = set()
    for ev in events:
        if ev["etype"] != "assistant" or not ev.get("_cc_msg_id"):
            continue
        if ev["ref"].split("/")[0] not in scopes:
            continue
        key = (ev["ref"].split("/")[0], ev["_cc_msg_id"])
        head = heads.get(key)
        if head is None:
            heads[key] = ev
            continue
        if ev["text"]:
            if not head["text"] or ev["text"].startswith(head["text"]):
                head["text"] = ev["text"]
            elif not head["text"].startswith(ev["text"]):
                head["text"] = head["text"] + "\n" + ev["text"]
        if ev.get("ts") is not None:
            head["ts"] = ev["ts"]  # 结束时刻取同 id 的最后一条记录
        names = {u["name"] for u in head["unknown_fields"]}
        head["unknown_fields"] = head["unknown_fields"] + [
            u for u in ev["unknown_fields"] if u["name"] not in names]
        drop.add(id(ev))
    if drop:
        events[:] = [ev for ev in events if id(ev) not in drop]


def _apply_chain(events, warnings, state, scopes):
    """parentUuid 主链重建：从最后一条主链会话记录回溯到根；不在链上的记录排除。
    两种情况不排除任何记录并告警（宁可全量保留，不误删历史）：
      - 回溯中途父节点不在文件中（链断裂）；
      - 根节点不是文件首条会话记录（上下文压缩后的新根 / parentUuid 缺失），
        无法区分「分支」与「历史」。"""
    drop = set()
    for scope in scopes:
        chain = state["cc_chain"][scope]
        if not chain["main"]:
            continue
        on_chain, cur, complete = set(), chain["main"][-1], False
        while cur is not None and cur not in on_chain:
            on_chain.add(cur)
            parent = chain["parent"].get(cur)
            if parent is None:
                complete = True
                break
            if parent not in chain["parent"]:
                break
            cur = parent
        if not complete:
            warnings.append({"code": "CHAIN_INCOMPLETE", "source_ref": scope,
                             "detail": "parentUuid 链在文件中断裂，无法确认主链；按文件顺序全量保留，"
                                       "分支 / 回退的记录可能重复计入"})
            continue
        if chain["main"][0] not in on_chain:
            warnings.append({"code": "CHAIN_INCOMPLETE", "source_ref": scope,
                             "detail": "parentUuid 链的根节点不是文件首条会话记录（可能是上下文压缩"
                                       "或 parentUuid 缺失），无法区分分支与历史；按文件顺序全量保留"})
            continue
        with_events = _nodes_with_events(events, scope)
        off = {u for u in chain["nodes"] if u not in on_chain and u in with_events}
        if not off:
            continue
        state["off_chain_records"] = state.get("off_chain_records", 0) + len(off)
        warnings.append({"code": "OFF_CHAIN_RECORDS", "source_ref": scope,
                         "detail": "{} 条记录不在主链上（分支 / 回退），已排除，不进入运行模型".format(len(off))})
        drop.update(id(ev) for ev in events
                    if ev.get("_cc") and ev["ref"].split("/")[0] == scope and ev.get("_cc_uuid") in off)
    if drop:
        events[:] = [ev for ev in events if id(ev) not in drop]


def _nodes_with_events(events, scope):
    return {ev.get("_cc_uuid") for ev in events
            if ev.get("_cc") and ev["ref"].split("/")[0] == scope}


def _mark_verification(events, scopes):
    """tool_result 的验证口径：仅命令执行类工具（Bash）的结果计入验证记录。"""
    names = {}
    for ev in events:
        if ev["etype"] == "tool_call" and ev.get("call_id") and ev["ref"].split("/")[0] in scopes:
            names[ev["call_id"]] = str(ev.get("name", "") or "")
    for ev in events:
        if ev["etype"] == "tool_result" and ev.get("_cc") and ev.get("tool_call_id") in names:
            ev["is_verification"] = names[ev["tool_call_id"]] in COMMAND_TOOLS
